import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import {
  api,
  PROFILE_HELP,
  PROFILE_LABEL,
  type AgentNote,
  type AgentEvals,
  type AlertVerdict,
  type LineComment,
  type EvalChoice,
  type ObservabilityChoice,
  type PendingItem,
  type ReleaseCandidate,
  type ReleaseTraceability,
  type Triage,
} from "../api";
import { CommentableDoc, DecisionBrief } from "./DecisionBrief";
import { IndependentReviews } from "./IndependentReviews";
import {
  AlertReviewPanel,
  ObservabilityEvidencePanel,
  ObservabilityPlan,
  changedChoices,
} from "./Observability";
import { EvalCoverage, EvalPlan, evalChoices } from "./Evals";
import { Mockups } from "./Mockups";
import { Readiness } from "./Readiness";
import { RuleProposalsPanel, useRuleAnswers } from "./RuleProposals";
import { ScreensBuilt } from "./ScreensBuilt";
import { Md } from "../components/Md";
import {
  PRODUCT_CAUSES,
  ACTION_LABEL,
  ARTIFACTS,
  GATES,
  HORIZONS,
  MODELS,
  PHASES,
  RISK,
  SEVERITY,
  gateLabel,
  money,
  threadPath,
} from "../vocab";
import { ArtifactBody } from "./Artifact";
import { QualityTable } from "./Quality";
import { AgentSessions } from "./AgentSessions";
import { AlarmsFiring, AwsResourcesTable, SelfProvisionedList } from "./AwsResources";
import {
  DesignReviewPanel,
  ImpactPanel,
  KnowledgePanel,
  RepoPlans,
  RulesPanel,
  SimilarList,
} from "./External";

const DELIVERY_FAILED: Record<string, string> = {
  build: "The OpenChoreo build failed",
  change_set: "The change set failed in its own environment",
  dev: "The dev deployment failed",
  staging: "The staging deployment failed",
  production: "The production deployment failed",
};

type Mode =
  null | "revise" | "takeover" | "abort" | "resolve" | "retry" | "accept" | "continue" | "change" | "stop";

/** Why work is sent back, so repeated corrections can be found and fixed at their source. */
const REASONS: [string, string][] = [
  ["missing_requirement", "Something required is missing"],
  ["wrong_scope", "Scope is wrong"],
  ["wrong_approach", "Wrong approach"],
  ["unclear", "Unclear or ambiguous"],
  ["quality", "Quality isn't good enough"],
  ["format", "Format or structure"],
  ["compliance", "Compliance or security"],
  ["other", "Something else"],
];

/** "Remember this": the correction becomes a proposed lesson for this product's future features. */
function RememberField({
  on,
  setOn,
  lesson,
  setLesson,
}: {
  on: boolean;
  setOn: (v: boolean) => void;
  lesson: string;
  setLesson: (v: string) => void;
}) {
  return (
    <div className="field">
      <label className="radio">
        <input
          id="decision-remember"
          type="checkbox"
          checked={on}
          onChange={(e) => setOn(e.target.checked)}
        />
        <span>Remember this for future features</span>
      </label>
      {on && (
        <label className="field">
          The lesson, in one line (optional: otherwise it's written from your feedback)
          <input
            id="decision-lesson"
            value={lesson}
            maxLength={400}
            onChange={(e) => setLesson(e.target.value)}
            placeholder="e.g. Every spec says how long data is kept"
          />
        </label>
      )}
      <p className="small faint">
        It's proposed as a pull request to the product's governance repo. Once merged, agents follow it.
      </p>
    </div>
  );
}

const SEV_TONE: Record<string, string> = {
  critical: "stop",
  high: "stop",
  medium: "wait",
  low: "plain",
  info: "plain",
};

function tomorrow(): string {
  return new Date(Date.now() + 86400000).toISOString().slice(0, 10);
}

/** What's being decided, the evidence, and the actions this person is allowed to take. */
const NOTE_LABEL: Record<AgentNote["kind"], string> = {
  open: "Open question",
  changed: "Changed",
  assumed: "Assumed",
  "traded off": "Traded off",
};

/** What the agents assumed, changed, traded off and couldn't settle: open questions first. */
function AgentNotes({ notes, onComment }: { notes: AgentNote[]; onComment?: (text: string) => void }) {
  return (
    <div>
      <h3>The agents' notes</h3>
      {notes.some((n) => n.kind === "assumed") && (
        <p className="small">
          Approving confirms what the agents assumed. If an assumption is wrong, ask for changes instead.
        </p>
      )}
      <ul className="plain-list small">
        {notes.map((n, i) => (
          <li key={i}>
            <strong>{NOTE_LABEL[n.kind]}:</strong> {n.text}
            {(n.task || (n.phase && n.phase !== "")) && (
              <span className="faint">
                {" "}
                ({n.task ? `${n.task}, ${n.repo?.split("/").pop() ?? ""}` : n.phase})
              </span>
            )}
            {onComment && (
              <>
                {" "}
                <button
                  type="button"
                  className="linkish add-comment"
                  onClick={() => onComment(`${NOTE_LABEL[n.kind]}: ${n.text}`)}
                >
                  Add as comment
                </button>
              </>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}

/** Whether a release's traceability has anything for the approver to look at. */
function traceIssues(t: ReleaseTraceability): boolean {
  return !t.complete || t.deferred.length > 0 || t.drift.length > 0 || !!t.drift_error;
}

/** G6: what isn't traced to passing tests, what the plan defers, and how the work tracker differs
 * from the tool's matrix. Shown under "Worth a look"; a clean trace is one line in the evidence. */
function ReleaseTrace({ t }: { t: ReleaseTraceability }) {
  const shown = t.drift.slice(0, 3);
  const more = t.drift.slice(3);
  return (
    <div role={t.blocks ? "alert" : "status"}>
      <h4>Traceability</h4>
      {!t.complete && (
        <>
          <p className="small">
            {t.blocks
              ? "Releasing needs these closed, or an override with your reason:"
              : "Gaps (a hotfix isn't held for them):"}
          </p>
          <ul className="plain-list small">
            {t.gaps.map((g) => (
              <li key={g}>{g}</li>
            ))}
          </ul>
        </>
      )}
      {t.deferred.length > 0 && (
        <p className="small">
          Approving accepts what the plan defers: {t.deferred.map((d) => `${d.id} (${d.reason})`).join("; ")}
        </p>
      )}
      {t.drift.length > 0 && (
        <>
          <p className="small">
            {t.drift_blocks
              ? `The work tracker differs from the matrix in ${t.drift.length} place${t.drift.length === 1 ? "" : "s"} (this product holds releases for it):`
              : `The work tracker differs from the matrix in ${t.drift.length} place${t.drift.length === 1 ? "" : "s"}. It doesn't hold the release.`}
          </p>
          <ul className="plain-list small">
            {shown.map((d) => (
              <li key={d}>{d}</li>
            ))}
          </ul>
          {more.length > 0 && (
            <details>
              <summary className="small">{more.length} more</summary>
              <ul className="plain-list small">
                {more.map((d) => (
                  <li key={d}>{d}</li>
                ))}
              </ul>
            </details>
          )}
        </>
      )}
      {t.drift_error && <p className="small muted">The work tracker couldn't be checked: {t.drift_error}</p>}
    </div>
  );
}

/** Stop, drop or cancel: out of the row of everyday answers, behind "More actions", so it isn't
 * clicked by mistake next to Approve. */
function MoreActions({ children }: { children: React.ReactNode }) {
  return (
    <details className="more-actions">
      <summary>More actions</summary>
      <div className="more-actions-body">{children}</div>
    </details>
  );
}

/** G6: the product's own agents, by their evals, against the last release that changed them. */
function AgentEvalsPanel({ rows }: { rows: AgentEvals[] }) {
  const stage: Record<string, string> = { pr: "Recorded responses (PR)", dev: "Real model (dev)" };
  // A knowledge repo's evals are its golden set: recall on the PR, the real embedding model in dev.
  const knowledgeStage: Record<string, string> = { pr: "Golden set (PR)", dev: "Real models (dev)" };
  const pct = (v: number | null | undefined) => (v == null ? "–" : `${Math.round(v * 100)}%`);
  return (
    <div role="status">
      <h3>The agents and knowledge this change ships</h3>
      <table className="quality">
        <caption className="visually-hidden">Agent evals by stage, against the previous release</caption>
        <thead>
          <tr>
            <th scope="col">Agent</th>
            <th scope="col">Evals</th>
            <th scope="col">Passed</th>
            <th scope="col">Last release</th>
            <th scope="col">Change</th>
          </tr>
        </thead>
        <tbody>
          {rows.flatMap((r) =>
            Object.entries(r.stages).map(([st, e]) => (
              <tr key={`${r.repo}-${st}`}>
                <th scope="row">{r.repo.split("/").pop()}</th>
                <td>{(r.role === "knowledge" ? knowledgeStage : stage)[st] ?? st}</td>
                <td>
                  {e.passed} of {e.passed + e.failed} ({pct(e.rate)})
                </td>
                <td>
                  {r.previous[st] ? `${pct(r.previous[st].rate)} (${r.previous_feature})` : "first release"}
                </td>
                <td>
                  {r.change[st] == null
                    ? "–"
                    : `${r.change[st] >= 0 ? "+" : ""}${Math.round(r.change[st] * 100)} points`}
                </td>
              </tr>
            )),
          )}
        </tbody>
      </table>
    </div>
  );
}

/** G6 for a shared lane: approving tags each release candidate's commit as the stable version. */
function ReleaseCandidates({ items }: { items: ReleaseCandidate[] }) {
  const said = { published: "published", missing: "not in GitHub Packages yet", unknown: "not checked" };
  return (
    <div role={items.some((p) => p.status === "missing") ? "alert" : "status"}>
      <h3>Packages</h3>
      <p className="small">
        Approving tags the same commit as the stable version, and the release workflow publishes it.
      </p>
      <ul className="plain-list small">
        {items.map((p) => (
          <li key={p.repo}>
            {p.repo}: {p.rc} becomes v{p.version} ({said[p.status]}
            {p.package ? `, ${p.package.type} ${p.package.name}` : ""})
          </li>
        ))}
      </ul>
    </div>
  );
}

const CONFIDENCE_LABEL: Record<string, string> = {
  high: "High confidence",
  medium: "Medium confidence",
  low: "Low confidence",
  unknown: "Not enough history",
};
const CONFIDENCE_TONE: Record<string, string> = { high: "go", medium: "wait", low: "stop", unknown: "plain" };
const DOC_NAME: Record<string, string> = { spec: "Spec", design: "UX design", architecture: "Architecture" };

export function DecisionPanel({
  item,
  featureId,
  onDone,
}: {
  item: PendingItem;
  featureId: string;
  onDone: () => void;
}) {
  // When the panel opened (reset whenever a different item is shown).
  const [opened, setOpened] = useState(() => Date.now());
  const [mode, setMode] = useState<Mode>(null);
  const [feedback, setFeedback] = useState("");
  const [budget, setBudget] = useState("");
  const [days, setDays] = useState("");
  const [content, setContent] = useState("");
  const [picked, setPicked] = useState<string[] | null>(null);
  const [retire, setRetire] = useState<string[]>([]);
  const [nextReview, setNextReview] = useState("");
  const [reason, setReason] = useState("");
  const [override, setOverride] = useState("");
  const [waiver, setWaiver] = useState("");
  const mustAccept = [
    ...new Set([...(item.knowledge?.must_accept ?? []), ...(item.rules?.must_accept ?? [])]),
  ];
  const [acceptUnread, setAcceptUnread] = useState(false);
  const ruled = useRuleAnswers(item.interrupt_id, item.rule_proposals);
  const [remember, setRemember] = useState(false);
  const [lesson, setLesson] = useState("");
  const [comments, setComments] = useState<LineComment[]>([]);
  const [ux, setUx] = useState<boolean | null>(null);
  const [ship, setShip] = useState<string | null>(null); // G1: a release id, "" for on its own
  // G4: what the architect changed in the proposed observability plan, by component.
  const [obsEdits, setObsEdits] = useState<Record<string, ObservabilityChoice>>({});
  // G4: what people changed in the proposed agent eval plans, by agent (ADR 0017).
  const [evalEdits, setEvalEdits] = useState<Record<string, EvalChoice>>({});
  // A postmortem: on-call's verdicts on the alerts (ADR 0013).
  const [verdicts, setVerdicts] = useState<AlertVerdict[]>([]);
  const [broke, setBroke] = useState("");
  const [docView, setDocView] = useState<"read" | "comment">("read");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  useEffect(() => {
    setOpened(Date.now());
    setObsEdits({});
    setVerdicts([]);
    setMode(null);
    setFeedback("");
    setBudget("");
    setDays("");
    setContent(item.content ?? "");
    setErr("");
    setPicked(null);
    setReason("");
    setRemember(false);
    setLesson("");
    setOverride("");
    setRetire([]);
    setNextReview(item.next_review ?? "");
    setComments([]);
    setDocView("read");
    setUx(null);
    setShip(null);
  }, [item.interrupt_id, item.content, item.next_review]);

  // Time with this decision open and in view, reported every 15 s (the server keeps it per person and
  // never counts faster than time passes). Batch approval needs it, unless the feature is express.
  useEffect(() => {
    if (!item.can_decide || item.type !== "gate") return;
    let last = Date.now();
    const tick = () => {
      const now = Date.now();
      const seconds = Math.min(60, (now - last) / 1000);
      last = now;
      if (document.visibilityState === "visible" && seconds > 0)
        api.reading(featureId, item.interrupt_id, seconds).catch(() => {});
    };
    const timer = window.setInterval(tick, 15000);
    const onHide = () => {
      if (document.visibilityState === "hidden") tick();
      else last = Date.now(); // time away doesn't count
    };
    document.addEventListener("visibilitychange", onHide);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onHide);
      tick();
    };
  }, [featureId, item.interrupt_id, item.can_decide, item.type]);

  const [newDate, setNewDate] = useState("");
  const [launchDate, setLaunchDate] = useState("");
  const [must, setMust] = useState<string[] | null>(null);

  async function send(decision: string, extra: Record<string, unknown> = {}) {
    setBusy(true);
    setErr("");
    // Time spent with the item open counts as the human's active minutes (capped at two hours).
    const minutes = Math.min(120, Math.round(((Date.now() - opened) / 60000) * 10) / 10);
    try {
      await api.decide(featureId, item.interrupt_id, {
        decision,
        feedback,
        active_minutes: minutes,
        ...(reason ? { reason } : {}),
        ...(decision === "revise" && comments.length ? { comments } : {}),
        ...((decision === "revise" || decision === "approve") && ruled.ready.length
          ? { rule_answers: ruled.ready }
          : {}),
        ...(remember ? { remember: true, ...(lesson.trim() ? { lesson: lesson.trim() } : {}) } : {}),
        ...extra,
      });
      ruled.forget();
      onDone();
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  function addNote(text: string) {
    setComments((cs) => (cs.some((c) => c.text === text) ? cs : [...cs, { quote: "", text }]));
  }

  const dateGate = item.gate === "release_date";
  const gate = dateGate
    ? {
        name: "Release date",
        question: "Its date has come and not everything is ready",
        approve: "Ship what's ready",
      }
    : item.gate === "release"
      ? item.model === "launch"
        ? { name: "Release", question: "Launch these features together?", approve: "Launch" }
        : { name: "Release", question: "Ship this release train?", approve: "Approve release" }
      : item.gate
        ? GATES[item.gate]
        : undefined;
  const fitCheck = item.phase === "fit";
  const issues = item.design_issues ?? [];
  const reopenTo = [...new Set(issues.map((i) => i.document))].filter((d) => item.allowed?.includes(d));
  const incidentGate = item.gate === "incident" || item.gate === "postmortem";
  const inceptionGate = item.gate === "brief" || item.gate === "product";
  const programGate = item.gate === "g1p" || item.gate === "program_release";
  const reviewGate = item.gate === "review";
  const roadmapGate =
    item.gate === "g0" || item.gate === "release" || incidentGate || inceptionGate || reviewGate;
  const stopLabel =
    item.gate === "g0"
      ? "Drop initiative"
      : item.gate === "release"
        ? "Cancel release"
        : inceptionGate
          ? "Stop this product"
          : "Stop feature";
  const chosen = picked ?? (item.actions ?? []).map((a) => a.id);
  const heading =
    item.type === "escalation" && item.phase === "delivery"
      ? (DELIVERY_FAILED[item.wait ?? ""] ?? "Delivery failed")
      : item.type === "escalation" && item.phase === "security"
        ? "Security findings block this change"
        : item.type === "escalation" && item.phase === "provisioning"
          ? "Setting up a new repository failed"
          : fitCheck
            ? "The design and the architecture don't fit together"
            : item.type === "escalation"
              ? `${PHASES[item.phase ?? ""] ?? item.phase} needs a person`
              : item.type === "handback"
                ? `You took over ${gateLabel(item.gate)}`
                : reviewGate
                  ? "Is this initiative moving its goal?"
                  : (gate?.question ?? "Decision");
  const kind = item.artifact?.kind;
  const delivery = item.phase === "delivery";
  const security = item.phase === "security";
  const fixLabel = item.stage === "pr" ? "Have agents fix them" : "Scan again";
  const canRevise = item.allowed ? item.allowed.includes("revise") : true;
  // Whether the person changed the document they were given (only then is it sent).
  const edited = content.trim() !== "" && content.trim() !== (item.content ?? "").trim();
  const learnable = !roadmapGate && !delivery && !security;
  const retryLabel =
    {
      build: "Rebuild",
      change_set: "Try the environment again",
      dev: "Deploy again",
      staging: "Deploy again",
      production: "Ask for G6 again",
    }[item.wait ?? ""] ?? "Try again";

  const noTraffic = item.observability_evidence?.missing_data ?? [];
  const attention =
    !!item.refused ||
    (!!item.traceability && traceIssues(item.traceability)) ||
    (item.alarms_firing?.length ?? 0) > 0 ||
    noTraffic.length > 0;
  const knowing =
    !!item.roadmap_fit ||
    !!item.enhances?.id ||
    (item.related_features?.length ?? 0) > 0 ||
    !!item.design_review ||
    !!item.rules ||
    !!item.separation;
  const suites = item.quality?.suites ?? [];
  const failing = suites.filter((q) => q.state !== "passed").length;
  // What the folded evidence holds, for its one-line summary.
  const evidence = [
    suites.length > 0 &&
      (failing
        ? `${failing} of ${suites.length} test and security suites need a look`
        : `${suites.length} test and security suite${suites.length === 1 ? "" : "s"} passed`),
    item.traceability && !traceIssues(item.traceability) && "every requirement traced",
    (item.packages?.length ?? 0) > 0 &&
      `${item.packages!.length} package${item.packages!.length === 1 ? "" : "s"}`,
    (item.agent_evals?.length ?? 0) > 0 && "agent evals",
    (item.agent_sessions?.length ?? 0) > 0 &&
      `${item.agent_sessions!.length} agent session${item.agent_sessions!.length === 1 ? "" : "s"}`,
    (item.performance?.length ?? 0) > 0 && "performance tests",
    (item.instrumentation?.events.length ?? 0) > 0 && "goal measurement",
    (item.pull_requests?.length ?? 0) > 0 &&
      `${item.pull_requests!.length} pull request${item.pull_requests!.length === 1 ? "" : "s"}`,
    item.type === "gate" && (item.independent_reviews?.length ?? 0) > 0 && "independent reviews",
    (item.observability_evidence?.components.length ?? 0) > 0 && "monitoring",
  ].filter((x): x is string => typeof x === "string");
  // Opened by default when something in it isn't clean.
  const evidenceOpen =
    failing > 0 ||
    (item.instrumentation?.missing.length ?? 0) > 0 ||
    (item.type === "gate" && (item.independent_reviews ?? []).some((r) => r.state === "failure"));

  return (
    <section className="panel decision" aria-labelledby="decision-q">
      <div>
        <p className="muted small">
          <Link to={threadPath(featureId)}>{featureId}</Link>
          {item.title ? ` ${item.title}` : ""}
        </p>
        <h2 id="decision-q" className="q">
          {heading}
        </h2>
        {item.type === "gate" && (
          <p className="muted">
            {item.lanes && item.lanes.length > 1
              ? `${gateLabel(item.gate)}, decided by each lane in turn: ${item.lanes.join(" then ")}. This is ${item.lane}'s decision.`
              : `${gateLabel(item.gate)}, decided by ${item.approvers.join(" or ")}.`}
          </p>
        )}
        {item.type === "escalation" && <p className="muted">{item.reason}</p>}
        {item.type === "escalation" && item.triage && <TriagePanel triage={item.triage} />}
        {security && (
          <p className="muted small" style={{ marginTop: 6 }}>
            {item.stage === "pr"
              ? "Agents can fix these and push to the same pull requests. "
              : "Fix forward, then scan again. "}
            Accepting the risk records a waiver with your reason, valid for up to {item.max_waiver_days ?? 90}{" "}
            days.
          </p>
        )}
        {delivery && (
          <p className="muted small" style={{ marginTop: 6 }}>
            {retryLabel} tries the failed step again. Carry on anyway moves the feature forward without it.
          </p>
        )}
        {item.type === "handback" && (
          <p className="muted">
            {item.content
              ? "Edit the document below, then hand it back: your version is kept, and the agents learn from what you changed."
              : "Finish the work yourself, then hand it back so the pipeline continues."}
          </p>
        )}
      </div>

      {item.type === "gate" && item.safe_mode && (
        <div className="safe-mode" role="status">
          <strong>Safe mode.</strong> {item.safe_mode.says}{" "}
          {item.safe_mode.fix
            ? `Fix in: ${item.safe_mode.fix.note} (${item.safe_mode.fix.by}).`
            : "No fix marked yet."}{" "}
          {item.safe_mode.normal_checks} of {item.safe_mode.needed} normal checks so far.
          {item.second_critic && (
            <p className="small">
              <span className={`chip ${item.second_critic.agrees ? "go" : "stop"}`}>
                {item.second_critic.agrees ? "Second critic agrees" : "Second critic disagrees"}
              </span>{" "}
              {item.second_critic.says}
            </p>
          )}
        </div>
      )}

      {item.type === "gate" && item.confidence && (
        <p className="small muted confidence" data-level={item.confidence.level}>
          <span className={`chip ${CONFIDENCE_TONE[item.confidence.level]}`}>
            {CONFIDENCE_LABEL[item.confidence.level]}
          </span>{" "}
          {item.confidence.says}
        </p>
      )}

      {attention && (
        <section className="attention" aria-labelledby="attention-h">
          <h3 id="attention-h" className="decision-sec">
            Worth a look before you decide
          </h3>
          {item.refused && (
            <p role="alert" className="small">
              {item.refused}
            </p>
          )}
          {item.traceability && traceIssues(item.traceability) && <ReleaseTrace t={item.traceability} />}
          {item.alarms_firing && item.alarms_firing.length > 0 && (
            <div role="status">
              <h4>Alarms firing before production</h4>
              <p className="small">
                On AWS services this feature created or its components use. Approving ships with them firing.
              </p>
              <AlarmsFiring alarms={item.alarms_firing} />
            </div>
          )}
          {noTraffic.length > 0 && (
            <div role="status">
              <h4>No traffic in staging</h4>
              <p className="small">
                The observer saw no requests in staging for{" "}
                {noTraffic.map((r) => r.split("/").pop()).join(", ")} in the last day, so their dashboards and
                alerts can&rsquo;t be checked yet. Either nothing exercised them, or their metrics
                aren&rsquo;t named as the template expects.
              </p>
            </div>
          )}
        </section>
      )}

      <h3 className="decision-sec">What you&rsquo;re approving</h3>
      {item.type === "gate" && !reviewGate && item.gate !== "incident" && (
        <DecisionBrief featureId={featureId} interruptId={item.interrupt_id} />
      )}

      {item.summary && <p>{item.summary}</p>}
      {programGate && item.preview && (
        <section>
          <h3>Program evidence</h3>
          <div style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{item.preview}</div>
        </section>
      )}

      {item.type !== "handback" && !roadmapGate && (
        <dl className="facts">
          {item.score != null && (
            <div>
              <dt>Evaluator score</dt>
              <dd>{item.score.toFixed(2)}</dd>
            </div>
          )}
          {item.loops != null && (
            <div>
              <dt>Agent attempts</dt>
              <dd>{item.loops}</dd>
            </div>
          )}
          <div>
            <dt>Spent so far</dt>
            <dd>
              {money(item.cost_usd)} of {money(item.budget_usd)}
            </dd>
          </div>
          {item.risk_tier && (
            <div>
              <dt>Risk</dt>
              <dd>{RISK[item.risk_tier] ?? item.risk_tier}</dd>
            </div>
          )}
        </dl>
      )}

      {security && item.blocking && (
        <div>
          <h3>Blocking findings</h3>
          <ul className="sec-findings">
            {item.blocking.map((f) => (
              <li key={f.fingerprint}>
                <span className={`chip ${SEV_TONE[f.severity] ?? "plain"}`}>{f.severity}</span>
                <span>
                  {f.url ? (
                    <a href={f.url} target="_blank" rel="noreferrer">
                      {f.title}
                    </a>
                  ) : (
                    f.title
                  )}
                </span>
                <span className="small muted">
                  {f.repo.split("/").pop()}, {f.tool}
                  {f.rule ? `, ${f.rule}` : ""}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}

      {fitCheck && item.fit && (
        <div>
          <h3>What doesn't fit</h3>
          <ul className="findings">
            {item.fit.map((f) => (
              <li key={f.text}>
                <span className="chip plain">
                  {f.to === "design" ? "Design should change" : "Architecture should change"}
                </span>{" "}
                {f.text}
              </li>
            ))}
          </ul>
          <p className="small muted">
            Both were approved separately; this was checked before planning starts. Send one back with these
            as its feedback, or carry on and say why.
          </p>
        </div>
      )}

      {issues.length > 0 && (
        <div>
          <h3>What build found wrong with the approved documents</h3>
          <ul className="findings">
            {issues.map((i) => (
              <li key={`${i.task}-${i.by}-${i.document}`}>
                <span className="chip plain">{DOC_NAME[i.document]}</span> {i.section ? `${i.section}: ` : ""}
                {i.problem}
                <span className="small muted">
                  {" "}
                  Evidence: {i.evidence || "none given"} ({i.by} on {i.task})
                </span>
              </li>
            ))}
          </ul>
          <p className="small muted">
            Reopening sends the document back with this as its feedback, plus anything you add. Its gate
            decides again, then the plan and the build run again on the same branch.
          </p>
        </div>
      )}

      {item.type === "gate" && item.ship && (
        <div className="ux-choice">
          <h3>How does this ship?</h3>
          <label className="small" htmlFor="ship-choice">
            When it&apos;s approved at G6
          </label>{" "}
          <select
            id="ship-choice"
            value={ship ?? item.ship.current.release_id ?? ""}
            disabled={!item.can_decide}
            onChange={(e) => setShip(e.target.value)}
          >
            <option value="">On its own, as soon as it&apos;s approved</option>
            {item.ship.releases.map((r) => (
              <option key={r.id} value={r.id}>
                With {r.id} {r.title} ({r.model === "train" ? "train" : "launch"}
                {r.target_date ? `, ${r.target_date}` : ""})
              </option>
            ))}
          </select>
          <p className="small muted">{item.ship.current.why}. It can change until the feature reaches G6.</p>
        </div>
      )}

      {item.type === "gate" && item.flag_warning && (
        <p className="warn-note" role="status">
          {item.flag_warning}
        </p>
      )}

      {item.type === "gate" && item.readiness && <Readiness r={item.readiness} />}

      {item.type === "gate" && item.launch && (
        <fieldset className="launch-choice">
          <legend>The launch: {item.launch.title}</legend>
          <p className="small muted">
            The first initiative is the product's launch. Its features go live together on its date; it can't
            ship without its must-haves.
          </p>
          <label className="field">
            Launch date (optional)
            <input
              type="date"
              value={launchDate}
              min={tomorrow()}
              disabled={!item.can_decide}
              onChange={(e) => setLaunchDate(e.target.value)}
            />
          </label>
          <p className="small">Must-haves</p>
          {item.launch.features.map((f) => (
            <label className="check" key={f}>
              <input
                type="checkbox"
                checked={(must ?? item.launch!.must).includes(f)}
                disabled={!item.can_decide}
                onChange={(e) => {
                  const cur = must ?? item.launch!.must;
                  setMust(e.target.checked ? [...cur, f] : cur.filter((x) => x !== f));
                }}
              />
              <span>{f}</span>
            </label>
          ))}
        </fieldset>
      )}

      {item.ux_design && (
        <div className="ux-choice">
          <h3>UX design</h3>
          <label className="check">
            <input
              type="checkbox"
              checked={ux ?? item.ux_design.runs}
              disabled={!item.can_decide}
              onChange={(e) => setUx(e.target.checked)}
            />
            <span>Design the screens (UX design and its approval run before planning)</span>
          </label>
          <p className="small muted">
            {(ux ?? item.ux_design.runs)
              ? "Runs: the feature changes what people see."
              : "Skipped: nothing people see changes."}
            {item.ux_design.why ? ` ${item.ux_design.why}.` : ""}
          </p>
        </div>
      )}

      {!security && !fitCheck && item.findings && item.findings.length > 0 && (
        <div>
          <h3>{delivery ? "What went wrong" : "What the evaluators found"}</h3>
          <ul className="findings">
            {item.findings.map((f) => (
              <li key={f}>
                {f}
                {item.can_decide && canRevise && item.type === "gate" && (
                  <>
                    {" "}
                    <button type="button" className="linkish add-comment" onClick={() => addNote(f)}>
                      Add as comment
                    </button>
                  </>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}

      {item.type === "gate" && item.stuck && (
        <div className="note" role="status">
          <strong>Sent back {item.revisions} times.</strong>{" "}
          {canRevise
            ? "Taking it over may be quicker: you edit the document yourself and hand it back, and the agents learn from what you changed."
            : "It can't be sent back again. Take it over to finish the document yourself, or stop the feature."}
        </div>
      )}

      {item.profile && item.profile !== "feature" && item.type === "gate" && (
        <p className="small muted">
          {PROFILE_LABEL[item.profile]} workflow: {PROFILE_HELP[item.profile]}
        </p>
      )}

      {item.spec_preview && (
        <details open>
          <summary>The spec you approve with this design (express: no separate spec gate)</summary>
          <div className="evidence md">
            <Md>{item.spec_preview}</Md>
          </div>
        </details>
      )}

      {item.agent_notes && item.agent_notes.length > 0 && (
        <AgentNotes
          notes={item.agent_notes}
          onComment={item.can_decide && canRevise && item.type === "gate" ? addNote : undefined}
        />
      )}

      {item.history && item.history.length > 0 && (
        <div>
          <h3>What people asked for before</h3>
          <ol className="plain-ol small">
            {item.history.map((h, n) => (
              <li key={`${h.at}-${n}`}>
                <strong>
                  {h.decision === "revise"
                    ? "Sent back"
                    : h.decision === "retry"
                      ? "Retried"
                      : h.decision === "takeover"
                        ? "Taken over"
                        : h.decision === "handback"
                          ? "Handed back"
                          : "Resolved"}
                </strong>{" "}
                by {h.approver}
                {h.reason ? ` (${REASONS.find(([v]) => v === h.reason)?.[1].toLowerCase() ?? h.reason})` : ""}
                {h.feedback ? `: ${h.feedback}` : ""}
              </li>
            ))}
          </ol>
        </div>
      )}

      {item.gate === "g0" && item.initiative && (
        <div>
          <h3>The initiative</h3>
          <dl className="kv plain-kv">
            <dt>Goal</dt>
            <dd>
              {item.initiative.goal ||
                (item.initiative.new_goal
                  ? `New: ${item.initiative.new_goal.title} (measure: ${item.initiative.new_goal.measure})`
                  : "None")}
            </dd>
            <dt>Measure</dt>
            <dd>{item.initiative.measure || "None"}</dd>
            <dt>Horizon</dt>
            <dd>{HORIZONS[item.initiative.horizon] ?? item.initiative.horizon}</dd>
            <dt>Budget</dt>
            <dd>{money(item.initiative.budget_usd)} for all its features</dd>
            <dt>Lanes</dt>
            <dd>{item.initiative.lanes.join(", ")}</dd>
            <dt>Releases as</dt>
            <dd>{MODELS[item.initiative.release_model] ?? item.initiative.release_model}</dd>
          </dl>
          <h3>Features it would start</h3>
          <ol className="plain-ol">
            {item.initiative.candidates.map((c) => (
              <li key={c.title}>
                <strong>{c.title}</strong>
                {c.description ? `: ${c.description}` : ""}
              </li>
            ))}
          </ol>
        </div>
      )}

      {item.gate === "incident" && (
        <div>
          <dl className="kv plain-kv">
            <dt>Severity</dt>
            <dd>
              <span
                className={`chip ${item.severity === "sev1" || item.severity === "sev2" ? "stop" : "wait"}`}
              >
                {SEVERITY[item.severity ?? ""] ?? item.severity}
              </span>
            </dd>
            <dt>Still firing</dt>
            <dd>
              {item.firing ?? 0} alert{item.firing === 1 ? "" : "s"} or issue{item.firing === 1 ? "" : "s"}
            </dd>
            {(item.suspects ?? []).length > 0 && (
              <>
                <dt>Recent changes</dt>
                <dd>
                  {item.suspects!.map((s, n) => (
                    <span key={s.feature_id}>
                      {n > 0 && ", "}
                      <Link to={threadPath(s.feature_id)}>{s.feature_id}</Link> {s.title}
                    </span>
                  ))}
                </dd>
              </>
            )}
          </dl>
          <h3>Proposed actions</h3>
          {(item.actions ?? []).length === 0 ? (
            <p className="small muted">None proposed.</p>
          ) : (
            <ul className="plain-list action-list">
              {item.actions!.map((a) => (
                <li key={a.id}>
                  <label className="radio">
                    <input
                      type="checkbox"
                      disabled={!item.can_decide}
                      checked={chosen.includes(a.id)}
                      onChange={(e) =>
                        setPicked(e.target.checked ? [...chosen, a.id] : chosen.filter((x) => x !== a.id))
                      }
                    />
                    <span>
                      <strong>{ACTION_LABEL[a.type] ?? a.type}</strong>
                      {a.text ? `: ${a.text}` : ""}
                    </span>
                  </label>
                </li>
              ))}
            </ul>
          )}
          <h3>Signals</h3>
          <ul className="plain-list small">
            {(item.signals ?? []).slice(-8).map((s, n) => (
              <li key={`${s.fingerprint}-${n}`}>
                <span className={`chip ${s.status === "firing" ? "stop" : "go"}`}>{s.status}</span>{" "}
                {s.url ? (
                  <a href={s.url} target="_blank" rel="noreferrer">
                    {s.title}
                  </a>
                ) : (
                  s.title
                )}{" "}
                <span className="faint">({s.source})</span>
              </li>
            ))}
          </ul>
        </div>
      )}

      {item.gate === "release" && (
        <div>
          <dl className="kv plain-kv">
            <dt>Kind</dt>
            <dd>{MODELS[item.model ?? ""] ?? item.model}</dd>
            {item.target_date && (
              <>
                <dt>Target date</dt>
                <dd>{item.target_date}</dd>
              </>
            )}
            <dt>Features</dt>
            <dd>
              {(item.features ?? []).map((f, n) => (
                <span key={f}>
                  {n > 0 && ", "}
                  <Link to={threadPath(f)}>{f}</Link>
                </span>
              ))}
            </dd>
            {(item.dropped ?? []).length > 0 && (
              <>
                <dt>Dropped</dt>
                <dd>{item.dropped!.join(", ")} (stopped before the release)</dd>
              </>
            )}
          </dl>
          {item.evidence && (
            <>
              <h3>Evidence</h3>
              <div className="md small">
                <Md>{item.evidence}</Md>
              </div>
            </>
          )}
        </div>
      )}

      {roadmapGate && item.preview && (
        <div>
          {item.gate === "product" && item.monthly_usd && Object.keys(item.monthly_usd).length > 0 && (
            <p className="small" style={{ marginBottom: 8 }}>
              AWS resources, per month (planning figures from the platform catalog):{" "}
              {Object.entries(item.monthly_usd)
                .map(([env, usd]) => `${env} ${money(usd)}`)
                .join(", ")}
              .
            </p>
          )}
          {item.gate === "product" && item.capacity && (
            <p className="small" style={{ marginBottom: 8 }}>
              Production at target tier {item.capacity.tier}, per month: pilot{" "}
              {money(item.capacity.stages.pilot?.monthly_usd ?? 0)}, growth{" "}
              {money(item.capacity.stages.growth?.monthly_usd ?? 0)}, scale up to{" "}
              {money(item.capacity.stages.scale?.monthly_usd_max ?? 0)}. The product's own clusters add{" "}
              {money(item.capacity.fixed.monthly_usd)}
              {item.capacity.fixed.unpriced.length > 0 && (
                <>; not yet priced: {item.capacity.fixed.unpriced.join(", ")}</>
              )}
              . The Capacity section has the detail.
            </p>
          )}
          <h3 style={{ marginBottom: 8 }}>
            {item.gate === "g0"
              ? "Initiative draft"
              : item.gate === "incident"
                ? "Triage"
                : item.gate === "postmortem"
                  ? "Postmortem"
                  : item.gate === "brief"
                    ? "Product brief"
                    : item.gate === "product"
                      ? "Product architecture and roadmap"
                      : reviewGate
                        ? "The evidence"
                        : "Release notes"}
          </h3>
          <div className="evidence md">
            <Md>{item.preview}</Md>
          </div>
        </div>
      )}

      {knowing && <h3 className="decision-sec">Worth knowing</h3>}
      {item.roadmap_fit && (
        <div>
          <h3>Roadmap</h3>
          {item.roadmap_fit.unplanned ? (
            <p className="small">Unplanned work: this feature isn't part of an approved initiative.</p>
          ) : (
            <p className="small">
              Delivers{" "}
              <Link to={threadPath(item.roadmap_fit.initiative!.id)}>{item.roadmap_fit.initiative!.id}</Link>{" "}
              {item.roadmap_fit.initiative!.title} (
              {HORIZONS[item.roadmap_fit.initiative!.horizon] ?? item.roadmap_fit.initiative!.horizon}).{" "}
              Initiative budget: {money(item.roadmap_fit.spent_usd)} spent of{" "}
              {money(item.roadmap_fit.budget_usd)}
              {item.roadmap_fit.over && (
                <>
                  {" "}
                  <span className="chip stop">Over budget</span>
                </>
              )}
            </p>
          )}
        </div>
      )}

      {item.enhances?.id && (
        <p>
          The creator chose to enhance <strong>{item.enhances.id}</strong> “{item.enhances.title}”.
        </p>
      )}
      {item.related_features && item.related_features.length > 0 && (
        <div>
          <h3>Already in this product</h3>
          {item.not_duplicate_reason && item.not_duplicate_reason !== `It enhances ${item.enhances?.id}` && (
            <p className="small">The creator says it's different: {item.not_duplicate_reason}</p>
          )}
          <SimilarList items={item.related_features} />
        </div>
      )}

      {item.design_review && <DesignReviewPanel review={item.design_review} />}
      {item.gate === "g4" && item.feature_id && <ImpactPanel featureId={item.feature_id} />}
      {item.rule_proposals && (
        <RuleProposalsPanel
          key={item.interrupt_id}
          proposals={item.rule_proposals}
          answers={ruled.answers}
          left={ruled.left}
          onAnswer={ruled.answer}
        />
      )}
      {item.rules && <RulesPanel rules={item.rules} />}
      {item.knowledge && <KnowledgePanel knowledge={item.knowledge} />}

      {item.separation && <p className="small">{item.separation}</p>}
      {item.separation && item.waiver_allowed && (
        <label className="field" style={{ width: "100%" }}>
          Approve it yourself: why no one else can (at least 20 characters; recorded with the decision and
          listed for review)
          <textarea id="waiver-reason" value={waiver} onChange={(e) => setWaiver(e.target.value)} />
        </label>
      )}

      {item.aws_resources && (item.aws_resources.self_provisioned ?? []).length > 0 && (
        <div>
          <h3>Services the product provisions itself</h3>
          <SelfProvisionedList services={item.aws_resources.self_provisioned ?? []} />
        </div>
      )}

      {(item.aws_access ?? []).length > 0 && (
        <div>
          <h3>AWS permissions it needs</h3>
          <p className="small muted">
            Approving lets Valxel propose these in your cloud-access repository. Each account then waits for
            an approval in GitHub: a G4 approver for non-production, a G6 approver for production.
          </p>
          <ul aria-label="AWS permissions it needs">
            {(item.aws_access ?? []).map((a) => (
              <li key={a.service}>
                <strong>{a.service}</strong> ({a.type}): <code>{a.actions.join(", ")}</code>
                {a.careful.length > 0 && (
                  <span className="chip warn" role="note">
                    Reads data or uses keys: {a.careful.join(", ")}
                  </span>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}

      {item.aws_resources && item.aws_resources.resources.length > 0 && (
        <div>
          <h3>
            {item.gate === "g6"
              ? `Approving also creates these ${item.aws_resources.cloud_name || "AWS"} services in production`
              : `Approving also approves these ${item.aws_resources.cloud_name || "AWS"} services`}
          </h3>
          <AwsResourcesTable aws={item.aws_resources} />
        </div>
      )}

      {item.new_repos && item.new_repos.length > 0 && (
        <div>
          <h3>{item.type === "gate" ? "Approving also creates these repositories" : "New repositories"}</h3>
          <RepoPlans plans={item.new_repos} />
        </div>
      )}

      {evidence.length > 0 && (
        <details className="evidence-fold" open={evidenceOpen}>
          <summary>
            <span className="decision-sec">{evidenceOpen ? "Checks to look at" : "Checks that passed"}</span>{" "}
            <span className="small muted">{evidence.join(" · ")}</span>
          </summary>
          {item.traceability && !traceIssues(item.traceability) && (
            <p className="small">Every requirement is traced to passing tests.</p>
          )}

          {item.packages && item.packages.length > 0 && <ReleaseCandidates items={item.packages} />}

          {item.agent_evals && item.agent_evals.length > 0 && <AgentEvalsPanel rows={item.agent_evals} />}

          {item.agent_sessions && item.agent_sessions.length > 0 && (
            <details>
              <summary className="small">
                How the agents built it ({item.agent_sessions.length} sessions)
              </summary>
              <AgentSessions
                sessions={item.agent_sessions}
                caption="Coder and reviewer sessions, with their traces"
              />
            </details>
          )}

          {item.quality && item.quality.suites.length > 0 && (
            <div>
              <h3>Test and security evidence</h3>
              <QualityTable suites={item.quality.suites} waivers={item.quality.waivers} />
            </div>
          )}

          {item.performance && item.performance.length > 0 && (
            <div>
              <h3>Performance tests</h3>
              <ul className="plain-list small">
                {item.performance.map((d) => (
                  <li key={d.repo}>
                    <strong>{d.repo.split("/").pop()}</strong>{" "}
                    {d.level === "none"
                      ? "none needed"
                      : d.level === "smoke"
                        ? "smoke test on the pull request"
                        : "load test in staging"}
                    {d.reasons.length > 0 && <span className="muted">: {d.reasons.join("; ")}</span>}
                    {d.soak && <span className="muted"> (data grows: watch the nightly soak test)</span>}
                  </li>
                ))}
              </ul>
            </div>
          )}

          {item.instrumentation && item.instrumentation.events.length > 0 && (
            <div>
              <h3>Goal measurement</h3>
              {!item.instrumentation.checked ? (
                <p className="muted small">Not checked: {item.instrumentation.why}</p>
              ) : (
                <>
                  {item.instrumentation.missing.length > 0 && (
                    <p className="small">
                      Some events never fired in {item.instrumentation.environment}. The goals they feed can't
                      be measured after release until they do.
                    </p>
                  )}
                  <ul className="plain-list small">
                    {item.instrumentation.events.map((e) => {
                      const n = item.instrumentation!.fired[e.event] ?? 0;
                      return (
                        <li key={e.event}>
                          <span className={`chip ${n > 0 ? "go" : "stop"}`}>
                            {n > 0 ? `Fired ${n} time${n === 1 ? "" : "s"}` : "Never fired"}
                          </span>{" "}
                          <strong>{e.event}</strong>
                          <span className="muted">
                            {" "}
                            · feeds {e.goals.join(", ") || "no goal"}
                            {e.repo ? ` · ${e.repo.split("/").pop()}` : ""}
                          </span>
                        </li>
                      );
                    })}
                  </ul>
                </>
              )}
            </div>
          )}

          {item.pull_requests && item.pull_requests.length > 0 && (
            <div>
              <h3>Pull requests in this decision</h3>
              <ul>
                {item.pull_requests.map((p) => (
                  <li key={p}>{p}</li>
                ))}
              </ul>
            </div>
          )}

          {item.type === "gate" && item.independent_reviews && item.independent_reviews.length > 0 && (
            <IndependentReviews reviews={item.independent_reviews} />
          )}
          {item.observability_evidence && item.observability_evidence.components.length > 0 && (
            <ObservabilityEvidencePanel ev={item.observability_evidence} />
          )}
        </details>
      )}

      {item.type === "gate" && item.try_it && (
        <section className="mockups" aria-labelledby="preview-h">
          <h3 id="preview-h">Try the change</h3>
          {item.try_it.url ? (
            <p>
              <a className="btn secondary" href={item.try_it.url} target="_blank" rel="noopener noreferrer">
                Open it in {item.try_it.env}
              </a>{" "}
              <span className="small faint">
                The app as built from this change, with its backend and test data: sign in with the test
                account
                {item.try_it.expires_at
                  ? `. Removed when the change merges, or at ${item.try_it.expires_at.slice(0, 16).replace("T", " ")} UTC`
                  : ". Removed when the change merges"}
                .
              </span>
            </p>
          ) : (
            <p className="small muted">{item.try_it.gone}</p>
          )}
        </section>
      )}

      {item.type === "gate" && item.sketch && (
        <section className="mockups" aria-labelledby="sketch-h">
          <h3 id="sketch-h">A rough sketch</h3>
          <div className="mock-frame">
            <iframe
              title="Rough sketch of the main screens"
              sandbox=""
              src={`/api/features/${encodeURIComponent(featureId)}/sketch`}
            />
          </div>
          <p className="small faint">
            Grey boxes for what the brief implies, to point at while you agree the scope. It isn&apos;t the
            design: that comes at G3, as a prototype you can click through.
          </p>
        </section>
      )}

      {item.mockups && (
        <Mockups
          featureId={featureId}
          set={item.mockups}
          onComment={
            item.can_decide && canRevise
              ? (quote, text) => setComments((cs) => [...cs, { quote, text }])
              : undefined
          }
        />
      )}

      {item.screens && <ScreensBuilt featureId={featureId} s={item.screens} />}

      {item.capacity_change && item.capacity_change.length > 0 && (
        <div className="small">
          <h3>Capacity this design needs</h3>
          <p className="muted">
            Approving raises the product's approved maximums; after release, a pull request records them.
          </p>
          <ul className="plain-list">
            {item.capacity_change.map((c) => (
              <li key={c.repo}>
                {c.error ? (
                  <span className="muted">{c.error}</span>
                ) : (
                  <>
                    <strong>{c.repo}</strong>: up to {c.max_from} → <strong>{c.max_to}</strong> pods (busy
                    hour after a year {c.busy_from} → {c.busy_to} {c.unit}/s)
                  </>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}

      {item.product_cause && (
        <label className="small">
          What broke{" "}
          <select
            value={broke || item.product_cause.guess}
            onChange={(e) => setBroke(e.target.value)}
            disabled={!(item.can_decide && mode === null)}
          >
            {item.product_cause.choices.map((c) => (
              <option key={c} value={c}>
                {PRODUCT_CAUSES[c] ?? c}
                {c === item.product_cause?.guess ? " (the tool's guess)" : ""}
              </option>
            ))}
          </select>
        </label>
      )}

      {item.alert_review && (
        <AlertReviewPanel
          review={item.alert_review}
          verdicts={verdicts}
          onChange={setVerdicts}
          editable={item.can_decide && mode === null}
        />
      )}

      {item.observability && item.observability.length > 0 && (
        <ObservabilityPlan
          recs={item.observability}
          edits={obsEdits}
          editable={item.can_decide && mode === null}
          onEdit={(repo, change) =>
            setObsEdits((all) => ({ ...all, [repo]: { ...(all[repo] ?? { repo }), ...change } }))
          }
        />
      )}

      {item.evals && item.evals.length > 0 && (
        <EvalPlan
          recs={item.evals}
          edits={evalEdits}
          editable={item.can_decide && mode === null}
          onEdit={(repo, change) =>
            setEvalEdits((all) => ({ ...all, [repo]: { ...(all[repo] ?? { repo }), ...change } }))
          }
        />
      )}

      {item.eval_coverage && item.eval_coverage.length > 0 && <EvalCoverage rows={item.eval_coverage} />}

      {item.code_read && (
        <div className="small">
          <h3>The code the architect read</h3>
          {item.code_read.checked && item.code_read.repos ? (
            <ul className="plain-list">
              {Object.entries(item.code_read.repos).map(([r, v]) => (
                <li key={r}>
                  <span className={`chip ${v.sha ? "go" : "wait"}`}>{v.sha ? "Read" : "Not read"}</span> {r}
                  {v.sha ? (
                    <span className="mono faint"> @ {v.sha.slice(0, 7)}</span>
                  ) : (
                    <span className="muted"> ({v.skipped})</span>
                  )}
                </li>
              ))}
            </ul>
          ) : (
            <p className="muted">Not read: this runtime works from the architecture record, not the code.</p>
          )}
        </div>
      )}

      {kind && (
        <div>
          <div className="doc-head">
            <h3>{ARTIFACTS[kind] ?? kind}</h3>
            {item.type === "gate" && item.can_decide && canRevise && (
              <div className="segmented small" role="tablist" aria-label="How to view the document">
                <button
                  type="button"
                  role="tab"
                  aria-selected={docView === "read"}
                  className={docView === "read" ? "on" : ""}
                  onClick={() => setDocView("read")}
                >
                  Read
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={docView === "comment"}
                  className={docView === "comment" ? "on" : ""}
                  onClick={() => setDocView("comment")}
                >
                  Comment on lines
                </button>
              </div>
            )}
          </div>
          <div className="evidence">
            {docView === "comment" ? (
              <CommentableDoc
                featureId={featureId}
                kind={kind}
                comments={comments}
                onAdd={(c) => setComments([...comments, c])}
              />
            ) : (
              <ArtifactBody featureId={featureId} kind={kind} />
            )}
          </div>
        </div>
      )}

      {comments.length > 0 && (
        <div className="comments-box">
          <h3>Your comments ({comments.length})</h3>
          <ol className="plain-ol small">
            {comments.map((c, i) => (
              <li key={i}>
                {c.quote && (
                  <span className="muted">
                    On “{c.quote.slice(0, 80)}
                    {c.quote.length > 80 ? "…" : ""}”:{" "}
                  </span>
                )}
                {c.text}{" "}
                <button
                  type="button"
                  className="linkish"
                  onClick={() => setComments(comments.filter((_, j) => j !== i))}
                >
                  Remove
                </button>
              </li>
            ))}
          </ol>
          <p className="small faint">They go to the agents with “Request changes”, each quoting its line.</p>
        </div>
      )}

      <h3 className="decision-sec">What happens next</h3>
      {!item.can_decide && item.needs_passkey ? (
        <p className="note">
          You approve this through your workspace group, which needs a passkey sign-in.{" "}
          <a href={`/api/auth/login?provider=passkey&next=${encodeURIComponent(location.pathname)}`}>
            Sign in with your passkey
          </a>{" "}
          (no passkey yet? <a href="/api/auth/passkey">add one</a> first).
        </p>
      ) : !item.can_decide ? (
        <p className="note">
          Waiting on {item.approvers.join(", ") || "the listed approvers"}. You can follow along, but only
          they can decide.
        </p>
      ) : (
        <>
          {mode === "revise" || mode === "retry" || mode === "abort" ? (
            <label className="field">
              {mode === "revise"
                ? item.gate === "incident"
                  ? "What should triage look at?"
                  : comments.length
                    ? "Anything else to tell the agents? (optional: your comments go too)"
                    : "What should the agents change?"
                : mode === "retry"
                  ? "Guidance for the next attempt (optional)"
                  : item.gate === "incident"
                    ? "Why is no action needed?"
                    : item.gate === "g0"
                      ? "Why drop this initiative?"
                      : inceptionGate
                        ? "Why stop this product?"
                        : item.gate === "release"
                          ? "Why cancel this release?"
                          : "Why stop this feature?"}
              <textarea value={feedback} onChange={(e) => setFeedback(e.target.value)} autoFocus />
            </label>
          ) : null}
          {(mode === "revise" || mode === "retry" || mode === "abort") && !incidentGate && (
            <label className="field">
              Main reason
              <select id="decision-reason" value={reason} onChange={(e) => setReason(e.target.value)}>
                <option value="">Choose one (optional)</option>
                {REASONS.map(([v, l]) => (
                  <option key={v} value={v}>
                    {l}
                  </option>
                ))}
              </select>
            </label>
          )}
          {mode === "retry" && (
            <label className="field">
              New budget in dollars (optional)
              <input
                inputMode="decimal"
                value={budget}
                onChange={(e) => setBudget(e.target.value)}
                placeholder={String(item.budget_usd ?? "")}
              />
            </label>
          )}
          {mode === "accept" && (
            <>
              <label className="field">
                Why is this risk acceptable? (recorded with the release)
                <textarea value={feedback} onChange={(e) => setFeedback(e.target.value)} autoFocus />
              </label>
              <label className="field">
                Valid for how many days
                <input
                  inputMode="numeric"
                  value={days}
                  onChange={(e) => setDays(e.target.value)}
                  placeholder={String(item.max_waiver_days ?? 90)}
                />
              </label>
            </>
          )}
          {mode === "resolve" && fitCheck && (
            <label className="field">
              Why carry on with them as they are? (recorded on the feature)
              <textarea value={feedback} onChange={(e) => setFeedback(e.target.value)} autoFocus />
            </label>
          )}
          {mode === "resolve" && !fitCheck && (
            <>
              <label className="field">
                {item.content
                  ? `Finish the ${ARTIFACTS[kind ?? ""]?.toLowerCase() ?? "document"} (the agents' last draft; keep it as it is if it's fine)`
                  : `Your finished ${ARTIFACTS[kind ?? ""]?.toLowerCase() ?? "artifact"} (optional: leave empty to keep the agents' last draft)`}
                <textarea
                  id="decision-content"
                  value={content}
                  onChange={(e) => setContent(e.target.value)}
                  style={{ minHeight: 240 }}
                />
              </label>
              <label className="field">
                What was wrong with it? (optional; helps the agents learn)
                <textarea value={feedback} onChange={(e) => setFeedback(e.target.value)} />
              </label>
            </>
          )}
          {item.type === "handback" && mode === null && (
            <>
              {item.content ? (
                <label className="field">
                  {ARTIFACTS[kind ?? ""] ?? "Document"}
                  <textarea
                    id="decision-content"
                    value={content}
                    onChange={(e) => setContent(e.target.value)}
                    style={{ minHeight: 320 }}
                  />
                </label>
              ) : null}
              <label className="field">
                What did you change, and why? (optional; helps the agents learn)
                <textarea value={feedback} onChange={(e) => setFeedback(e.target.value)} />
              </label>
            </>
          )}
          {reviewGate && mode === "continue" && (
            <label className="field">
              Next review
              <input type="date" value={nextReview} onChange={(e) => setNextReview(e.target.value)} />
            </label>
          )}
          {reviewGate && (mode === "continue" || mode === "change" || mode === "stop") && (
            <label className="field">
              {mode === "change"
                ? "What should change? (it becomes the new intent's request)"
                : "Why (recorded on the initiative)"}
              <textarea
                value={feedback}
                onChange={(e) => setFeedback(e.target.value)}
                autoFocus={mode === "change"}
              />
            </label>
          )}
          {reviewGate && mode === "stop" && (item.retire_candidates ?? []).length > 0 && (
            <fieldset className="field">
              <legend>Retire these features too (each opens a retire intent)</legend>
              {item.retire_candidates!.map((r) => (
                <label key={r.feature_id} className="check">
                  <input
                    type="checkbox"
                    checked={retire.includes(r.feature_id)}
                    onChange={(e) =>
                      setRetire(
                        e.target.checked
                          ? [...retire, r.feature_id]
                          : retire.filter((x) => x !== r.feature_id),
                      )
                    }
                  />
                  <span>
                    <strong>{r.feature_id}</strong> {r.title} <span className="small muted">{r.why}</span>
                  </span>
                </label>
              ))}
            </fieldset>
          )}
          {learnable &&
            ((item.type === "handback" && mode === null) ||
              mode === "revise" ||
              mode === "retry" ||
              mode === "resolve") && (
              <RememberField on={remember} setOn={setRemember} lesson={lesson} setLesson={setLesson} />
            )}
          {err && (
            <p className="error-note" role="alert">
              {err}
            </p>
          )}
          <div className="actions">
            {reviewGate && mode === null && (
              <>
                <button className="btn go" disabled={busy} onClick={() => setMode("continue")}>
                  Continue
                </button>
                <button className="btn secondary" disabled={busy} onClick={() => setMode("change")}>
                  Change course
                </button>
                <MoreActions>
                  <button className="btn danger" disabled={busy} onClick={() => setMode("stop")}>
                    Stop the initiative
                  </button>
                </MoreActions>
              </>
            )}
            {reviewGate && mode === "continue" && (
              <button
                className="btn go"
                disabled={busy}
                onClick={() => send("continue", nextReview ? { review_by: nextReview } : {})}
              >
                Continue to {nextReview || "the next review"}
              </button>
            )}
            {reviewGate && mode === "change" && (
              <button className="btn" disabled={busy || !feedback.trim()} onClick={() => send("change")}>
                Open the change as an intent
              </button>
            )}
            {reviewGate && mode === "stop" && (
              <button className="btn danger" disabled={busy} onClick={() => send("stop", { retire })}>
                {retire.length
                  ? `Stop and retire ${retire.length} feature${retire.length === 1 ? "" : "s"}`
                  : "Stop, keep its features"}
              </button>
            )}
            {dateGate && (
              <>
                {item.allowed?.includes("ship_ready") && (
                  <button className="btn go" disabled={busy} onClick={() => send("ship_ready")}>
                    Ship what's ready
                  </button>
                )}
                <label className="field">
                  New date
                  <input
                    type="date"
                    value={newDate}
                    min={tomorrow()}
                    onChange={(e) => setNewDate(e.target.value)}
                  />
                </label>
                <button
                  className="btn secondary"
                  disabled={busy || !newDate}
                  onClick={() => send("move_date", { target_date: newDate })}
                >
                  Move the date
                </button>
                {!item.allowed?.includes("ship_ready") && (
                  <p className="small muted">
                    Shipping what's ready isn't offered:{" "}
                    {item.readiness?.ready ? "a must-have isn't ready" : "nothing is ready yet"}.
                  </p>
                )}
              </>
            )}
            {item.type === "gate" && programGate && mode === null && (
              <>
                {!!item.impact_questions?.length && (
                  <label className="field">
                    Why do these gaps not affect this removal?
                    <textarea value={feedback} onChange={(e) => setFeedback(e.target.value)} />
                  </label>
                )}
                {item.allowed?.includes("approve") && (
                  <button
                    className="btn go"
                    disabled={busy || (!!item.impact_questions?.length && !feedback.trim())}
                    onClick={() => send("approve")}
                  >
                    {item.gate === "g1p" ? "Approve at G1-P" : "Approve release"}
                  </button>
                )}
                {item.allowed?.includes("retry") && (
                  <button className="btn secondary" disabled={busy} onClick={() => send("retry")}>
                    Retry checks
                  </button>
                )}
                {item.allowed?.includes("abort") && (
                  <button className="btn danger" disabled={busy} onClick={() => setMode("abort")}>
                    Stop program
                  </button>
                )}
              </>
            )}
            {item.type === "gate" && !programGate && !reviewGate && !dateGate && mode === null && (
              <>
                {item.traceability?.blocks && (
                  <label className="field" style={{ width: "100%" }}>
                    Release anyway: why (recorded with the release; only{" "}
                    {item.traceability.override_approvers.join(", ") || "the traceability approvers"} can)
                    <textarea
                      id="override-reason"
                      value={override}
                      onChange={(e) => setOverride(e.target.value)}
                    />
                  </label>
                )}
                {mustAccept.length > 0 && (
                  <label className="field" style={{ width: "100%" }}>
                    <span>
                      <input
                        type="checkbox"
                        checked={acceptUnread}
                        onChange={(e) => setAcceptUnread(e.target.checked)}
                      />{" "}
                      I accept that the agents worked without {mustAccept.join(", ")}, which couldn&apos;t be
                      read (recorded)
                    </span>
                  </label>
                )}
                <button
                  className="btn go"
                  disabled={
                    busy ||
                    (mustAccept.length > 0 && !acceptUnread) ||
                    ruled.left.length > 0 ||
                    (item.gate === "incident" && chosen.length === 0) ||
                    (!!item.traceability?.blocks && !override.trim()) ||
                    (!!item.separation && !(item.waiver_allowed && waiver.trim().length >= 20))
                  }
                  onClick={() =>
                    send("approve", {
                      ...(mustAccept.length > 0 ? { accept_unread: true } : {}),
                      ...(item.separation && item.waiver_allowed ? { waiver_reason: waiver.trim() } : {}),
                      ...(item.gate === "incident"
                        ? { action_ids: chosen }
                        : item.traceability?.blocks
                          ? { override_reason: override.trim() }
                          : {
                              ...(item.ux_design && ux !== null && ux !== item.ux_design.runs
                                ? { ui: ux }
                                : {}),
                              ...(item.ship && ship !== null && ship !== (item.ship.current.release_id ?? "")
                                ? { ship }
                                : {}),
                              ...(item.alert_review && verdicts.length ? { alert_verdicts: verdicts } : {}),
                              ...(item.product_cause && broke ? { product_cause: broke } : {}),
                              ...(item.observability && changedChoices(item.observability, obsEdits).length
                                ? { observability: changedChoices(item.observability, obsEdits) }
                                : {}),
                              ...(item.evals && evalChoices(item.evals, evalEdits).length
                                ? { evals: evalChoices(item.evals, evalEdits) }
                                : {}),
                              ...(item.launch
                                ? {
                                    ...(launchDate ? { target_date: launchDate } : {}),
                                    ...(must ? { must } : {}),
                                  }
                                : {}),
                            }),
                    })
                  }
                >
                  {item.gate === "incident"
                    ? `Approve ${chosen.length} action${chosen.length === 1 ? "" : "s"}`
                    : (gate?.approve ?? "Approve")}
                </button>
                {item.gate !== "release" && canRevise && (
                  <button className="btn secondary" disabled={busy} onClick={() => setMode("revise")}>
                    {item.gate === "incident"
                      ? "Look again"
                      : item.gate === "postmortem"
                        ? "Rewrite"
                        : comments.length
                          ? `Request changes (${comments.length} comment${comments.length === 1 ? "" : "s"})`
                          : "Request changes"}
                  </button>
                )}
                {!roadmapGate && (
                  <button
                    className={item.stuck ? "btn" : "btn secondary"}
                    disabled={busy}
                    onClick={() => send("takeover")}
                  >
                    Take over
                  </button>
                )}
                {item.gate === "incident" && (
                  <button className="btn secondary" disabled={busy} onClick={() => setMode("abort")}>
                    No action needed
                  </button>
                )}
                {!incidentGate && (
                  <MoreActions>
                    <button className="btn danger" disabled={busy} onClick={() => setMode("abort")}>
                      {stopLabel}
                    </button>
                  </MoreActions>
                )}
              </>
            )}
            {item.type === "handback" && mode === null && (
              <>
                <button
                  className="btn go"
                  disabled={busy}
                  onClick={() => send("handback", edited ? { artifact_content: content } : {})}
                >
                  {edited ? "Hand back with my version" : "Hand back to agents"}
                </button>
                <MoreActions>
                  <button className="btn danger" disabled={busy} onClick={() => setMode("abort")}>
                    Stop feature
                  </button>
                </MoreActions>
              </>
            )}
            {item.type === "escalation" && security && mode === null && (
              <>
                <button className="btn go" disabled={busy} onClick={() => send("retry")}>
                  {fixLabel}
                </button>
                <button className="btn secondary" disabled={busy} onClick={() => setMode("accept")}>
                  Accept the risk
                </button>
                <MoreActions>
                  <button className="btn danger" disabled={busy} onClick={() => setMode("abort")}>
                    Stop feature
                  </button>
                </MoreActions>
              </>
            )}
            {mode === "accept" && (
              <button
                className="btn"
                disabled={busy || !feedback.trim()}
                onClick={() => send("accept_risk", days ? { expires_days: Number(days) } : {})}
              >
                Accept the risk
              </button>
            )}
            {item.type === "escalation" && delivery && mode === null && (
              <>
                {item.allowed?.includes("redesign") && (
                  <button
                    className={item.triage?.cause === "design" ? "btn go" : "btn secondary"}
                    disabled={busy}
                    onClick={() => send("redesign")}
                  >
                    Send back to the architecture
                  </button>
                )}
                {item.allowed?.includes("replan") && (
                  <button
                    className={item.triage?.cause === "plan" ? "btn go" : "btn secondary"}
                    disabled={busy}
                    onClick={() => send("replan")}
                  >
                    Send back to the plan
                  </button>
                )}
                {item.allowed?.includes("fix") && (
                  <button className="btn secondary" disabled={busy} onClick={() => send("fix")}>
                    Send to the coders anyway
                  </button>
                )}
                <button className="btn go" disabled={busy} onClick={() => send("resolved")}>
                  Carry on anyway
                </button>
                <button className="btn secondary" disabled={busy} onClick={() => send("retry")}>
                  {retryLabel}
                </button>
                <MoreActions>
                  <button className="btn danger" disabled={busy} onClick={() => setMode("abort")}>
                    Stop feature
                  </button>
                </MoreActions>
              </>
            )}
            {fitCheck && mode === null && (
              <>
                <button className="btn" disabled={busy} onClick={() => send("design")}>
                  Send the design back
                </button>
                <button className="btn secondary" disabled={busy} onClick={() => send("architecture")}>
                  Send the architecture back
                </button>
                <button className="btn secondary" disabled={busy} onClick={() => setMode("resolve")}>
                  Carry on anyway
                </button>
                <MoreActions>
                  <button className="btn danger" disabled={busy} onClick={() => setMode("abort")}>
                    Stop feature
                  </button>
                </MoreActions>
              </>
            )}
            {item.type === "escalation" && !delivery && !security && !fitCheck && mode === null && (
              <>
                {reopenTo.map((d) => (
                  <button key={d} className="btn go" disabled={busy} onClick={() => send(d)}>
                    Reopen the {DOC_NAME[d].toLowerCase()}
                  </button>
                ))}
                <button
                  className={`btn ${reopenTo.length ? "secondary" : "go"}`}
                  disabled={busy}
                  onClick={() => setMode("resolve")}
                >
                  {item.content ? "Finish it myself" : "Mark resolved"}
                </button>
                <button className="btn secondary" disabled={busy} onClick={() => setMode("retry")}>
                  Let agents retry
                </button>
                <MoreActions>
                  <button className="btn danger" disabled={busy} onClick={() => setMode("abort")}>
                    Stop feature
                  </button>
                </MoreActions>
              </>
            )}
            {mode === "revise" && (
              <button
                className="btn"
                disabled={busy || (!feedback.trim() && comments.length === 0)}
                onClick={() => send("revise")}
              >
                {comments.length
                  ? `Revise with ${comments.length} comment${comments.length === 1 ? "" : "s"}`
                  : "Send back with changes"}
              </button>
            )}
            {mode === "retry" && (
              <button
                className="btn"
                disabled={busy}
                onClick={() => send("retry", budget ? { budget_usd: Number(budget) } : {})}
              >
                Retry with agents
              </button>
            )}
            {mode === "resolve" && fitCheck && (
              <button className="btn go" disabled={busy || !feedback.trim()} onClick={() => send("resolved")}>
                Carry on to planning
              </button>
            )}
            {mode === "resolve" && !fitCheck && (
              <button
                className="btn go"
                disabled={busy}
                onClick={() =>
                  send(
                    "resolved",
                    (item.content ? edited : content.trim()) ? { artifact_content: content } : {},
                  )
                }
              >
                {item.content && edited ? "Resolve with my version" : "Mark resolved"}
              </button>
            )}
            {mode === "abort" &&
              (item.gate === "incident" ? (
                <button className="btn" disabled={busy} onClick={() => send("resolve")}>
                  Close without action
                </button>
              ) : (
                <button className="btn danger" disabled={busy} onClick={() => send("abort")}>
                  {stopLabel}
                </button>
              ))}
            {mode !== null && (
              <button className="btn secondary" disabled={busy} onClick={() => setMode(null)}>
                Cancel
              </button>
            )}
          </div>
        </>
      )}
    </section>
  );
}

const CAUSES: Record<Triage["cause"], string> = {
  environment: "The environment, not the change",
  plan: "The plan: a criterion nobody was asked to build",
  design: "The design: the parts don't fit together",
  code: "The feature's code",
  unknown: "Unclear: nothing the feature changed is named",
};

/** Why the tests failed, as the triage reads it, with its evidence. */
export function TriagePanel({ triage }: { triage: Triage }) {
  return (
    <section className="card triage" aria-label="Triage">
      <p>
        <strong>Likely cause:</strong> {CAUSES[triage.cause] ?? triage.cause}{" "}
        <span className="muted small">({triage.confidence} confidence)</span>
      </p>
      {triage.evidence.length > 0 && (
        <ul className="small">
          {triage.evidence.slice(0, 6).map((e) => (
            <li key={e}>{e}</li>
          ))}
        </ul>
      )}
    </section>
  );
}
