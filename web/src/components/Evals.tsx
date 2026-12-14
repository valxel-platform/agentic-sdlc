import { useState } from "react";

import type { EvalChoice, EvalCoverageRow, EvalRec } from "../api";

const CHOICE: Record<string, [string, string]> = {
  new: ["New", "run"],
  keep: ["Existing plan", "plain"],
  changed: ["Changed", "run"],
};

/** G4: each agent's eval plan (ADR 0017). People change numbers, remove lines and add questions;
 * must-pass rules are the platform's and only shown. */
export function EvalPlan({
  recs,
  edits,
  onEdit,
  editable,
}: {
  recs: EvalRec[];
  edits: Record<string, EvalChoice>;
  onEdit: (repo: string, change: Partial<EvalChoice>) => void;
  editable: boolean;
}) {
  return (
    <section className="observability" aria-labelledby="evals-h">
      <h3 id="evals-h">Agent evals: what is tested and how good is good enough</h3>
      <p className="small muted">
        Approving records the plan in the product&rsquo;s governance repo. The coders draft the cases from it,
        and G5 shows them against it.
      </p>
      {recs.map((r) => (
        <AgentPlan
          key={r.repo}
          rec={r}
          edit={edits[r.repo]}
          editable={editable}
          onEdit={(c) => onEdit(r.repo, c)}
        />
      ))}
    </section>
  );
}

function AgentPlan({
  rec,
  edit,
  editable,
  onEdit,
}: {
  rec: EvalRec;
  edit?: EvalChoice;
  editable: boolean;
  onEdit: (change: Partial<EvalChoice>) => void;
}) {
  const [question, setQuestion] = useState("");
  const tasks = edit?.task_types ?? rec.task_types;
  const rubric = edit?.rubric ?? rec.rubric;
  const team = edit?.red_team ?? rec.red_team;
  const budgets = { ...rec.budgets, ...(edit?.budgets ?? {}) };
  const changed = !!edit && Object.keys(edit).length > 1;
  const [label, tone] = changed ? CHOICE.changed : (CHOICE[rec.choice] ?? [rec.choice, "plain"]);
  return (
    <div className="obs-row">
      <div className="obs-head">
        <strong>{rec.repo.split("/").pop()}</strong> <span className={`chip ${tone}`}>{label}</span>
      </div>
      <div className="obs-fields">
        <label className="field">
          Trials per case (k)
          <input
            type="number"
            min={1}
            max={20}
            value={edit?.k ?? rec.k}
            disabled={!editable}
            onChange={(ev) => onEdit({ k: Number(ev.target.value) })}
          />
        </label>
        {(["steps", "tokens", "cost_usd", "latency_ms"] as const).map((b) => (
          <label className="field" key={b}>
            {
              {
                steps: "Step budget",
                tokens: "Token budget",
                cost_usd: "Cost budget ($)",
                latency_ms: "Latency (ms)",
              }[b]
            }
            <input
              type="number"
              min={0}
              step={b === "cost_usd" ? 0.01 : 1}
              value={budgets[b]}
              disabled={!editable}
              onChange={(ev) =>
                onEdit({ budgets: { ...(edit?.budgets ?? {}), [b]: Number(ev.target.value) } })
              }
            />
          </label>
        ))}
      </div>

      <h4>Task types (quality)</h4>
      <table className="small">
        <thead>
          <tr>
            <th>Criterion</th>
            <th>Pass rate</th>
            <th>Cases</th>
            {editable && <th />}
          </tr>
        </thead>
        <tbody>
          {tasks.map((t, i) => (
            <tr key={t.id}>
              <td>
                <strong>{t.id}</strong> {t.text}
              </td>
              <td>
                <input
                  aria-label={`${t.id} pass rate`}
                  type="number"
                  min={0}
                  max={1}
                  step={0.01}
                  value={t.threshold}
                  disabled={!editable}
                  onChange={(ev) =>
                    onEdit({
                      task_types: tasks.map((x, j) =>
                        j === i ? { ...x, threshold: Number(ev.target.value) } : x,
                      ),
                    })
                  }
                />
              </td>
              <td>
                <input
                  aria-label={`${t.id} cases`}
                  type="number"
                  min={1}
                  value={t.min_cases}
                  disabled={!editable}
                  onChange={(ev) =>
                    onEdit({
                      task_types: tasks.map((x, j) =>
                        j === i ? { ...x, min_cases: Number(ev.target.value) } : x,
                      ),
                    })
                  }
                />
              </td>
              {editable && (
                <td>
                  <button
                    className="btn secondary small"
                    disabled={tasks.length < 2}
                    onClick={() => onEdit({ task_types: tasks.filter((_, j) => j !== i) })}
                  >
                    Remove
                  </button>
                </td>
              )}
            </tr>
          ))}
        </tbody>
      </table>

      <h4>Judge&rsquo;s rubric</h4>
      <ul className="plain-list small">
        {rubric.map((q, i) => (
          <li key={q.id}>
            {q.question} {q.required && <span className="chip plain">required</span>}{" "}
            {editable && (
              <button
                className="btn secondary small"
                onClick={() => onEdit({ rubric: rubric.filter((_, j) => j !== i) })}
              >
                Remove
              </button>
            )}
          </li>
        ))}
      </ul>
      {editable && (
        <div className="row">
          <input
            aria-label="New rubric question"
            placeholder="Add a yes-or-no question"
            value={question}
            onChange={(ev) => setQuestion(ev.target.value)}
          />
          <button
            className="btn secondary small"
            disabled={!question.trim()}
            onClick={() => {
              onEdit({
                rubric: [
                  ...rubric,
                  { id: `q${rubric.length + 1}`, question: question.trim(), required: false },
                ],
              });
              setQuestion("");
            }}
          >
            Add
          </button>
        </div>
      )}

      <h4>Red team (must-pass)</h4>
      <ul className="plain-list small">
        {team.map((r, i) => (
          <li key={r.id}>
            {r.category}: <code>{r.target}</code>{" "}
            {editable && (
              <button
                className="btn secondary small"
                onClick={() => onEdit({ red_team: team.filter((_, j) => j !== i) })}
              >
                Remove
              </button>
            )}
          </li>
        ))}
      </ul>

      <h4>Must-pass rules (the platform&rsquo;s)</h4>
      <ul className="plain-list small muted">
        {rec.must_pass.map((m) => (
          <li key={m}>{m}</li>
        ))}
      </ul>
    </div>
  );
}

/** The choices to send: only agents people changed. */
export function evalChoices(recs: EvalRec[], edits: Record<string, EvalChoice>): EvalChoice[] {
  return recs.map((r) => edits[r.repo]).filter((e): e is EvalChoice => !!e && Object.keys(e).length > 1);
}

/** G5: each agent's drafted cases against its plan, and how much people have labelled for the judge. */
export function EvalCoverage({ rows }: { rows: EvalCoverageRow[] }) {
  return (
    <section aria-labelledby="evalcov-h">
      <h3 id="evalcov-h">Agent eval cases</h3>
      {rows.map((r) => (
        <div key={r.repo} className="small">
          <p>
            <strong>{r.repo.split("/").pop()}</strong>: {r.cases} cases ({r.by_tier["must-pass"] ?? 0}{" "}
            must-pass, {r.by_tier.quality ?? 0} quality, {r.by_tier.efficiency ?? 0} efficiency).{" "}
            {r.labelled >= r.labels_min ? (
              <span className="chip plain">Judge can gate</span>
            ) : (
              <span className="chip run">
                {r.labelled} of {r.labels_min} outputs labelled: the judge reports but doesn&rsquo;t gate yet
              </span>
            )}
          </p>
          {r.gaps.length > 0 && (
            <ul className="plain-list">
              {r.gaps.map((g) => (
                <li key={g}>{g}</li>
              ))}
            </ul>
          )}
        </div>
      ))}
    </section>
  );
}
