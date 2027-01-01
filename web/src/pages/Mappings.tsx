import { useCallback, useEffect, useState, type FormEvent } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api, type DomainToSetUp, type Me, type Mapping, type MappingSummary } from "../api";
import { threadPath } from "../vocab";
import { useLive } from "../live";

// Mappings: Estate Mapper reading a workspace's existing systems (ADR 0016). A workspace admin starts
// one; its Architecture group approves the repos, then the domain map, in the inbox.

const STATUS: Record<string, string> = {
  awaiting_scope: "Waiting for the repos to be approved",
  mapping: "Estate Mapper is reading",
  awaiting_approval: "Waiting for the domain map to be approved",
  recorded: "Recorded",
  dropped: "Stopped",
  failed: "Failed",
};

function Start({ me }: { me: Me }) {
  // a workspace's admins or its Architecture group start one; another architect approves what's read
  const admin = Object.entries(me.roles ?? {})
    .filter(
      ([ws, role]) =>
        role === "admin" || role === "owner" || (me.groups ?? []).includes(`${ws}/architecture`),
    )
    .map(([ws]) => ws);
  const [workspace, setWorkspace] = useState(admin[0] ?? "");
  const [repos, setRepos] = useState("");
  const [prefix, setPrefix] = useState("");
  const [estateOrg, setEstateOrg] = useState("");
  const [err, setErr] = useState("");
  const [covered, setCovered] = useState<{ repo: string; mapping: string }[]>([]);
  const nav = useNavigate();
  useEffect(() => {
    if (!workspace) return;
    api
      .mappingCoverage(workspace)
      .then(setCovered)
      .catch(() => setCovered([]));
  }, [workspace]);
  if (admin.length === 0) return null;
  const submit = (e: FormEvent) => {
    e.preventDefault();
    const list = repos
      .split(/[\s,]+/)
      .map((r) => r.trim())
      .filter(Boolean);
    api
      .startMapping({ workspace, repos: list, prefix, estate_org: estateOrg })
      .then((r) => nav(`/mappings/${r.mapping_id}`))
      .catch((x: Error) => setErr(x.message));
  };
  return (
    <form className="panel" onSubmit={submit} aria-labelledby="h-start">
      <h2 id="h-start" className="section-title">
        Map existing systems
      </h2>
      <p className="small muted">
        Nothing is read until the workspace's Architecture group approves these repos. Estate Mapper reads
        them with a read-only token made for this mapping only.
      </p>
      <label>
        Workspace
        <select value={workspace} onChange={(e) => setWorkspace(e.target.value)}>
          {admin.map((w) => (
            <option key={w} value={w}>
              {w}
            </option>
          ))}
        </select>
      </label>
      {covered.length > 0 && (
        <details className="small">
          <summary>
            {covered.length} repos already mapped in {workspace}: the next batch needn't name them
          </summary>
          <ul className="plain-list">
            {covered.map((c) => (
              <li key={c.repo}>
                {c.repo} <Link to={`/mappings/${c.mapping}`}>{c.mapping}</Link>
              </li>
            ))}
          </ul>
        </details>
      )}
      <label>
        Repos (org/repo, one per line)
        <textarea value={repos} onChange={(e) => setRepos(e.target.value)} rows={4} required />
      </label>
      <label>
        Prefix to strip from org names (optional)
        <input value={prefix} onChange={(e) => setPrefix(e.target.value)} placeholder="acme-" />
      </label>
      <label>
        Org for the estate repo, if Estate Mapper finds more than one domain
        <input value={estateOrg} onChange={(e) => setEstateOrg(e.target.value)} placeholder="acme-estate" />
      </label>
      {err && (
        <p className="error-note" role="alert">
          {err}
        </p>
      )}
      <button className="btn" type="submit">
        {covered.length > 0 ? "Ask to map this batch" : "Ask to map them"}
      </button>
    </form>
  );
}

/** Domains their owners raised above L0 with no product yet: an inception sets each up, from what Estate Mapper
 * found; the agents design it and the product gate approves before anything is created. */
function ToSetUp({ me }: { me: Me }) {
  const admin = Object.entries(me.roles ?? {})
    .filter(([, role]) => role === "admin" || role === "owner")
    .map(([ws]) => ws);
  const [rows, setRows] = useState<{ ws: string; d: DomainToSetUp }[]>([]);
  const [open, setOpen] = useState("");
  const [vision, setVision] = useState("");
  const [err, setErr] = useState("");
  const nav = useNavigate();
  const key = admin.join(",");
  useEffect(() => {
    Promise.all(
      key
        .split(",")
        .filter(Boolean)
        .map((ws) =>
          api
            .domainsToSetUp(ws)
            .then((ds) => ds.map((d) => ({ ws, d })))
            .catch(() => []),
        ),
    ).then((all) => setRows(all.flat()));
  }, [key]);
  if (rows.length === 0) return null;
  const start = (ws: string, d: DomainToSetUp) => {
    api
      .createInception({
        name: d.name || d.id,
        org: d.org,
        vision: vision.trim(),
        goals: [],
        users: [],
        constraints: [],
        budget_usd: 0,
        product_id: "",
        workspace: ws,
        domain: d.id,
      })
      .then((r) => nav(threadPath(r.feature_id)))
      .catch((x: Error) => setErr(x.message));
  };
  return (
    <section className="panel" aria-labelledby="h-setup">
      <h2 id="h-setup" className="section-title">
        Domains to set up
      </h2>
      <p className="small muted">
        Raised above L0 and not in the tool yet. Setting one up starts an inception from what Estate Mapper
        found in its code: agents write its brief and design, and the product gate approves before anything is
        created.
      </p>
      {err && (
        <p className="error-note" role="alert">
          {err}
        </p>
      )}
      <ul className="plain-list">
        {rows.map(({ ws, d }) => (
          <li key={`${ws}/${d.id}`}>
            <strong>{d.name || d.id}</strong>{" "}
            <span className="small muted">
              {ws} · {d.level} · {d.org}
            </span>{" "}
            {open === `${ws}/${d.id}` ? (
              <span>
                <label>
                  What it's for, in a sentence or two
                  <textarea
                    rows={2}
                    value={vision}
                    onChange={(e) => setVision(e.target.value)}
                    placeholder={d.purpose || "Who uses it and what changes for them"}
                  />
                </label>
                <button className="btn" disabled={vision.trim().length < 20} onClick={() => start(ws, d)}>
                  Start its inception
                </button>
              </span>
            ) : (
              <button
                className="btn secondary"
                onClick={() => {
                  setOpen(`${ws}/${d.id}`);
                  setVision(d.purpose || "");
                }}
              >
                Set up
              </button>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}

function List({ me }: { me: Me }) {
  const [rows, setRows] = useState<MappingSummary[] | null>(null);
  const [err, setErr] = useState("");
  useEffect(() => {
    api
      .mappings()
      .then(setRows)
      .catch((e: Error) => setErr(e.message));
  }, []);
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Estate mappings</h1>
          <p className="muted">
            Estate Mapper reads existing systems and drafts their domains; every domain starts at L0.
          </p>
        </div>
      </div>
      {err && (
        <p className="error-note" role="alert">
          {err}
        </p>
      )}
      {rows && rows.length === 0 && <p className="muted">No estate mappings yet.</p>}
      {rows && rows.length > 0 && (
        <ul className="plain-list">
          {rows.map((r) => (
            <li key={r.id}>
              <Link to={`/mappings/${r.id}`}>{r.title}</Link>{" "}
              <span className="chip plain">{STATUS[r.status] ?? r.status}</span>{" "}
              <span className="small muted">
                {r.id} · {r.workspace}
                {r.domains.length > 0 && ` · ${r.domains.join(", ")}`}
              </span>
            </li>
          ))}
        </ul>
      )}
      <ToSetUp me={me} />
      <Start me={me} />
    </>
  );
}

const GATE: Record<string, { ask: string; yes: string }> = {
  repos: { ask: "Approve which repos Estate Mapper reads", yes: "Approve" },
  domains: { ask: "Approve the domain map", yes: "Approve" },
  retry: { ask: "Estate Mapper's job failed: start it again?", yes: "Retry" },
};

function Gate({ id, g, onDone }: { id: string; g: Mapping["pending"][number]; onDone: () => void }) {
  const [org, setOrg] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const yes = (g.allowed ?? []).find((a) => a !== "abort") ?? "approve";
  const needsOrg = (g.needs ?? []).includes("estate_org");
  const send = (decision: string) => {
    setBusy(true);
    api
      .decide(id, g.interrupt_id, {
        decision,
        ...(decision === yes && needsOrg ? { estate_org: org.trim() } : {}),
      })
      .then(onDone)
      .catch((x: Error) => setErr(x.message))
      .finally(() => setBusy(false));
  };
  const what = GATE[g.gate ?? ""] ?? { ask: g.gate ?? "Decide", yes: "Approve" };
  return (
    <div className="panel" aria-label={what.ask}>
      <p>
        <strong>{what.ask}</strong>
        {g.label && <span className="small muted"> · {g.label}</span>}
      </p>
      <p className="small muted">Decided by {(g.approvers ?? []).join(", ")}</p>
      {needsOrg && (
        <label>
          GitHub org to create the estate in (this mapping found more than one domain)
          <input value={org} onChange={(e) => setOrg(e.target.value)} placeholder="acme-estate" />
        </label>
      )}
      {err && (
        <p className="error-note" role="alert">
          {err}
        </p>
      )}
      <button className="btn" disabled={busy || (needsOrg && !org.trim())} onClick={() => send(yes)}>
        {what.yes}
      </button>{" "}
      <button className="btn secondary" disabled={busy} onClick={() => send("abort")}>
        Stop
      </button>
    </div>
  );
}

function Detail({ id, me }: { id: string; me: Me }) {
  const [r, setR] = useState<Mapping | null>(null);
  const [err, setErr] = useState("");
  const [stopErr, setStopErr] = useState("");
  const [stopping, setStopping] = useState(false);
  const load = useCallback(() => {
    api
      .mapping(id)
      .then((v) => {
        setR(v);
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
  if (!r) return <p className="muted">Loading…</p>;
  const gates = r.pending.filter((p) => p.type === "gate");
  const mayStop = r.status === "mapping" && (me.groups ?? []).includes(`${r.workspace}/architecture`);
  const stop = () => {
    setStopping(true);
    setStopErr("");
    api
      .stopMapping(id)
      .then(load)
      .catch((x: Error) => setStopErr(x.message))
      .finally(() => setStopping(false));
  };
  return (
    <>
      <div className="page-head">
        <div>
          <h1>{r.title}</h1>
          <p className="muted">
            {r.id} · {r.workspace} · <span className="chip plain">{STATUS[r.status] ?? r.status}</span>
          </p>
        </div>
        <div className="head-actions">
          {mayStop && (
            <button className="btn secondary" disabled={stopping} onClick={stop}>
              Stop reading
            </button>
          )}
          <Link className="btn secondary" to="/mappings">
            All mappings
          </Link>
        </div>
      </div>
      {stopErr && (
        <p className="error-note" role="alert">
          {stopErr}
        </p>
      )}
      {gates.map((g) => (
        <Gate key={g.interrupt_id} id={r.id} g={g} onDone={load} />
      ))}
      {r.delta.new && (
        <p className="panel small">
          Against the estate's map: {r.delta.new.length} new
          {r.delta.new.length > 0 && ` (${r.delta.new.join(", ")})`},{" "}
          {Object.keys(r.delta.changed ?? {}).length} with repos added, {(r.delta.unchanged ?? []).length}{" "}
          unchanged.
          {Object.entries(r.delta.changed ?? {}).map(([d, rs]) => (
            <span key={d}>
              {" "}
              {d} adds {rs.join(", ")}.
            </span>
          ))}
        </p>
      )}
      {r.job.error && (
        <p className="error-note" role="alert">
          {r.job.error}
        </p>
      )}
      <section className="panel" aria-labelledby="h-domains">
        <h2 id="h-domains" className="section-title">
          Domains
        </h2>
        {r.domains.length === 0 ? (
          <p className="muted">None drafted yet.</p>
        ) : (
          <div className="table-scroll">
            <table className="quality">
              <caption className="visually-hidden">The domains Estate Mapper drafted</caption>
              <thead>
                <tr>
                  <th scope="col">Domain</th>
                  <th scope="col">Org</th>
                  <th scope="col">Repos</th>
                  <th scope="col">Depends on</th>
                  <th scope="col">Level</th>
                  <th scope="col">The record supports</th>
                </tr>
              </thead>
              <tbody>
                {r.domains.map((d) => (
                  <tr key={d.id}>
                    <th scope="row">{d.id}</th>
                    <td>{d.org || "none"}</td>
                    <td>{d.repos.length}</td>
                    <td>{d.depends_on.join(", ") || "nothing"}</td>
                    <td>{d.level}</td>
                    <td>{d.record_supports || "L0 only"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
      <section className="panel" aria-labelledby="h-repos">
        <h2 id="h-repos" className="section-title">
          Repos
        </h2>
        <ul className="plain-list small">
          {r.repos.map((x) => (
            <li key={x}>{x}</li>
          ))}
        </ul>
        {r.repos.length > 20 && (
          <p className="small muted">
            Read in batches of 20, each with tokens made when it starts; batch {r.batch + 1} of{" "}
            {Math.ceil(r.repos.length / 20)}.
          </p>
        )}
        {r.estate_repo && <p className="small muted">The estate repo, if approved: {r.estate_repo}</p>}
        {r.status === "recorded" && (
          <p>
            <Link to="/mappings">Map another batch in this workspace</Link>
          </p>
        )}
      </section>
    </>
  );
}

export function MappingsPage({ me }: { me: Me }) {
  const { id } = useParams();
  return id ? <Detail id={id} me={me} /> : <List me={me} />;
}
