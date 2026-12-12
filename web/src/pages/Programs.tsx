import { useCallback, useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, type Program, type ProgramStep, type ProgramSummary } from "../api";
import { useLive } from "../live";
import { threadPath } from "../vocab";

// Programs: initiatives across a workspace's domains (ADR 0016). The list, and one program's steps:
// each domain's share (a child initiative), its release, and what it waits on.

const STATUS: Record<string, string> = {
  planning: "Planning",
  awaiting_approval: "At G1-P",
  asking: "Asking domains",
  waiting: "Waiting for domains",
  releasing: "At the release gate",
  launching: "Launching",
  done: "Done",
  dropped: "Stopped",
  rolled_back: "Rolled back",
};

const WHERE: Record<ProgramStep["where"], string> = {
  shipped: "Shipped",
  "this wave": "This wave",
  asked: "Asked",
  later: "Later wave",
};

const KIND: Record<ProgramStep["kind"], string> = {
  change: "Change",
  expand: "Expand",
  migrate: "Migrate",
  contract: "Contract",
};

function Steps({ p }: { p: Program }) {
  return (
    <div className="table-scroll">
      <table className="quality">
        <caption className="visually-hidden">Each domain's share of {p.title}</caption>
        <thead>
          <tr>
            <th scope="col">Step</th>
            <th scope="col">Domain</th>
            <th scope="col">Where</th>
            <th scope="col">Its initiative</th>
            <th scope="col">Its release</th>
            <th scope="col">Waiting on</th>
          </tr>
        </thead>
        <tbody>
          {p.steps.map((s) => (
            <tr key={s.id}>
              <th scope="row">
                {KIND[s.kind] ?? s.kind}: {s.what || s.id}
                {s.contract && <span className="small faint"> ({s.contract})</span>}
                {s.needs.length > 0 && <div className="small muted">After {s.needs.join(", ")}</div>}
              </th>
              <td>
                {s.domain}
                {s.product_id && <span className="small faint"> ({s.product_id})</span>}
              </td>
              <td>{WHERE[s.where] ?? s.where}</td>
              <td>
                {s.initiative ? (
                  <>
                    <Link to={threadPath(s.initiative)}>{s.initiative}</Link>
                    {s.initiative_status && <span className="small muted"> {s.initiative_status}</span>}
                  </>
                ) : (
                  <span className="muted">Not asked yet</span>
                )}
              </td>
              <td>
                {s.release ? (
                  <>
                    <Link to={threadPath(s.release)}>{s.release}</Link>
                    {s.release_status && <span className="small muted"> {s.release_status}</span>}
                  </>
                ) : (
                  <span className="muted">None yet</span>
                )}
              </td>
              <td>
                {s.blocked_on.length === 0 ? (
                  <span className="muted">Nothing</span>
                ) : (
                  s.blocked_on.map((b) => (
                    <div key={b.gate}>
                      {b.gate.toUpperCase()}: {b.approvers.join(", ") || "its approvers"}
                    </div>
                  ))
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Detail({ id }: { id: string }) {
  const [p, setP] = useState<Program | null>(null);
  const [err, setErr] = useState("");
  const load = useCallback(() => {
    api
      .program(id)
      .then((v) => {
        setP(v);
        setErr("");
      })
      .catch((e: Error) => setErr(e.message));
  }, [id]);
  useEffect(load, [load]);
  useLive(load, (e) => e.type === "feature.updated" && e.feature_id === id);
  if (err)
    return (
      <p className="error-note" role="alert">
        {err}
      </p>
    );
  if (!p) return <p className="muted">Loading…</p>;
  const waiting = p.pending.filter((x) => x.type === "gate");
  const blocked = p.steps.filter((s) => s.blocked_on.length > 0);
  return (
    <>
      <div className="page-head">
        <div>
          <h1>{p.title}</h1>
          <p className="muted">
            {p.id} · {p.workspace} · <span className="chip plain">{STATUS[p.status] ?? p.status}</span>
          </p>
        </div>
        <div className="head-actions">
          <Link className="btn secondary" to="/programs">
            All programs
          </Link>
        </div>
      </div>
      {p.request && <p>{p.request}</p>}
      {p.findings.length > 0 && (
        <ul className="error-note" role="alert">
          {p.findings.map((f) => (
            <li key={f}>{f}</li>
          ))}
        </ul>
      )}
      {waiting.length > 0 && (
        <p className="panel">
          Waiting for{" "}
          {waiting
            .map((w) => `${(w.gate ?? "").toUpperCase()} (${(w.approvers ?? []).join(", ")})`)
            .join("; ")}
          : <Link to="/inbox">decide it in the inbox</Link>.
        </p>
      )}
      {p.pending
        .filter((x) => x.type === "external")
        .map((x) => (
          <p key={x.interrupt_id} className="muted">
            {x.label}
          </p>
        ))}
      <section className="panel" aria-labelledby="h-steps">
        <h2 id="h-steps" className="section-title">
          Domains and steps
        </h2>
        <p className="small muted">
          {p.shipped.length} of {p.steps.length} steps shipped; {p.waves.length} wave
          {p.waves.length === 1 ? "" : "s"} to go.
          {blocked.length > 0 && ` Blocked: ${blocked.map((s) => s.id).join(", ")}.`}
        </p>
        <Steps p={p} />
      </section>
      {p.record_pr && (
        <p className="small">
          <a href={p.record_pr}>The program's record</a>
        </p>
      )}
    </>
  );
}

function List() {
  const [rows, setRows] = useState<ProgramSummary[] | null>(null);
  const [err, setErr] = useState("");
  useEffect(() => {
    api
      .programs()
      .then(setRows)
      .catch((e: Error) => setErr(e.message));
  }, []);
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Programs</h1>
          <p className="muted">
            Work across a workspace's domains: each domain delivers its share, and they ship together.
          </p>
        </div>
      </div>
      {err && (
        <p className="error-note" role="alert">
          {err}
        </p>
      )}
      {rows && rows.length === 0 && (
        <p className="muted">No programs yet. A workspace with more than one domain can start one.</p>
      )}
      {rows && rows.length > 0 && (
        <ul className="plain-list">
          {rows.map((r) => (
            <li key={r.id}>
              <Link to={`/programs/${r.id}`}>{r.title}</Link>{" "}
              <span className="chip plain">{STATUS[r.status] ?? r.status}</span>{" "}
              <span className="small muted">
                {r.id} · {r.workspace} · {r.steps} step{r.steps === 1 ? "" : "s"}
                {r.waves_left > 0 && `, ${r.waves_left} wave${r.waves_left === 1 ? "" : "s"} to go`}
              </span>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

export function ProgramsPage() {
  const { id } = useParams();
  return id ? <Detail id={id} /> : <List />;
}
