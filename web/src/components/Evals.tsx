import { useCallback, useEffect, useState } from "react";

import { api } from "../api";
import type { EvalCase, EvalChoice, EvalCoverageRow, EvalRec, ToolCaseProposal } from "../api";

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

const KIND: Record<EvalCase["kind"], string> = {
  violation: "Safety rule broken",
  drift: "Rate under the plan",
  case: "Failed grade",
};

/** The eval case inbox (ADR 0017): production failures an agent's grader sent. Accepting one opens a
 * pull request with a draft case; dropping one keeps the reason. Nothing here pages anyone. */
export function EvalCaseInbox({ productId }: { productId: string }) {
  const [cases, setCases] = useState<EvalCase[] | null>(null);
  const [reasons, setReasons] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const load = useCallback(() => {
    Promise.resolve()
      .then(() => api.evalCases(productId))
      .then((c) => setCases(c ?? null))
      .catch(() => setCases(null));
  }, [productId]);
  useEffect(load, [load]);
  if (!cases || cases.length === 0) return null;

  async function decide(c: EvalCase, decision: "accept" | "drop") {
    const reason = (reasons[c.id] || "").trim();
    if (decision === "drop" && !reason) {
      setError("Say why you drop it.");
      return;
    }
    setBusy(c.id);
    setError("");
    try {
      await api.decideEvalCase(productId, c.id, decision, reason);
      load();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy("");
    }
  }

  const open = cases.filter((c) => c.status === "open");
  const done = cases.filter((c) => c.status !== "open").slice(0, 5);
  return (
    <section className="eval-inbox" aria-labelledby={`eval-inbox-${productId}`}>
      <h3 id={`eval-inbox-${productId}`}>Eval cases from production</h3>
      <p className="small muted">
        What the agents' graders found. Accept to get a pull request with a draft case to complete; it runs
        once a person writes its synthetic request.
      </p>
      {open.length === 0 && <p className="small">Nothing waiting.</p>}
      <ul className="plain-list">
        {open.map((c) => (
          <li key={c.id}>
            <strong>{KIND[c.kind]}</strong>: {c.rule}{" "}
            <span className="small muted">
              {c.agent}
              {c.task_type ? `, ${c.task_type}` : ""}, {c.count} run{c.count === 1 ? "" : "s"} in{" "}
              {c.environment} ({c.source})
            </span>
            <div className="row">
              <label className="small">
                Reason
                <input
                  value={reasons[c.id] || ""}
                  onChange={(e) => setReasons({ ...reasons, [c.id]: e.target.value })}
                  aria-label={`Reason for ${c.rule}`}
                />
              </label>
              <button
                type="button"
                className="btn"
                disabled={busy === c.id}
                onClick={() => decide(c, "accept")}
              >
                Accept
              </button>
              <button
                type="button"
                className="btn secondary"
                disabled={busy === c.id}
                onClick={() => decide(c, "drop")}
              >
                Drop
              </button>
            </div>
          </li>
        ))}
      </ul>
      {done.length > 0 && (
        <ul className="plain-list small muted">
          {done.map((c) => (
            <li key={c.id}>
              {c.rule}: {c.status} by {c.decided_by}
              {c.pr && (
                <>
                  {" "}
                  ·{" "}
                  <a href={c.pr} target="_blank" rel="noopener noreferrer">
                    its pull request
                  </a>
                </>
              )}
            </li>
          ))}
        </ul>
      )}
      {error && (
        <p role="alert" className="small">
          {error}
        </p>
      )}
    </section>
  );
}

const WHY: Record<string, string> = {
  critic_false_pass: "the critic passed it; people sent it back",
  critic_false_fail: "the critic escalated it; people approved it",
  invented_location: "the critic pointed at something the document doesn't have",
  probe_miss: "the critic missed a section removed on purpose",
  wrong_first_action: "triage's first flag off or rollback wasn't what fixed the incident",
  needless_action: "triage proposed undoing a change, but it recovered without one",
  missed_action: "triage proposed nothing to undo, but undoing a change fixed it",
  unverified_target: "triage named a feature or component it wasn't shown",
};

/** What a failure was about (ADR 0018). Only the agents' instructions become lessons; the rest need a
 * fix in the tool, so a tracker item. */
const CAUSES: Record<string, string> = {
  prompt: "the agents' instructions",
  context: "information the agents lacked",
  tool: "a tool or integration",
  control: "the flow, its retries or limits",
  model: "the model",
  grader: "a check or the critic",
};

/** The tool's own case inbox (ADR 0018): cases of the tool's agents its grader flagged. Accept keeps the
 * case as labelled, relabel says what people should have decided, reject keeps it out of the evals. */
export function ToolCaseInbox() {
  const [cases, setCases] = useState<ToolCaseProposal[] | null>(null);
  const [reasons, setReasons] = useState<Record<string, string>>({});
  const [causes, setCauses] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const load = useCallback(() => {
    Promise.resolve()
      .then(() => api.toolCaseProposals())
      .then((c) => setCases(c ?? null))
      .catch(() => setCases(null));
  }, []);
  useEffect(load, [load]);
  if (!cases || cases.length === 0) return null;

  async function curate(c: ToolCaseProposal, decision: "accept" | "relabel" | "reject") {
    const reason = (reasons[c.id] || "").trim();
    if (decision !== "accept" && !reason) {
      setError("Say why.");
      return;
    }
    const people = c.label?.decision === "approve" ? "revise" : "approve";
    setBusy(c.id);
    setError("");
    try {
      const cause = decision === "reject" ? "" : causes[c.id] || c.cause;
      await api.curateToolCase(c.id, decision, reason, decision === "relabel" ? people : "", cause);
      load();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy("");
    }
  }

  return (
    <section className="eval-inbox panel" aria-labelledby="tool-case-inbox" style={{ marginBottom: 20 }}>
      <h2 id="tool-case-inbox" className="section-title">
        The tool's eval cases to check
      </h2>
      <p className="small muted">
        Cases the grader flagged in the tool's own agents' work. Accept keeps a case as people labelled it;
        relabel flips what they decided; reject keeps it out of the evals. Say what each failure was about:
        only the agents' instructions become lessons; anything else needs a fix in the tool, so open a tracker
        item.
      </p>
      <p className="small">
        By cause:{" "}
        {Object.entries(
          cases.reduce<Record<string, number>>((n, c) => {
            const k = causes[c.id] || c.cause || "not yet known";
            return { ...n, [k]: (n[k] || 0) + 1 };
          }, {}),
        )
          .map(([k, n]) => `${CAUSES[k] || k} ${n}`)
          .join(", ")}
      </p>
      {error && (
        <p className="error-note" role="alert">
          {error}
        </p>
      )}
      <ul className="plain-list">
        {cases.map((c) => (
          <li key={c.id}>
            <strong>
              {c.product_id} {c.phase}
            </strong>{" "}
            {c.feature_id}: {c.why.map((w) => WHY[w] || w).join("; ")}{" "}
            <span className="small muted">(people: {c.label?.decision || "no decision"})</span>
            <div className="row">
              <label className="small">
                Reason
                <input
                  value={reasons[c.id] || ""}
                  onChange={(e) => setReasons({ ...reasons, [c.id]: e.target.value })}
                  aria-label={`Reason for ${c.feature_id} ${c.phase}`}
                />
              </label>
              <label className="small">
                About
                <select
                  value={causes[c.id] || c.cause}
                  onChange={(e) => setCauses({ ...causes, [c.id]: e.target.value })}
                  aria-label={`What ${c.feature_id} ${c.phase} was about`}
                >
                  {!c.cause && <option value="">not yet known</option>}
                  {Object.entries(CAUSES).map(([k, label]) => (
                    <option key={k} value={k}>
                      {label}
                    </option>
                  ))}
                </select>
              </label>
              <button
                type="button"
                className="btn"
                disabled={busy === c.id}
                onClick={() => curate(c, "accept")}
              >
                Accept
              </button>
              <button
                type="button"
                className="btn secondary"
                disabled={busy === c.id}
                onClick={() => curate(c, "relabel")}
              >
                Relabel
              </button>
              <button
                type="button"
                className="btn secondary"
                disabled={busy === c.id}
                onClick={() => curate(c, "reject")}
              >
                Reject
              </button>
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}
