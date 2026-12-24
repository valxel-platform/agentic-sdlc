import { useState, type FormEvent } from "react";
import { useSearchParams } from "react-router-dom";
import { api, type DomainAnswers, type Impact, type ImpactRow, type Me } from "../api";

const LABELS: Record<string, string> = {
  approved: "Approved by a person",
  implemented: "In place today",
  observed: "Observed, not approved",
};

const BECAUSE: Record<string, string> = {
  governs: "a rule covers it",
  decides: "a decision covers it",
  verified_by: "it checks the rule",
  publishes: "it is published there",
  writes: "it is written there",
  implements: "it is built there",
  calls: "it calls it",
  reads: "it reads it",
  depends_on: "the domain map says it depends on it",
  affects: "it happened there",
};

function Rows({ title, rows }: { title: string; rows: ImpactRow[] }) {
  if (!rows.length) return null;
  return (
    <div>
      <h3 className="section-title">
        {title} ({rows.length})
      </h3>
      <ul className="ext-list">
        {rows.map((r) => (
          <li key={`${r.kind} ${r.id}`}>
            <div>
              <strong>{r.id}</strong> <span className="chip plain">{r.kind}</span>
            </div>
            {r.title && <p>{r.title}</p>}
            {r.because.map((b, i) => (
              <p className="small muted" key={i}>
                {BECAUSE[b.type] ?? b.type}
                {b.note ? ` (${b.note})` : ""}. {LABELS[b.label] ?? b.label}
                {b.source.path ? `: ${b.source.repo}/${b.source.path}` : ""}
              </p>
            ))}
          </li>
        ))}
      </ul>
    </div>
  );
}

function ImpactPanel({ productId }: { productId: string }) {
  const [of, setOf] = useState("");
  const [mapped, setMapped] = useState(false);
  const [busy, setBusy] = useState(false);
  const [data, setData] = useState<Impact | null>(null);
  const [err, setErr] = useState("");
  const look = (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setErr("");
    setData(null);
    api
      .impact(productId, of.trim(), mapped)
      .then(setData)
      .catch((x) => setErr(x.message))
      .finally(() => setBusy(false));
  };
  return (
    <section className="panel" aria-labelledby="h-impact">
      <h2 id="h-impact" className="section-title">
        What does a change affect?
      </h2>
      <form className="stack pad" onSubmit={look}>
        <label className="field">
          A repo, rule, decision, dataset or capability
          <input value={of} onChange={(e) => setOf(e.target.value)} placeholder="cln-intake-api" required />
        </label>
        <label className="check">
          <input type="checkbox" checked={mapped} onChange={(e) => setMapped(e.target.checked)} />
          <span>Also ask Estate Mapper what the code calls today (can take a few minutes)</span>
        </label>
        <div className="submit-row">
          <button className="btn" type="submit" disabled={busy || !of.trim()}>
            {busy ? "Looking…" : "Show impact"}
          </button>
        </div>
      </form>
      {err && (
        <p className="error-note" role="alert">
          {err}
        </p>
      )}
      {data && (
        <div role="status" className="stack">
          <p className="pad">
            <strong>{data.target.id}</strong>: {data.summary}.
          </p>
          {!!data.unknown.length && (
            <div>
              <h3 className="section-title">Not known ({data.unknown.length})</h3>
              <ul className="ext-list">
                {data.unknown.map((u) => (
                  <li key={u}>{u}</li>
                ))}
              </ul>
            </div>
          )}
          <Rows title="Affected directly" rows={data.direct} />
          <Rows title="Affected through those" rows={data.indirect} />
          <Rows title="Domains that depend on its domain" rows={data.domains} />
          <Rows title="Rules, decisions and incidents to respect" rows={data.holds} />
        </div>
      )}
    </section>
  );
}

function AskPanel({ productId, name }: { productId: string; name: string }) {
  const [q, setQ] = useState("");
  const [busy, setBusy] = useState(false);
  const [data, setData] = useState<DomainAnswers | null>(null);
  const [err, setErr] = useState("");
  const ask = (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setErr("");
    setData(null);
    api
      .askDomain(productId, q.trim())
      .then(setData)
      .catch((x) => setErr(x.message))
      .finally(() => setBusy(false));
  };
  return (
    <section className="panel" aria-labelledby="h-ask">
      <h2 id="h-ask" className="section-title">
        Ask {name}
      </h2>
      <p className="pad small muted">
        Answers come from its rules, terms, decisions, contracts and capabilities. No AI writes them.
      </p>
      <form className="stack pad" onSubmit={ask}>
        <label className="field">
          What do you want to know?
          <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="refund approval" required />
        </label>
        <div className="submit-row">
          <button className="btn" type="submit" disabled={busy || !q.trim()}>
            {busy ? "Asking…" : "Ask"}
          </button>
        </div>
      </form>
      {err && (
        <p className="error-note" role="alert">
          {err}
        </p>
      )}
      {data && (
        <div role="status" className="stack">
          {data.answers.length === 0 && (
            <p className="pad">
              Nothing in its record matches those words. It may use other words, or not have written it down.
            </p>
          )}
          <ul className="ext-list">
            {data.answers.map((a) => (
              <li key={`${a.kind} ${a.id} ${a.text}`}>
                <div>
                  <span className="chip plain">{a.kind}</span>{" "}
                  <span className="small">{LABELS[a.label] ?? a.label}</span>
                </div>
                <p>{a.text}</p>
                {a.where && <p className="small muted">{a.where}</p>}
              </li>
            ))}
          </ul>
          {data.more > 0 && <p className="pad">{data.more} more match. Use more specific words.</p>}
          {data.unread.map((u) => (
            <p className="error-note" key={u}>
              {u}
            </p>
          ))}
        </div>
      )}
    </section>
  );
}

/** What depends on what, and what a domain knows (ADR 0019, section 5). */
export function ConnectionsPage({ me }: { me: Me }) {
  const [params, setParams] = useSearchParams();
  const lane = me.lanes.find((l) => l.id === params.get("product")) ?? me.lanes[0];
  if (!lane) return <p className="muted">You aren't a member of any product's organization.</p>;
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Connections</h1>
          <p className="muted">
            What a change affects, and what a domain knows, from what's recorded. It's read again every day.
          </p>
        </div>
        {me.lanes.length > 1 && (
          <div className="head-actions">
            <select
              aria-label="Product"
              value={lane.id}
              onChange={(e) => setParams({ product: e.target.value })}
            >
              {me.lanes.map((l) => (
                <option key={l.id} value={l.id}>
                  {l.name}
                </option>
              ))}
            </select>
          </div>
        )}
      </div>
      <div className="stack">
        <ImpactPanel key={`impact ${lane.id}`} productId={lane.id} />
        <AskPanel key={`ask ${lane.id}`} productId={lane.id} name={lane.name} />
      </div>
    </>
  );
}
