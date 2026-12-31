import { useEffect, useState } from "react";
import type { RuleAnswer, RuleProposal, RuleProposals } from "../api";

const AT_ONCE = 3;
const SOURCE: Record<string, string> = {
  regulation: "Required by regulation",
  network: "Required by a network or partner",
  practice: "Common practice",
  owner: "The owner's words",
};
const CHOICES: [RuleAnswer["answer"], string][] = [
  ["keep", "Keep"],
  ["change", "Change the words"],
  ["drop", "Not a rule here"],
  ["unsure", "Not sure"],
];
type Answers = Record<string, RuleAnswer>;

/** An answer that can be sent: changing needs words, not being sure needs a name. */
const finished = (a?: RuleAnswer) =>
  !!a && (a.answer !== "change" || !!a.statement?.trim()) && (a.answer !== "unsure" || !!a.who?.trim());

/** The answers so far, kept in this browser until the decision is sent, so a person can stop and come back. */
export function useRuleAnswers(id: string, proposals?: RuleProposals | null) {
  const key = `valxel.rules.${id}`;
  const [answers, setAnswers] = useState<Answers>({});
  useEffect(() => {
    try {
      setAnswers(JSON.parse(localStorage.getItem(key) ?? "{}"));
    } catch {
      setAnswers({});
    }
  }, [key]);
  const answer = (a: RuleAnswer) => {
    const next = { ...answers, [a.id]: a };
    setAnswers(next);
    try {
      localStorage.setItem(key, JSON.stringify(next));
    } catch {
      /* private browsing: they last while the page is open */
    }
  };
  const forget = () => {
    try {
      localStorage.removeItem(key);
    } catch {
      /* nothing was kept */
    }
  };
  const rows = proposals?.rows ?? [];
  return {
    answers,
    answer,
    forget,
    ready: rows.map((r) => answers[r.id]).filter((a): a is RuleAnswer => finished(a)),
    /** What still has to be answered before approving, wherever it is in the list. */
    left: (proposals?.must_answer ?? []).filter((i) => !finished(answers[i])),
  };
}

function Question({
  row,
  said,
  onAnswer,
}: {
  row: RuleProposal;
  said?: RuleAnswer;
  onAnswer: (a: RuleAnswer) => void;
}) {
  const link = row.source.match(/https?:\/\/[^\s),]+/)?.[0];
  return (
    <fieldset className="rule-question">
      <legend>
        <b>{row.statement}</b>
      </legend>
      <p className="small">
        {row.impact === "high" && <span className="chip wait">Costly to get wrong</span>} {row.why}
      </p>
      <p className="small muted">
        {row.area}. {SOURCE[row.kind] ?? row.kind}: {row.source.replace(/^[a-z]+:\s*/i, "")}
        {link && (
          <>
            {" "}
            <a href={link} target="_blank" rel="noreferrer">
              Check the source
            </a>
          </>
        )}
      </p>
      {row.conflicts.map((c) => (
        <p key={c.id} className="small">
          <span className="chip stop">Conflicts</span> Keeping this replaces {c.id}: {c.statement}
        </p>
      ))}
      {row.support.map((p) => (
        <p key={p.id + p.url} className="small">
          The research says: {p.claim} ({p.confidence} confidence,{" "}
          <a href={p.url} target="_blank" rel="noreferrer">
            source
          </a>
          )
        </p>
      ))}
      {row.lost.length > 0 && (
        <p className="small">It cites {row.lost.join(", ")}, which has no source to open.</p>
      )}
      {row.outside && (row.support.length === 0 || row.lost.length > 0) && (
        <p className="small">
          <span className="chip wait">Not verified</span> Nobody has checked that the source says this.
        </p>
      )}
      {row.ask && <p>{row.ask}</p>}
      {row.who && <p className="small">Left open earlier, waiting for {row.who}.</p>}
      {row.answered && !said && (
        <p className="small">
          Answered before by {row.answered.by}: {CHOICES.find(([k]) => k === row.answered?.answer)?.[1]}
          {row.answered.statement ? ` ("${row.answered.statement}")` : ""}
          {row.answered.who ? ` (${row.answered.who} decides)` : ""}. Answer again only to change it.
        </p>
      )}
      <div className="actions">
        {CHOICES.map(([value, label]) => (
          <label key={value} className="radio">
            <input
              type="radio"
              name={`rule-${row.id}`}
              checked={said?.answer === value}
              onChange={() =>
                onAnswer({
                  id: row.id,
                  answer: value,
                  ...(value === "change" ? { statement: said?.statement ?? row.statement } : {}),
                  ...(value === "unsure" ? { who: said?.who ?? "" } : {}),
                })
              }
            />
            <span>{label}</span>
          </label>
        ))}
      </div>
      {said?.answer === "change" && (
        <label className="field">
          The rule, in your words
          <input
            value={said.statement ?? ""}
            maxLength={300}
            onChange={(e) => onAnswer({ ...said, statement: e.target.value, checked: false })}
          />
        </label>
      )}
      {row.outside && (said?.answer === "keep" || said?.answer === "change") && (
        <label className="radio">
          <input
            type="checkbox"
            checked={!!said.checked}
            onChange={(e) => onAnswer({ ...said, checked: e.target.checked })}
          />
          <span>I read the source, and it says this. Otherwise it is recorded as not verified.</span>
        </label>
      )}
      {said?.answer === "unsure" && (
        <label className="field">
          Who should decide it?
          <input
            value={said.who ?? ""}
            maxLength={120}
            onChange={(e) => onAnswer({ ...said, who: e.target.value })}
          />
        </label>
      )}
    </fieldset>
  );
}

/** The rules the agents think this needs, a few at a time. None is chosen for the person, and none binds unanswered. */
export function RuleProposalsPanel({
  proposals: p,
  answers,
  left,
  onAnswer,
}: {
  proposals: RuleProposals;
  answers: Answers;
  left: string[];
  onAnswer: (a: RuleAnswer) => void;
}) {
  const [page, setPage] = useState(0);
  const pages = Math.ceil(p.rows.length / AT_ONCE);
  const shown = p.rows.slice(page * AT_ONCE, (page + 1) * AT_ONCE);
  return (
    <div>
      <h3>{p.late ? "Rules still open" : "Rules you may need"}</h3>
      {p.rows.length > 0 && (
        <p className="small">
          {p.late
            ? "The spec doesn't follow these yet. To go ahead without one, say who still decides it. If you keep one, send the spec back so that it states it."
            : "Nobody has said these yet. None becomes a rule unless you keep it."}
          {pages > 1 && ` Showing ${shown.length} of ${p.rows.length}, the costliest first.`}
        </p>
      )}
      {shown.map((r) => (
        <Question key={r.key} row={r} said={answers[r.id]} onAnswer={onAnswer} />
      ))}
      {pages > 1 && (
        <div className="actions">
          <button className="btn secondary" disabled={page === 0} onClick={() => setPage(page - 1)}>
            Previous
          </button>
          <button className="btn secondary" disabled={page + 1 >= pages} onClick={() => setPage(page + 1)}>
            Next
          </button>
        </div>
      )}
      {left.length > 0 && (
        <div role="status">
          <p className="small">To approve, answer these first, or name who should decide:</p>
          <ul className="plain-list small">
            {p.rows
              .filter((r) => left.includes(r.id))
              .map((r) => (
                <li key={r.key}>{r.statement}</li>
              ))}
          </ul>
        </div>
      )}
      {p.open.length > 0 && (
        <details open={p.rows.length === 0}>
          <summary>
            {p.open.length} rule question{p.open.length === 1 ? "" : "s"} still open for this product
          </summary>
          <ul className="plain-list small">
            {p.open.map((o) => (
              <li key={o.statement}>
                {o.statement}{" "}
                <span className="muted">
                  (from {o.from}, waiting for {o.who || "an answer"})
                </span>
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}
