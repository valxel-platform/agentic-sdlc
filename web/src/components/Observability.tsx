import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import type {
  AlertReview,
  ObservabilityStatus,
  TuningReview,
  AlertVerdict,
  ObservabilityChoice,
  ObservabilityEvidence,
  ObservabilityRec,
} from "../api";

// G4 and G6: each component's targets, the alerts they mean and its dashboard template (ADR 0013).

const CHOICE: Record<string, [string, string]> = {
  keep: ["Keep", "go"],
  reuse: ["Reuse", "plain"],
  new: ["New dashboard template", "wait"],
};

const SEVERITY: Record<string, string> = {
  critical: "pages if agents can't fix it",
  high: "opens an incident",
  warning: "a ticket",
};

// The burn rates behind each alert (ops/observability.py BURN_RATES): how many times faster than
// the month's budget allows.
const BURN: Record<string, [string, number]> = {
  "fast-burn": ["Fast burn", 14.4],
  "medium-burn": ["Medium burn", 6],
  "slow-burn": ["Slow burn", 1],
};

function pct(n: number): string {
  return `${Number((n * 100).toPrecision(3))}%`;
}

/** The alerts a target means, one line each, following the target as it's edited. */
function alertLines(r: ObservabilityRec, availability: number): string[] {
  const budget = 1 - availability / 100;
  return r.alerts.map((a) => {
    const how = SEVERITY[a.severity] ?? a.severity;
    if (a.name === "at-capacity") return `At capacity: ${a.replicas_at} replicas for 15 min, ${how}`;
    const [label, rate] = BURN[a.name] ?? [a.name, 1];
    return `${label}: errors over ${pct(rate * budget)} of requests for ${a.windows.join(" and ")}, ${how}`;
  });
}

/** G4: the proposal per component, editable by whoever can approve. */
// The bucket boundaries every component measures its latency in: a budget is one of them
// (ops/observability.py BUCKETS_MS).
const LATENCY_BUCKETS_MS = [5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000];

export function ObservabilityPlan({
  recs,
  edits,
  onEdit,
  editable,
}: {
  recs: ObservabilityRec[];
  edits: Record<string, ObservabilityChoice>;
  onEdit: (repo: string, change: Partial<ObservabilityChoice>) => void;
  editable: boolean;
}) {
  return (
    <section className="observability" aria-labelledby="obs-h">
      <h3 id="obs-h">Monitoring: targets, alerts and dashboards</h3>
      <p className="small muted">
        Approving records these in the product&rsquo;s governance repo and puts the dashboard in the
        product&rsquo;s Grafana. The alert rules, on how fast the month&rsquo;s error budget is being spent,
        are recorded with them; they don&rsquo;t run yet.
      </p>
      {recs.map((r) => {
        const e = edits[r.repo] ?? {};
        const template = e.template ?? r.template;
        const t = r.templates[template];
        const availability = e.availability_pct ?? r.availability_pct;
        const latency = e.latency_ms ?? (template === r.template ? r.latency_ms : (t?.latency_ms ?? 0));
        const changed = Object.keys(e).length > 1;
        const [label, tone] = changed ? ["Changed", "run"] : (CHOICE[r.choice] ?? [r.choice, "plain"]);
        const name = r.repo.split("/").pop();
        return (
          <div className="obs-row" key={r.repo}>
            <div className="obs-head">
              <strong>{name}</strong> <span className="small faint">{r.role}</span>{" "}
              <span className={`chip ${tone}`}>{label}</span>
            </div>
            <p className="small muted">{r.why}</p>
            <div className="obs-fields">
              <label className="field">
                Dashboard template
                <select
                  value={template}
                  disabled={!editable || r.options.length + (r.options.includes(r.template) ? 0 : 1) < 2}
                  onChange={(ev) => onEdit(r.repo, { template: ev.target.value })}
                >
                  {[...new Set([r.template, ...r.options])].map((id) => (
                    <option key={id} value={id}>
                      {r.templates[id]?.title ?? id} (v{r.templates[id]?.version ?? 1})
                    </option>
                  ))}
                </select>
              </label>
              <label className="field">
                Availability target (%)
                <input
                  type="number"
                  inputMode="decimal"
                  min={90}
                  max={99.99}
                  step={0.01}
                  value={availability}
                  disabled={!editable}
                  onChange={(ev) => onEdit(r.repo, { availability_pct: Number(ev.target.value) })}
                />
              </label>
              {t?.sli ? (
                <label className="field">
                  Latency budget (ms)
                  <select
                    value={latency}
                    disabled={!editable}
                    onChange={(ev) => onEdit(r.repo, { latency_ms: Number(ev.target.value) })}
                  >
                    {[...new Set([...LATENCY_BUCKETS_MS, latency])]
                      .sort((a, b) => a - b)
                      .map((ms) => (
                        <option key={ms} value={ms} disabled={!LATENCY_BUCKETS_MS.includes(ms)}>
                          {ms.toLocaleString()}
                        </option>
                      ))}
                  </select>
                </label>
              ) : (
                <p className="small faint">
                  No request target for this kind of component: its dashboard shows what it publishes.
                </p>
              )}
            </div>
            {r.alerts.length > 0 && (
              <ul className="plain-list small obs-alerts">
                {alertLines(r, availability).map((line) => (
                  <li key={line}>{line}</li>
                ))}
              </ul>
            )}
          </div>
        );
      })}
    </section>
  );
}

/** What changed from the proposal, to send with the approval; empty when nothing did. */
export function changedChoices(
  recs: ObservabilityRec[],
  edits: Record<string, ObservabilityChoice>,
): ObservabilityChoice[] {
  return recs
    .map((r) => edits[r.repo])
    .filter((e): e is ObservabilityChoice => !!e && Object.keys(e).length > 1);
}

/** G6: each component's plan, and whether staging had traffic to show on its dashboard. */
export function ObservabilityEvidencePanel({ ev }: { ev: ObservabilityEvidence }) {
  return (
    <div>
      <h4>Monitoring</h4>
      <ul className="plain-list small">
        {ev.components.map((c) => (
          <li key={c.repo}>
            <span className={`chip ${c.staging === "data" ? "go" : c.staging === "none" ? "wait" : "plain"}`}>
              {c.staging === "data"
                ? "Traffic in staging"
                : c.staging === "none"
                  ? "No traffic in staging"
                  : "Not checked"}
            </span>{" "}
            <strong>{c.repo.split("/").pop()}</strong>{" "}
            <span className="muted">
              {c.template} v{c.version}, {c.availability_pct}% available
              {c.latency_ms ? `, ${c.latency_ms} ms budget` : ""}
              {c.draft ? " (new dashboard template)" : ""}
            </span>
          </li>
        ))}
      </ul>
      {ev.pr && (
        <p className="small">
          Recorded in{" "}
          <a href={ev.pr} target="_blank" rel="noopener noreferrer">
            the governance pull request
          </a>
          .
        </p>
      )}
    </div>
  );
}

const ALERT_NAME: Record<string, string> = {
  "fast-burn": "fast burn",
  "medium-burn": "medium burn",
  "slow-burn": "slow burn",
  "at-capacity": "at capacity",
};

/** An incident's postmortem: was each SLO alert useful or noise, and should one have caught it
 * where none fired? The monthly tuning review learns from the answers. Every answer is optional. */
export function AlertReviewPanel({
  review,
  verdicts,
  onChange,
  editable,
}: {
  review: AlertReview;
  verdicts: AlertVerdict[];
  onChange: (verdicts: AlertVerdict[]) => void;
  editable: boolean;
}) {
  const of = (component: string, alert: string) =>
    verdicts.find((v) => v.component === component && v.alert === alert)?.verdict;
  const set = (component: string, alert: string, verdict: AlertVerdict["verdict"] | null) =>
    onChange([
      ...verdicts.filter((v) => !(v.component === component && v.alert === alert)),
      ...(verdict ? [{ component, alert, verdict }] : []),
    ]);
  return (
    <section className="alert-review" aria-labelledby="alert-review-h">
      <h3 id="alert-review-h">The alerts</h3>
      <p className="small muted">
        Your answers tune the targets and alerts: three alerts judged noise, or one incident no alert caught,
        bring a proposed change in the next monthly review.
      </p>
      {review.fired.map((f) => (
        <fieldset key={`${f.component}-${f.alert}`} className="field" disabled={!editable}>
          <legend>
            {f.component}: {ALERT_NAME[f.alert] ?? f.alert}
          </legend>
          {(["useful", "noise"] as const).map((v) => (
            <label key={v} className="radio">
              <input
                type="radio"
                name={`verdict-${f.component}-${f.alert}`}
                checked={of(f.component, f.alert) === v}
                onChange={() => set(f.component, f.alert, v)}
              />
              <span>{v === "useful" ? "Useful: it led to a real fix" : "Noise: nothing needed doing"}</span>
            </label>
          ))}
        </fieldset>
      ))}
      {review.unalerted.map((c) => (
        <label key={c} className="check">
          <input
            type="checkbox"
            disabled={!editable}
            checked={of(c, "") === "missed"}
            onChange={(e) => set(c, "", e.target.checked ? "missed" : null)}
          />
          <span>
            An alert from <strong>{c}</strong> should have caught this
          </span>
        </label>
      ))}
    </section>
  );
}

function when(iso?: string): string {
  if (!iso) return "";
  const d = new Date(iso);
  return Number.isNaN(d.getTime())
    ? iso
    : d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

/** A product's monitoring targets and its tuning review, with "Review now" for its owners and
 * architects. The review only proposes: its changes are a pull request someone merges. */
export function MonitoringPanel({ productId }: { productId: string }) {
  const [status, setStatus] = useState<ObservabilityStatus | null>(null);
  const [result, setResult] = useState<TuningReview | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const load = useCallback(() => {
    Promise.resolve()
      .then(() => api.observabilityStatus(productId))
      .then((s) => setStatus(s ?? null))
      .catch(() => setStatus(null));
  }, [productId]);
  useEffect(load, [load]);
  if (!status || status.components.length === 0) return null;

  async function review() {
    setBusy(true);
    setError("");
    try {
      setResult(await api.reviewObservability(productId));
      load();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  const last = status.last_review;
  return (
    <section className="monitoring" aria-labelledby={`monitoring-${productId}`}>
      <h3 id={`monitoring-${productId}`}>Monitoring targets</h3>
      <ul className="plain-list small">
        {status.components.map((c) => (
          <li key={c.repo}>
            <strong>{c.repo.split("/").pop()}</strong>{" "}
            <span className="muted">
              {c.availability_pct}% available{c.latency_ms ? `, ${c.latency_ms} ms budget` : ""} ({c.template}{" "}
              v{c.version})
            </span>
          </li>
        ))}
      </ul>
      <p className="small muted">
        {last.at ? (
          <>
            Last tuning review {when(last.at)}
            {last.by ? ` (asked for by ${last.by})` : " (monthly)"}:{" "}
            {last.changes
              ? `${last.changes} change${last.changes === 1 ? "" : "s"} proposed`
              : "nothing to change"}
            {last.pr && (
              <>
                {" "}
                ·{" "}
                <a href={last.pr} target="_blank" rel="noopener noreferrer">
                  its pull request
                </a>
              </>
            )}
            .
          </>
        ) : (
          "Not reviewed yet: the tool reviews each product monthly, and after a postmortem calls an alert noise or missed."
        )}
      </p>
      {status.can_review && (
        <div className="row">
          <button
            type="button"
            className="btn secondary"
            disabled={busy || status.wait_minutes > 0}
            onClick={review}
          >
            {busy ? "Reviewing…" : "Review now"}
          </button>
          <span className="small muted">
            {status.wait_minutes > 0
              ? `Reviewed a moment ago: again in ${status.wait_minutes} min.`
              : "Reads the last 28 days in production. It proposes; nothing changes until its pull request merges."}
          </span>
        </div>
      )}
      {error && (
        <p role="alert" className="small">
          {error}
        </p>
      )}
      {result && (
        <div role="status" className="small">
          {result.changes.length === 0 ? (
            <p>Nothing to change: the targets fit what production did.</p>
          ) : (
            <>
              <p>
                {result.changes.length} change{result.changes.length === 1 ? "" : "s"} proposed in{" "}
                <a href={result.pr} target="_blank" rel="noopener noreferrer">
                  a pull request
                </a>
                :
              </p>
              <ul className="plain-list">
                {result.changes.map((c) => (
                  <li key={`${c.repo}-${c.field}`}>
                    <strong>{c.repo.split("/").pop()}</strong> {c.field}: {String(c.from)} → {String(c.to)}.{" "}
                    <span className="muted">{c.why}</span>
                  </li>
                ))}
              </ul>
            </>
          )}
        </div>
      )}
    </section>
  );
}
