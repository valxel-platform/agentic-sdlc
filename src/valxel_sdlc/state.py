"""Graph state for a feature thread and for a single phase subgraph.

Parent state holds IDs, versions and pointers; artifact bodies live in the ArtifactStore.
Every key that more than one node can write in the same step has a reducer, because
Design and Architecture (and their gates G3 and G4) run in parallel.
"""

from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict


def merge_dict(left: dict | None, right: dict | None) -> dict:
    return {**(left or {}), **(right or {})}


def last(_left: Any, right: Any) -> Any:
    return right


def add_usage(left: dict | None, right: dict | None) -> dict:
    left, right = left or {}, right or {}
    return {
        "tokens": left.get("tokens", 0) + right.get("tokens", 0),
        "cost_usd": round(left.get("cost_usd", 0.0) + right.get("cost_usd", 0.0), 6),
    }


PHASES = ("discovery", "spec", "design", "architecture", "plan", "build", "release", "operate")
GATES = ("g1", "g2", "g3", "g4", "g5", "g6")


class ArtifactRef(TypedDict):
    id: str
    kind: str
    phase: str
    uri: str
    version: int
    parents: list[str]
    constitution_version: str


class GateDecision(TypedDict, total=False):
    gate: str
    phase: str
    lane: str
    decision: str  # approve | revise | takeover | resolved | retry | abort
    approver: str
    feedback: str
    active_minutes: float
    at: str
    reason: str  # why it was sent back (pilot.REVISE_REASONS), for revise, retry and abort
    waited_minutes: float  # how long the question waited for this decision
    shadow_auto: dict  # pilot: whether the trial rule would have approved it without a person
    changed: bool  # an escalation resolved with the person's own version of the document
    via: str  # how the person decided when not in the web app: mcp (their assistant, api/mcp.py)
    viewed_s: float  # how long the approver had the decision open and in view, as the web app reported
    batch: bool  # approved with other low-risk decisions at once
    separation: str  # "checked": the rule applied and the decider passed it; "waived": the author approved
    accepted_unread: list[str]  # approved although these binding sources couldn't be read (ADR 0019)
    rule_answers: dict  # what the owner said about each proposed rule (knowledge/proposals.py)
    waiver_reason: str  # with "waived": why no one else could approve it
    rewritten_by: str  # a second approval: whose rewritten document it approved


class FeatureState(TypedDict, total=False):
    # Identity (set once at intake)
    feature_id: str
    product_id: str
    title: str
    description: str
    created_by: str  # GitHub login of the intent creator
    data_class: str
    governance: dict  # commit pins of the platform and product governance repos, set at intake
    constitution_version: str
    simulate_faults: dict[str, int]  # stub mode: phase -> number of defective attempts
    # An eval install only (eval_install.py): start at this phase from a case's saved documents
    # {"phase", "artifacts": {kind: {"phase", "content"}}, "gates": [...]} (ADR 0018).
    eval_seed: dict
    related_features: list[dict]  # similar features and capabilities found when it was created
    enhances: dict  # the existing feature or capability the creator chose to enhance: id, kind, product_id, title
    not_duplicate_reason: str  # why the creator says it isn't a duplicate, when it looked like one
    initiative_id: str  # the approved initiative this feature delivers ('' = unplanned work)
    track: str  # standard | hotfix (an incident's fix: starts at planning, on-call approves G5 and G6)
    profile: str  # feature | express: which phases and gates the work goes through (valxel_sdlc.profiles)
    # How it ships (G1, changeable until G6): {"release_id", "why"} with a release, or {"own": True, "why"}.
    ship: Annotated[dict, last]
    profile_note: str  # why the profile differs from the one asked for (safe mode turns express into feature)
    # The hotfix track: an incident's {incident_id, repo, change, severity, approved_by}, or a security fix
    # the upkeep policy started {source: finding, findings, repo, change, severity, outcome, hold, release_by}
    hotfix: dict
    pilot: bool  # measured in the pilot report, with the shadow modes on
    attachments: list  # files attached at intake (valxel_sdlc.attachments), under the feature's artifacts
    config_variant: str  # "canary": the feature's agents run with the candidate config (services.default_canary)
    governance_variant: str  # "canary": the feature pinned its product's canary_ref (ADR 0018)

    # Written by single nodes or by parallel branches through reducers
    token_budget_usd: Annotated[float, last]  # an escalation can raise it
    budget_base_usd: Annotated[float, last]  # the budget it started with: phase shares are of this (budgets.py)
    status: Annotated[str, last]  # running | done | aborted
    risk_tier: Annotated[str, last]  # low | high | regulated
    tasks: Annotated[list[dict], last]
    cases: Annotated[list[dict], last]  # the plan's test cases (agents/parse.py parse_cases)
    release: Annotated[dict, last]
    change_set: Annotated[dict, last]
    lanes_touched: Annotated[list[str], last]  # dependency lanes whose repos the HLD changes
    design: Annotated[dict, last]  # the design review G4 approved: decisions, supersessions, contract changes
    # The spec's business rules and terms as approved, and what they were judged against (knowledge/rules.py).
    rules: Annotated[dict, last]
    undo: Annotated[dict, last]  # from the approved HLD: depends_on, flag_off, rollback (ops/undo.py)
    flag: Annotated[str, last]  # the feature's flag key, created when G4 approves ('' = no flag service)
    ci_retries: Annotated[int, last]  # automatic build retries after red CI, since CI was last green
    ci_failures: Annotated[list, last]  # each red CI's failures since CI was last green (valxel_sdlc.loops)
    fix_retries: Annotated[int, last]  # agents' fixes for failures after merge, before production (since staging last passed)
    fix_branch: Annotated[str, last]  # the branch the current fix goes on ('' before merge)
    performance: Annotated[dict, last]  # repo -> the performance test it needs (valxel_sdlc.performance)
    instrumentation_check: Annotated[dict, last]  # the feature's product events counted in staging (outcomes)
    datasets_check: Annotated[dict, last]  # each data contract's events reconciled in staging (reconcile.py)
    rerun_repos: Annotated[list[str], last]  # repos whose CI failed: the build retry redoes only their tasks

    artifacts: Annotated[dict[str, ArtifactRef], merge_dict]  # kind -> latest ref
    # task id -> its latest agent session: id, role, model, runtime, when, how full, its handoff
    # (valxel_sdlc.sessions); the next attempt resumes it or starts from the handoff.
    sessions: Annotated[dict[str, dict], merge_dict]
    diaries: Annotated[dict[str, list[dict]], merge_dict]  # phase -> the agents' notes for the gate (valxel_sdlc.diary)
    trace_links: Annotated[list[list[str]], operator.add]  # [parent_id, child_id]
    # phase -> {"runs": the runs whose work stands, "unread": sources they worked without}; {} with the
    # selector off. The gate asks for acceptance from this, never from the selection log (ADR 0019).
    knowledge_read: Annotated[dict[str, dict], merge_dict]
    phase_status: Annotated[dict[str, str], merge_dict]  # passed | escalated | resolved
    scores: Annotated[dict[str, float], merge_dict]
    findings: Annotated[dict[str, list[str]], merge_dict]
    loop_count: Annotated[dict[str, int], merge_dict]
    feedback: Annotated[dict[str, str], merge_dict]  # phase -> latest human feedback
    rule_answers: Annotated[dict, merge_dict]  # the owner's answers to proposed rules (knowledge/proposals.py)
    escalations: Annotated[dict[str, dict], merge_dict]
    approvals: Annotated[dict[str, bool], merge_dict]
    # Whether the feature changes what people see: when it doesn't, UX design and G3 are skipped.
    # Decided at creation (the intake's judgement), and G2's approver can change it.
    ui: Annotated[bool, last]
    reopened: Annotated[list[str], last]  # approved documents build sent back, in order (graph/gates.reopen)
    ui_why: Annotated[str, last]
    # Today's screens in staging, from the product's scan, for the prototype (valxel_sdlc.current_screens).
    today_screens: Annotated[dict, last]
    mockups: Annotated[dict, last]
    sketch: Annotated[dict, last]  # G1's rough sketch beside the brief (valxel_sdlc.sketch)  # the UX spec's screens drawn for G3 (valxel_sdlc.mockups)
    code_read: Annotated[dict, last]  # the repos the architect read, at which commit (valxel_sdlc.workspace)
    fit: Annotated[dict, last]  # whether the approved design and architecture fit together (valxel_sdlc.fit)
    capacity_change: Annotated[list, last]  # the approved maximums G4's design raises (valxel_sdlc.capacity.change)
    observability_plan: Annotated[dict, last]  # each component's targets and template, approved at G4 (ADR 0013)
    observability_pr: Annotated[str, last]  # the pull request that records it in the governance repo
    eval_plan: Annotated[dict, last]  # each agent's eval plan, approved at G4 (ops/evals.py, ADR 0017)
    eval_pr: Annotated[str, last]  # the pull request that records it in the governance repo
    observability_dashboard_pr: Annotated[str, last]  # the one that puts its dashboard in the product's Grafana
    pull_requests: Annotated[dict[str, dict], merge_dict]
    # Each planned test case's test on its task's branch: {case id: {req, task, file, test, found}}.
    case_evidence: Annotated[dict[str, dict], merge_dict]
    traceability: Annotated[dict, last]  # the matrix G6 approved (traceability.snapshot), with any override
    gate_decisions: Annotated[list[GateDecision], operator.add]
    new_repos: Annotated[list[dict], last]  # repos created for this feature, with what was applied
    deployments: Annotated[dict[str, dict], merge_dict]  # component -> {"env", "release", "repo", ...}
    resources: Annotated[list[dict], last]  # AWS resources G4 approved, as OpenChoreo Resources (VX-19)
    template_requests: Annotated[list[dict], last]  # G4: patterns this design repeats often enough to template
    cloud_access: Annotated[dict, last]  # the design's AWS actions, granted per account (cloud_access_flow)
    cost_plan: Annotated[dict, last]  # what G4 approved it to cost: AWS per environment (valxel_sdlc.ops.cost)
    rollout: Annotated[dict, last]  # store apps' staged rollout: {"step", "at", "attempt", "history"}
    delivery: Annotated[dict[str, dict], merge_dict]  # wait (ci, build, dev, ...) -> latest result
    quality: Annotated[dict[str, dict], merge_dict]  # stage (pr, build, dev, ...) -> suites evaluated
    waivers: Annotated[list[dict], operator.add]  # accepted security findings, each with an expiry
    triage: Annotated[list[dict], operator.add]  # each pre-production failure's likely cause (ops/test_triage.py)
    diagrams: Annotated[list[dict], operator.add]  # published architecture diagrams, one per HLD version
    events: Annotated[list[dict], operator.add]
    tokens_used: Annotated[int, operator.add]
    cost_usd: Annotated[float, operator.add]


class PhaseState(TypedDict, total=False):
    """Private state of one phase subgraph: produce -> evaluate -> loop or finish."""

    phase: str
    ctx: dict  # read-only snapshot of the feature the phase needs
    attempt: int
    max_loops: int
    threshold: float
    budget_remaining_usd: float
    draft: dict  # {"kind", "content", "extra"}
    score: float
    findings: list[str]
    status: str  # passed | retry | escalated
    reason: str
    usage: Annotated[dict, add_usage]
    task_results: Annotated[dict[str, dict], merge_dict]
    reviews: Annotated[dict[str, dict], merge_dict]
    finding_history: list[list[str]]  # each try's findings, oldest first (valxel_sdlc.loops)
    stall: dict  # set when the loop stopped for making no progress (valxel_sdlc.loops)
    design_issues: list[dict]  # build: what the coder or reviewer said is wrong with the approved design
    critic: dict  # the last critic verdict: checklist items, and the 0-1 score with what it would have decided
