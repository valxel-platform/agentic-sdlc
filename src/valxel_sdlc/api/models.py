"""Request bodies the API accepts."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class FeatureIn(BaseModel):
    product_id: str = Field(examples=["CLN"])
    title: str = Field(min_length=3, max_length=200)
    description: str = ""
    budget_usd: float | None = Field(default=None, gt=0)
    simulate_faults: dict[str, int] = Field(default_factory=dict,
                                            description="Stub mode only: phase -> defective attempts")
    not_duplicate_reason: str = Field("", max_length=1000,
                                      description="Required when the request looks like an existing feature")
    initiative_id: str = Field("", description="The approved initiative this feature delivers; empty = unplanned")
    pilot: bool = Field(False, description="Measure it in the pilot report, with the shadow modes on")
    profile: str = Field("", pattern="^(|feature|express)$",
                         description="How much of the pipeline it goes through; empty = the product's default")


class ReadingIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: float
    start: str = Field(min_length=10, max_length=40)
    end: str = Field(min_length=10, max_length=40)
    n: int | None = Field(default=None, ge=0)
    k: int | None = Field(default=None, ge=0)


class InitiativeIn(BaseModel):
    product_id: str
    title: str = Field(min_length=3, max_length=200)
    request: str = Field(min_length=10, max_length=4000, description="The outcome wanted and what it involves")
    measure: str = Field("", max_length=500)
    horizon: str = Field("", pattern="^(|now|next|later)$")
    research: str = Field("quick", pattern="^(quick|thorough|own)$",
                          description="quick or thorough web research, or 'own': your research is in the request")


class ProgramChangeIn(BaseModel):
    domain: str = Field(pattern=r"^[a-z][a-z0-9-]{0,39}$", description="A domain map id (estate-governance/domains)")
    what: str = Field(min_length=3, max_length=500)
    needs: list[str] = Field(default_factory=list, max_length=20, description="Other domains whose change goes first")


class ProgramContractIn(BaseModel):
    contract: str = Field(min_length=2, max_length=100)
    provider: str = Field(pattern=r"^[a-z][a-z0-9-]{0,39}$")
    consumers: list[str] = Field(default_factory=list, max_length=40)
    unaffected: dict[str, str] = Field(default_factory=dict, max_length=100,
                                       description="Direct consumer domain to reason this breaking change spares it")
    breaking: bool = Field(False, description="Breaking: the provider expands, consumers migrate, then it contracts")
    what: str = Field("", max_length=500)


class ProgramPlanIn(BaseModel):
    domain: str = Field(pattern=r"^[a-z][a-z0-9-]{0,39}$")
    program: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,62}$", description="Estate Mapper's plan id for the domain")


class MappingIn(BaseModel):
    """Read a workspace's existing systems with Estate Mapper (ADR 0016): its Architecture group approves the
    repos first, then the domain map."""

    workspace: str = Field(min_length=1, max_length=100)
    repos: list[str] = Field(min_length=1, max_length=200, description="org/repo, each")
    prefix: str = Field("", max_length=40, description="Stripped from org names to get domain ids (acme-)")
    estate_org: str = Field("", max_length=100, pattern=r"^$|^[A-Za-z0-9][A-Za-z0-9-]*$",
                            description="Where the estate repo goes if Estate Mapper finds more than one domain")


class ProgramIn(BaseModel):
    """A program across a workspace's domains (ADR 0016): its architects approve it at G1-P."""

    workspace: str = Field(min_length=1, max_length=100)
    title: str = Field(min_length=3, max_length=200)
    request: str = Field(min_length=10, max_length=4000, description="The outcome wanted across domains")
    changes: list[ProgramChangeIn] = Field(default_factory=list, max_length=40)
    contracts: list[ProgramContractIn] = Field(default_factory=list, max_length=20)
    plans: list[ProgramPlanIn] = Field(default_factory=list, max_length=20, description="Estate Mapper's draft plans")


class ProblemIn(BaseModel):
    product_id: str
    title: str = Field(min_length=3, max_length=200)
    description: str = Field("", max_length=4000)
    component: str = Field("", max_length=100)
    severity: str = Field("sev3", pattern="^sev[1-4]$")


class StartCandidateIn(BaseModel):
    index: int = Field(ge=0)
    not_duplicate_reason: str = Field("", max_length=1000)


class InceptionIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    org: str = Field("", max_length=100, pattern=r"^$|^[A-Za-z0-9][A-Za-z0-9-]*$")
    vision: str = Field(min_length=20, max_length=8000, description="The idea: the problem, for whom, and what changes")
    goals: list[str] = Field(default_factory=list, description="'<outcome> (measure: <metric with a number>)'")
    users: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)
    budget_usd: float = Field(0.0, ge=0)
    product_id: str = Field("", pattern=r"^$|^[A-Z]{2,6}$", description="An existing product to describe, or a proposed id")
    workspace: str = Field("", max_length=40, description="A new product in this workspace, decided by its Product group")
    estate_org: str = Field(
        "", max_length=100, pattern=r"^$|^[A-Za-z0-9][A-Za-z0-9-]*$",
        description="The workspace's second domain: the GitHub org its estate is created in",
    )
    architects: list[str] = Field(
        default_factory=list, max_length=20,
        description="Who approves the estate's programs and domain map (default: Architecture)",
    )
    domain: str = Field("", max_length=63, pattern=r"^$|^[a-z0-9][a-z0-9-]*$",
                        description="A mapped domain raised above L0 that this inception sets up as a product")
    research: str = Field("quick", pattern="^(quick|thorough|own)$",
                          description="quick or thorough web research, or 'own': your research is in the vision")


class ReleaseIn(BaseModel):
    product_id: str
    title: str = Field(min_length=3, max_length=200)
    model: str = Field("launch", pattern="^(launch|train)$")
    features: list[str] = Field(min_length=1)
    target_date: str = Field("", max_length=20)
    initiative: str = ""


class NotifyIn(BaseModel):
    email: str | None = Field(default=None, max_length=200, pattern=r"^$|^[^@\s]+@[^@\s]+\.[^@\s]+$")
    needed: bool | None = None
    staging: bool | None = None


class WatchIn(BaseModel):
    on: bool = True


class ItemRef(BaseModel):
    feature_id: str
    interrupt_id: str


class ReadTimeIn(BaseModel):
    seconds: float = Field(gt=0, le=60, description="Seconds the decision's page was open and in view since the "
                           "last report")


class BatchIn(BaseModel):
    items: list[ItemRef] = Field(min_length=1, max_length=50)
    active_minutes: float = Field(0.0, ge=0)


class RequestIn(BaseModel):
    description: str = Field(min_length=10, max_length=8000)


class StartIn(BaseModel):
    indexes: list[int] = Field(min_length=1, max_length=50)
    order: str = Field("together", pattern="^(together|sequence)$")


class LineComment(BaseModel):
    quote: str = Field("", max_length=1000, description="The line the comment is about, as written")
    text: str = Field(min_length=1, max_length=2000)


class ShipIn(BaseModel):
    release_id: str = Field("", max_length=120, description="An open release to ship with, or \"\" for on its own")


class ObservabilityChoice(BaseModel):
    """G4: what the architect chose for one component of the proposed observability plan (ADR 0013).
    Fields left out keep the proposal's."""
    repo: str = Field(min_length=1, max_length=200)
    template: str | None = Field(default=None, max_length=60, description="One of the templates offered for it")
    availability_pct: float | None = Field(default=None, ge=90, le=99.99)
    latency_ms: int | None = Field(default=None, ge=5, le=10_000,
                                   description="The latency budget its SLO uses: a bucket boundary, "
                                               "5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000 or 10000 ms")
    smoke_url: str | None = Field(default=None, max_length=2000,
                                  description="O10: a public, read-only https GET route the production check calls "
                                              "for a low-volume component (200 or 204 on success)")
    traffic_floor: float | None = Field(default=None, gt=0, lt=1,
                                        description="O10: warn when an HTTP component's requests fall under this share "
                                                    "of the same hour a week before (0.1 is 10%)")


class EvalChoice(BaseModel):
    """G4: what people chose for one agent of the proposed eval plan (ops/evals.py, ADR 0017). Fields
    left out keep the proposal's; a list given replaces the proposal's list."""
    repo: str = Field(min_length=1, max_length=200)
    k: int | None = Field(default=None, ge=1, le=20, description="Trials per case in live runs")
    budgets: dict[str, float] | None = Field(default=None, description="steps, tokens, cost_usd, latency_ms")
    efficiency_tolerance: float | None = Field(default=None, ge=0, le=2)
    judge: dict[str, float] | None = Field(default=None, description="agreement (0.5-1) and labels_min")
    task_types: list[dict] | None = Field(default=None, max_length=100,
                                          description="id, text, threshold, tolerance, min_cases")
    rubric: list[dict] | None = Field(default=None, max_length=50, description="id, question, required")
    red_team: list[dict] | None = Field(default=None, max_length=200, description="id, category, target")


class AlertVerdict(BaseModel):
    """At an incident's postmortem: whether an SLO alert that fired was useful or noise, or that an
    alert should have caught it where none fired (ADR 0013's tuning loop)."""
    component: str = Field(min_length=1, max_length=120)
    alert: str = Field("", max_length=40, description="fast-burn, medium-burn, slow-burn or at-capacity; "
                       "empty for missed")
    verdict: str = Field(pattern="^(useful|noise|missed)$")


class RuleAnswer(BaseModel):
    """The owner's answer to one proposed rule (knowledge/proposals.py). Nothing is assumed for one left out."""
    id: str = Field(min_length=2, max_length=10, description="The proposal's id, e.g. R1")
    answer: str = Field(pattern="^(keep|change|drop|unsure)$")
    statement: str = Field("", max_length=600, description="change: the rule in the owner's words")
    who: str = Field("", max_length=200, description="unsure: who should decide it")
    checked: bool = Field(False, description="keep or change: the owner read the source and it says this")


class DecisionIn(BaseModel):
    decision: str = Field(examples=["approve", "revise", "takeover", "handback", "resolved", "retry", "abort"])
    feedback: str = ""
    active_minutes: float = Field(default=0.0, ge=0)
    budget_usd: float | None = Field(default=None, gt=0, description="Escalations only: raise the feature budget")
    artifact_content: str | None = Field(default=None, description="Escalations and hand-backs: the person's own "
                                        "version of the phase's document")
    remember: bool = Field(False, description="Learn from this correction: propose a lesson for future features")
    lesson: str | None = Field(default=None, max_length=400, description="The lesson in the person's words "
                               "(implies remember)")
    action_ids: list[str] | None = Field(default=None, description="Incidents only: which proposed actions to approve")
    reason: str | None = Field(default=None, description="Why it's sent back (revise, retry, abort): one of the "
                               "pilot's reasons, e.g. missing_requirement, wrong_approach, quality")
    ship: str | None = Field(default=None, max_length=120, description="G1 only: how the feature ships: an open "
                             "release's id to ship with it, or \"\" to ship on its own; left out, it stays as it is")
    waiver_reason: str | None = Field(default=None, max_length=1000, description="Where separation of duties "
                                      "applies and the workspace allows a waiver: why the author approves their "
                                      "own work (no one else can). Recorded and listed for review.")
    override_reason: str | None = Field(default=None, max_length=1000, description="G6 only: release although the "
                                        "traceability matrix has gaps (or tracker drift that blocks), and why. "
                                        "Only the product's traceability approvers may.")
    accept_unread: bool = Field(False, description="Approve although the rules, decisions or API contracts that bind "
                                "the work couldn't be read (the gate's knowledge.must_accept and "
                                "rules.must_accept name them). Recorded.")
    rule_answers: list[RuleAnswer] | None = Field(default=None, max_length=50, description="G1 and the brief gate: the "
                                                  "owner's answers to the proposed rules (the gate's rule_proposals)")
    retire: list[str] | None = Field(default=None, description="Initiative reviews, stop: the proposed features to "
                                     "retire (each opens a retire intent)")
    review_by: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$",
                                  description="Initiative reviews, continue: the next review date")
    target_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$",
                                    description="A release's date decision, move_date: the new date; "
                                                "the product gate: the launch date")
    must: list[str] | None = Field(default=None, max_length=100,
                                   description="The product gate: the launch's must-have features (titles)")
    ui: bool | None = Field(default=None, description="G2 only: whether UX design runs (it changes what people see)")
    observability: list[ObservabilityChoice] | None = Field(
        default=None, max_length=100,
        description="G4 only: changes to the proposed observability plan (template and targets per component)")
    evals: list[EvalChoice] | None = Field(
        default=None, max_length=50,
        description="G4 only: changes to the proposed eval plan (per agent: trials, budgets, task types, "
                    "rubric, red team)")
    alert_verdicts: list[AlertVerdict] | None = Field(
        default=None, max_length=50,
        description="An incident's postmortem only: each SLO alert judged useful or noise, and missed alerts")
    product_cause: str | None = Field(
        default=None, pattern="^(deploy|feature_flag|dependency|capacity|config|data|cost|unknown)$",
        description="An incident's postmortem only: what broke (ops/incident.PRODUCT_CAUSES); "
                    "without it, the tool's guess stands")
    estate_org: str | None = Field(default=None, max_length=39, pattern=r"^[A-Za-z0-9][A-Za-z0-9-]*$",
                                   description="A mapping's domain map: the GitHub org to create the estate in")
    comments: list[LineComment] | None = Field(default=None, max_length=50,
                                               description="Revise: comments on specific lines of the document")


class SubmitIn(BaseModel):
    pilot: bool = Field(False, description="Measure it in the pilot report, with the shadow modes on")
    profile: str = Field("", pattern="^(|feature|express)$",
                         description="How much of the pipeline it goes through; empty = the product's default")


class AssistantIn(BaseModel):
    """An assistant (MCP or A2A client) by the client ID its tokens were issued to (fix 5)."""
    client: str = Field(min_length=1, max_length=300)
    reason: str = Field(default="", max_length=300)


class DevLoginIn(BaseModel):
    login: str = Field(min_length=1, max_length=39)
    teams: list[str] = Field(default_factory=list)
    orgs: list[str] = Field(default_factory=list)
    email: str = Field(default="", max_length=254)


class WorkspaceIn(BaseModel):
    id: str = Field(min_length=3, max_length=40, pattern=r"^[a-z0-9][a-z0-9-]+$")
    name: str = Field(min_length=1, max_length=80)
    plan: str = Field(default="self-hosted", pattern=r"^(self-hosted|lite|full)$")


class CloudAccountsIn(BaseModel):
    accounts: str = Field(default="", max_length=300, description="'non-production: <id>, production: <id>, "
                          "region: <region>', or empty to clear")


class PauseIn(BaseModel):
    """Why a workspace is paused or resumed (fix 8): its people see it, and the audit trail keeps it."""
    reason: str = Field(min_length=3, max_length=300)


class PlanIn(BaseModel):
    plan: str = Field(pattern=r"^(lite|full)$")


class IntakeStartIn(BaseModel):
    workspace: str = Field("", max_length=40, description="Start a new product in this workspace (its admins only)")


class MemberIn(BaseModel):
    name: str = Field(default="", max_length=80)
    email: str = Field(default="", max_length=254)
    github_login: str = Field(default="", max_length=39)
    role: str = "member"
    products: list[str] = Field(default_factory=list)


class MemberUpdate(BaseModel):
    role: str | None = None
    products: list[str] | None = None
    status: str | None = None


class GroupIn(BaseModel):
    name: str = Field(min_length=1, max_length=40)


class GroupMembers(BaseModel):
    members: list[str]


class AwsCheckIn(BaseModel):
    account: str = Field(min_length=12, max_length=14)
    mode: str = Field(default="", pattern=r"^(|lite|full)$")


class GcpCheckIn(BaseModel):
    project: str = Field(min_length=6, max_length=30)
    mode: str = Field(default="", pattern=r"^(|lite|full)$")


class AzureCheckIn(BaseModel):
    subscription: str = Field(pattern=r"^[0-9a-fA-F-]{36}$")
    deploy_client_id: str = Field(default="", pattern=r"^(|[0-9a-fA-F-]{36})$")
    agents_client_id: str = Field(default="", pattern=r"^(|[0-9a-fA-F-]{36})$")
    grafana_client_id: str = Field(default="", pattern=r"^(|[0-9a-fA-F-]{36})$")
    tenant: str = Field(default="", pattern=r"^(|[0-9a-fA-F-]{36})$")
    mode: str = Field(default="", pattern=r"^(|lite|full)$")


class GatesIn(BaseModel):
    gates: dict[str, list[str]]


class MessageIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class DraftIn(BaseModel):
    product_id: str | None = None
    title: str | None = Field(default=None, max_length=200)
    problem: str | None = None
    users: str | None = None
    success_metric: str | None = None
    ui: bool | None = Field(default=None, description="Whether the intent changes what people see")
    experience: dict[str, str] | None = Field(default=None, description="The experience brief: where, main_task, "
                                              "context, look")
    size: str | None = Field(default=None, pattern="^(feature|initiative|product)$")
    horizon: str | None = None
    research: str | None = None
    name: str | None = Field(default=None, max_length=120)
    org: str | None = Field(default=None, max_length=100)
    budget_usd: float | None = Field(default=None, ge=0)
    cloud: str | None = Field(default=None, max_length=300, description="A new product's cloud accounts: 'later', or "
                              "'non-production: <id>, production: <id>, region: <region>'")


class SafeModeIn(BaseModel):
    note: str = Field("", max_length=2000, description="Why (entering by hand), or what was changed (a fix)")
    phases: list[str] = Field(default_factory=list, description="Phases to replay (default: the ones that tripped)")


