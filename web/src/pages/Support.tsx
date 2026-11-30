import { useCallback, useEffect, useState } from "react";
import {
  api,
  type SupportDetail,
  type SupportLink,
  type SupportLogs,
  type SupportProduct,
  type SupportSpan,
  type SupportTrace,
} from "../api";

/**
 * Support — a product's dashboards (Grafana) and its agents' traces (MLflow), opened from here
 * only, and its logs and request traces, read here through each environment's OpenChoreo observer. The tool signs the person in for that one product (valxel_sdlc.support):
 * its members and the workspace's Support group view, admins edit, and MLflow is open only to the
 * groups an admin grants it.
 */
export function SupportPage() {
  const [products, setProducts] = useState<SupportProduct[] | null>(null);
  const [configured, setConfigured] = useState(true);
  const [err, setErr] = useState("");

  useEffect(() => {
    api
      .support()
      .then((r) => {
        setProducts(r.products);
        setConfigured(r.configured);
      })
      .catch((e) => setErr(e.message));
  }, []);

  if (err)
    return (
      <p className="error-note" role="alert">
        {err}
      </p>
    );
  if (!products) return <p className="faint">Loading…</p>;
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Support</h1>
          <p className="muted">
            Open a product's dashboards and traces. You're signed in for that product only, and each opens in
            a new window.
          </p>
        </div>
      </div>
      {!configured && (
        <p className="small muted pad" role="status">
          Sign-in for Grafana and MLflow isn't set up in this installation yet, so the links won't open.
        </p>
      )}
      {products.length === 0 ? (
        <div className="panel empty">
          <h2>No products to support</h2>
          <p>Ask a workspace admin to add you to the product, or to the workspace's Support group.</p>
        </div>
      ) : (
        products.map((p) => <ProductSupport key={p.product} product={p} />)
      )}
    </>
  );
}

function ProductSupport({ product }: { product: SupportProduct }) {
  const [detail, setDetail] = useState<SupportDetail | null>(null);
  const load = useCallback(() => {
    api
      .supportProduct(product.product)
      .then(setDetail)
      .catch(() => setDetail(null));
  }, [product.product]);
  useEffect(load, [load]);
  const links = detail?.links ?? product.links;

  return (
    <section className="panel" aria-label={`Support for ${product.name}`}>
      <div className="pad">
        <h2>
          {product.name} <span className="small muted">{product.product}</span>
        </h2>
        {links.length === 0 ? (
          <p className="small muted">Grafana and MLflow aren't connected for this product yet.</p>
        ) : (
          <ul className="support-links">
            {links.map((l) => (
              <li key={l.href}>
                <OpenLink link={l} />
              </li>
            ))}
          </ul>
        )}
        {detail && !detail.mlflow && (
          <p className="small muted">
            Agent traces can include prompts and tool data, so they open only for groups a workspace admin
            allows.
          </p>
        )}
        {detail?.observe && detail.observe.traces && (
          <Observe productId={product.product} observe={detail.observe} />
        )}
        {detail?.settings && <TraceAccess productId={product.product} detail={detail} onSaved={load} />}
      </div>
    </section>
  );
}

function OpenLink({ link }: { link: SupportLink }) {
  return (
    <>
      <a className="btn" href={link.href} target="_blank" rel="noopener noreferrer">
        Open {link.label.toLowerCase()}
      </a>{" "}
      <span className="small muted">
        {link.detail}
        {link.role ? `. You'll be a ${link.role === "Editor" ? "editor" : "viewer"}.` : "."}
      </span>
    </>
  );
}

/** Admins only: which of the workspace's groups may open the product's agent traces. */
function TraceAccess({
  productId,
  detail,
  onSaved,
}: {
  productId: string;
  detail: SupportDetail;
  onSaved: () => void;
}) {
  const settings = detail.settings!;
  const [chosen, setChosen] = useState<string[]>(settings.mlflow_groups);
  const [msg, setMsg] = useState("");
  const changed = [...chosen].sort().join() !== [...settings.mlflow_groups].sort().join();

  async function save(e: React.FormEvent) {
    e.preventDefault();
    setMsg("");
    try {
      await api.setSupport(productId, chosen);
      setMsg("Saved. People in these groups can open agent traces from their next sign-in.");
      onSaved();
    } catch (ex) {
      setMsg((ex as Error).message);
    }
  }

  return (
    <form onSubmit={save}>
      <fieldset className="field">
        <legend>
          Who may open agent traces <span className="small muted">none ticked: nobody</span>
        </legend>
        {settings.shared_by && settings.shared_by.length > 0 ? (
          <p className="small muted">
            These products share the workspace's clusters, and so one MLflow on each:{" "}
            {settings.shared_by.join(", ")}. The groups you tick here can open all their agent traces.
          </p>
        ) : (
          <p className="small muted">This product has clusters of its own, and its own MLflow on each.</p>
        )}
        {settings.groups.map((g) => (
          <label key={g.slug} className="check">
            <input
              type="checkbox"
              checked={chosen.includes(g.slug)}
              onChange={(e) =>
                setChosen(e.target.checked ? [...chosen, g.slug] : chosen.filter((x) => x !== g.slug))
              }
            />{" "}
            {g.name}
          </label>
        ))}
      </fieldset>
      <div className="submit-row">
        <button className="btn" type="submit" disabled={!changed}>
          Save trace access
        </button>
        {msg && (
          <span className="small muted" role="status">
            {msg}
          </span>
        )}
      </div>
    </form>
  );
}

const WINDOWS: [number, string][] = [
  [15, "15 minutes"],
  [60, "hour"],
  [360, "6 hours"],
  [1440, "24 hours"],
];

/** Logs and one request's trace, read through the environment's observer for this product only. */
function Observe({
  productId,
  observe,
}: {
  productId: string;
  observe: NonNullable<SupportDetail["observe"]>;
}) {
  const [env, setEnv] = useState(observe.environments[observe.environments.length - 1] ?? "production");
  const [component, setComponent] = useState(observe.components[0] ?? "");
  const [minutes, setMinutes] = useState(60);
  const [search, setSearch] = useState("");
  const [traceId, setTraceId] = useState("");
  const [logs, setLogs] = useState<SupportLogs | null>(null);
  const [trace, setTrace] = useState<SupportTrace | null>(null);
  const [busy, setBusy] = useState("");
  const [err, setErr] = useState("");

  async function readLogs(e: React.FormEvent) {
    e.preventDefault();
    setErr("");
    setBusy("logs");
    try {
      setLogs(await api.supportLogs(productId, { component, env, minutes, search }));
    } catch (ex) {
      setErr((ex as Error).message);
    } finally {
      setBusy("");
    }
  }

  async function readTrace(e: React.FormEvent) {
    e.preventDefault();
    setErr("");
    if (!/^[0-9a-f-]{32,35}$/i.test(traceId.trim())) {
      setErr("Enter a trace id: 32 hex characters, or an X-Ray id (1-…-…)");
      return;
    }
    setBusy("trace");
    try {
      setTrace(await api.supportTrace(productId, traceId.trim(), env));
    } catch (ex) {
      setErr((ex as Error).message);
    } finally {
      setBusy("");
    }
  }

  return (
    <div className="observe">
      <h3>Logs and request traces</h3>
      <label className="field inline">
        Environment{" "}
        <select value={env} onChange={(e) => setEnv(e.target.value)}>
          {observe.environments.map((x) => (
            <option key={x}>{x}</option>
          ))}
        </select>
      </label>
      {observe.logs ? (
        <form onSubmit={readLogs} aria-label="Read logs">
          <label className="field inline">
            Component{" "}
            <select value={component} onChange={(e) => setComponent(e.target.value)}>
              {observe.components.map((x) => (
                <option key={x}>{x}</option>
              ))}
            </select>
          </label>{" "}
          <label className="field inline">
            Last{" "}
            <select value={minutes} onChange={(e) => setMinutes(Number(e.target.value))}>
              {WINDOWS.map(([m, label]) => (
                <option key={m} value={m}>
                  {label}
                </option>
              ))}
            </select>
          </label>{" "}
          <label className="field inline">
            Containing{" "}
            <input
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="text or trace id"
            />
          </label>{" "}
          <button className="btn" type="submit" disabled={!component || busy === "logs"}>
            {busy === "logs" ? "Reading…" : "Read logs"}
          </button>
        </form>
      ) : (
        <p className="small muted">
          Log lines can carry customer data, so for this product they open only for groups a workspace admin
          allows.
        </p>
      )}
      <form onSubmit={readTrace} aria-label="Look up a request">
        <label className="field inline">
          Request trace id <input value={traceId} onChange={(e) => setTraceId(e.target.value)} size={36} />
        </label>{" "}
        <button className="btn" type="submit" disabled={busy === "trace"}>
          {busy === "trace" ? "Looking…" : "Look up"}
        </button>
      </form>
      {err && (
        <p className="error-note" role="alert">
          {err}
        </p>
      )}
      {logs && <LogLines logs={logs} />}
      {trace && <TraceView trace={trace} />}
    </div>
  );
}

function LogLines({ logs }: { logs: SupportLogs }) {
  if (!logs.available) return <p className="small muted">The observer couldn't read the logs just now.</p>;
  if (logs.lines.length === 0)
    return (
      <p className="small muted">
        No lines from {logs.component} in {logs.env} in that window.
      </p>
    );
  return (
    <>
      <p className="small muted">
        {logs.lines.length} lines from {logs.component} in {logs.env}, newest last.
      </p>
      <pre className="log-lines" aria-label="Log lines">
        {logs.lines.join("\n")}
      </pre>
    </>
  );
}

function TraceView({ trace }: { trace: SupportTrace }) {
  if (!trace.available)
    return (
      <p className="small muted">
        No spans for {trace.trace_id} in {trace.env}. Traces are kept for the cloud's retention, and a request
        is traced only when the sampler kept it.
      </p>
    );
  const s = trace.summary;
  const byId = new Map(trace.spans.map((x) => [x.span_id, x]));
  const depth = (x: SupportSpan) => {
    let n = 0;
    let p = x.parent ? byId.get(x.parent) : undefined;
    while (p && n < 20) {
      n += 1;
      p = p.parent ? byId.get(p.parent) : undefined;
    }
    return n;
  };
  return (
    <div aria-label="Request trace">
      <p className="small">
        {s.request && (
          <>
            <strong>{s.request.name}</strong>, {s.request.duration_ms} ms, {s.request.status}.{" "}
          </>
        )}
        {s.spans} spans, {s.errors} with errors.
        {s.failed_at && (
          <>
            {" "}
            Failed at <strong>{s.failed_at.name}</strong>
            {s.failed_at.service ? ` (${s.failed_at.service})` : ""}
            {s.failed_at.message ? `: ${s.failed_at.message}` : ""}.
          </>
        )}
        {s.slowest && (
          <>
            {" "}
            Slowest hop: {s.slowest.name}, {s.slowest.duration_ms} ms.
          </>
        )}
      </p>
      <ul className="spans">
        {trace.spans.map((x) => (
          <li key={x.span_id} style={{ paddingLeft: `${depth(x) * 1.25}rem` }}>
            <span className={x.status === "error" ? "error-note" : undefined}>{x.name}</span>{" "}
            <span className="small muted">{x.duration_ms} ms</span>
          </li>
        ))}
      </ul>
    </div>
  );
}
