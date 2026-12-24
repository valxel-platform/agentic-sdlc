"""Service container wired into graph nodes: gateway, ledger, runtimes, stores, integrations."""

from __future__ import annotations

import os
from dataclasses import dataclass

from .artifacts import ArtifactStore
from .config import Settings, load_settings
from .gateway import InMemoryLedger, ModelGateway, StubProvider
from .governance import GovernanceLoader, GovernanceSnapshot, GovernanceSource, build_source
from .gateway.ledger import Ledger
from .integrations import (
    CapabilityCatalog,
    GitHub,
    OpenChoreo,
    PackageRegistry,
    StubGitHub,
    StubOpenChoreo,
    StubPackageRegistry,
    default_catalog,
)
from .integrations.diagrams import DiagramPublisher, DrawioPublisher, LucidPublisher, StubLucidPublisher
from .integrations.mcp_client import ClientCredentials, McpHttp
from .integrations.worktracking import JiraTracker, OpenProjectTracker, StubTracker, WorkTracker
from .runtime import AgentRuntime, ClaudeCodeRuntime, CodexRuntime, GatewayRuntime


@dataclass
class AgentStack:
    """A config's agents: its settings, gateway (tagging each call with its config version), runtimes
    and the roles it can run. The canary is a second stack that a share of new features uses."""

    settings: Settings
    gateway: ModelGateway
    runtimes: dict
    available_roles: frozenset
    percent: int = 0
    data_classes: tuple = ("general",)
    config_dir: str = ""


@dataclass
class Services:
    settings: Settings
    ledger: Ledger
    gateway: ModelGateway
    artifacts: ArtifactStore
    github: GitHub
    openchoreo: OpenChoreo
    catalog: CapabilityCatalog
    runtimes: dict[str, AgentRuntime]
    governance: GovernanceLoader
    packages: PackageRegistry
    diagrams: dict[str, DiagramPublisher]  # provider -> publisher
    trackers: dict[str, WorkTracker]  # provider -> tracker
    quality: object = None  # valxel_sdlc.quality.Quality, set by build_services
    provisioner: object = None  # valxel_sdlc.provisioning.RepoProvisioner, set by build_services
    knowledge: object = None  # valxel_sdlc.knowledge.Knowledge, set by build_services
    features: object = None  # product_id -> feature summaries, set by the engine
    initiatives: object = None  # product_id -> initiatives the engine is running, set by the engine
    feature_titles: object = None  # feature ids -> titles, set by the engine
    release_waits: object = None  # resolves release waits (feature trains, release readiness), set by the engine
    program_ask: object = None  # a program asks a domain for its share: a child initiative (roadmap.programs)
    program_roll_back: object = None  # turns off a program wave's flags in every domain, set by the engine
    estate_mapper: object = None  # reads existing code (integrations/estate_mapper.py); None: not set up
    release_for: object = None  # feature_id -> the release it belongs to, set by the engine
    roadmap_fit: object = None  # feature state -> its initiative and budget, set by the engine
    flags: object = None  # valxel_sdlc.integrations.flags.FlagService
    signals: object = None  # valxel_sdlc.ops.signals.SignalStore
    incident_signals: object = None  # incident id -> its signals, set by the engine
    suspects: object = None  # (product, repo) -> released features that changed it, set by the engine
    built_by: object = None  # (product, image) -> the features whose releases put it there, set by the engine
    feature_state: object = None  # feature id -> its state, set by the engine
    flag_of: object = None  # feature id -> its flag key, set by the engine
    start_hotfix: object = None  # starts an expedited fix feature, set by the engine
    start_intent_change: object = None  # starts a feature or initiative from an incident, set by the engine
    close_incident: object = None  # set by the engine
    incidents: object = None  # product_id -> recent incidents, set by the engine
    costs: object = None  # valxel_sdlc.ops.cost.CostSource: what released features really cost
    cost_reviews: object = None  # valxel_sdlc.ops.cost reviews store
    cost_ledger: object = None  # valxel_sdlc.finops.ledger.CostLedger
    alarms: object = None  # valxel_sdlc.ops.alarms board: every CloudWatch alarm's current state
    pager: object = None  # valxel_sdlc.ops.paging.Pager: pages on-call when an incident opens
    changes: object = None  # valxel_sdlc.ops.changes.ChangeLog: every production change, hash-chained
    audit: object = None  # valxel_sdlc.audit_events.Auditor: the tool's own audit trail, to the audit sink
    inventory_snapshots: object = None  # valxel_sdlc.ops.inventory snapshots: counts per day, for the trend
    aws_tags: object = None  # valxel_sdlc.ops.inventory.AwsTags, when VALXEL_AWS_INVENTORY_ROLE is set
    agents: object = None  # valxel_sdlc.integrations.openchoreo_agents: OpenChoreo's SRE and FinOps agents
    change_receipts: object = None  # valxel_sdlc.ops.servicenow receipts store: ServiceNow numbers per change
    effort: object = None  # valxel_sdlc.pilot.EffortStore: people's effort the pilot report counts
    knowledge_selections: object = None  # valxel_sdlc.knowledge.selector.SelectionStore: the ids each agent was shown
    knowledge_links: object = None  # valxel_sdlc.knowledge.links.RecordLinks: what depends on what
    gate_outcomes: object = None  # valxel_sdlc.confidence.OutcomeStore: each gate's first decision, for confidence
    lessons: object = None  # valxel_sdlc.lessons store: people's corrections, and the lessons proposed from them
    remediation_record: object = None  # (product, window_days) -> the tool's own fixes' track record, set by the engine
    feature_info: object = None  # feature id -> {risk_tier, components}, set by the engine
    cohort_logs: object = None  # valxel_sdlc.ops.cohorts log source: users with a flag on against off
    readings: object = None  # valxel_sdlc.outcomes.store: goal metric readings, taken and typed in
    metric_sources: object = None  # provider -> valxel_sdlc.outcomes.sources.MetricSource

    available_roles: frozenset = frozenset()  # roles whose provider is configured, set by build_services
    telemetry: object = None  # valxel_sdlc.telemetry.Telemetry: each agent session as a span, set by build_services
    attachments: object = None  # valxel_sdlc.attachments.AttachmentStore: files attached at intake
    pr_reader: object = None  # eval runs: GitHub, read-only, to re-read a reviewed PR (evals.services_for)
    evals: object = None  # valxel_sdlc.evals store: eval cases from finished document phases, labelled at the gates
    canary: object = None  # AgentStack: a candidate config a share of new features runs with (VALXEL_CANARY_*)
    # valxel_sdlc.workspaces.Workspaces: members, roles, approver groups and gate mappings (in memory
    # until the API wires Postgres)
    workspaces: object = None
    connections: object = None  # valxel_sdlc.connections: each workspace's tools
    db_pool: object = None  # the tool's Postgres pool, where it has one (the API and the worker)

    def _stack(self, variant: str = ""):
        return self.canary if variant == "canary" and self.canary is not None else self

    def settings_for(self, variant: str = "") -> Settings:
        """The config a feature's agents run with: the canary's for a canary feature."""
        return self._stack(variant).settings

    def canary_variant(self, feature_id: str, data_class: str, track: str = "standard") -> str:
        """"canary" for the share of new features the candidate config runs; "" for the rest."""
        import hashlib

        c = self.canary
        if c is None or not c.percent or track == "hotfix" or data_class not in c.data_classes:
            return ""
        return "canary" if int(hashlib.sha1(feature_id.encode(), usedforsecurity=False).hexdigest(), 16) % 100 < c.percent else ""

    def governance_variant(self, feature_id: str, product_id: str, track: str = "standard") -> str:
        """"canary" for the share of a product's new features that pin its canary_ref (a merged governance
        change, before everyone moves to it; ADR 0018); "" for the rest and for hotfixes."""
        import hashlib

        g = self.settings.entry(product_id).governance
        if not g.canary_ref or not g.canary_percent or track == "hotfix":
            return ""
        h = int(hashlib.sha256(f"governance:{feature_id}".encode()).hexdigest(), 16)
        return "canary" if h % 100 < g.canary_percent else ""

    def runtime_for(self, role: str, variant: str = "") -> AgentRuntime:
        stack = self._stack(variant)
        kind = stack.settings.role(role).runtime
        runtime = stack.runtimes.get(kind) or stack.runtimes["generic"]
        if self.telemetry is not None and self.telemetry.enabled:
            from .telemetry import TracedRuntime

            runtime = TracedRuntime(runtime, self.telemetry)
        from .metrics import MeteredRuntime
        from .pause import PausableRuntime

        # Each session counted, by role and how it ended; none for a paused workspace (fix 8).
        return PausableRuntime(MeteredRuntime(runtime), getattr(self.workspaces, "paused", None))

    def roles_for(self, role: str, data_class: str, variant: str = "") -> list[str]:
        """The role, then its fallbacks for when its provider is unavailable."""
        from .models import chain

        stack = self._stack(variant)
        return chain(stack.settings, set(stack.available_roles or stack.settings.roles), role, data_class)

    def second_opinion(self, role: str, data_class: str, reviewed_by: str | None = None):
        """Another model to review the same work, if the role has one that can run here."""
        from .models import second_opinion

        return second_opinion(self.settings, set(self.available_roles or self.settings.roles), role, data_class,
                              reviewed_by)

    def snapshot(self, product_id: str, pins: dict | None = None) -> GovernanceSnapshot:
        """The product's governance, read from its own org. Pass the feature's pins inside a
        feature thread; omit them to resolve the current commit (intake and admin views)."""
        snap = self.governance.snapshot(product_id, pins)
        if self.workspaces is None:
            return snap
        # The approver groups an admin mapped to its gates: the version the feature pinned, or the latest.
        return self.workspaces.merge(snap, (pins or {}).get("groups"))

    def feature_snapshot(self, state: dict) -> GovernanceSnapshot:
        """The feature's pinned governance, plus repos provisioned for it. Until the governance PR
        that registers them merges, the feature carries them itself, as repos of its own product."""
        from dataclasses import replace

        from .config import RepoSpec

        snap = self.snapshot(state["product_id"], state.get("governance"))
        known = {r.name for r in snap.product.repos}
        extra = tuple(RepoSpec(name=r["repo"], role=r["role"]) for r in state.get("new_repos") or []
                      if r.get("status") == "provisioned" and r["repo"] not in known)
        if not extra:
            return snap
        return replace(snap, product=replace(snap.product, repos=snap.product.repos + extra))


def check_skills(base: str | None = None) -> None:
    """Live agents work from the plugins' skills; a missing one would reach them as a placeholder.
    Refuse to start instead, naming what is missing."""
    import os

    from .agents.context import missing_skills
    from .agents.roles import used_skills

    base = base if base is not None else os.environ.get("VALXEL_SKILLS_DIR")
    if not base:
        raise RuntimeError("Live mode needs VALXEL_SKILLS_DIR: the folder of installed plugins (the image sets it)")
    missing = missing_skills(used_skills(), base)
    if missing:
        raise RuntimeError(f"Skills missing from {base}: {', '.join(missing)}")


def use_own_plugins(settings: Settings) -> None:
    """A config other than the one in use (an eval run's, the canary's) gets the plugins it pins:
    the image's when the pins agree, otherwise a copy at its commit (valxel_sdlc.plugins)."""
    if settings.mode != "live" or settings.plugins is None:
        return
    from .plugins import skills_dir_for

    settings.skills_dir = skills_dir_for(settings)


def agent_stack(settings: Settings, ledger: Ledger):
    """The gateway, runtimes and runnable roles for one config."""
    from .models import available_roles

    available = available_roles(settings)
    providers: dict = {"stub": StubProvider()}
    if settings.mode == "live":
        from .gateway import AnthropicProvider, OpenAICompatibleProvider

        if any(settings.role(r).provider == "anthropic" for r in available):
            providers["anthropic"] = AnthropicProvider()
        from .gateway_sessions import configured as routed

        for name, pc in settings.providers.items():  # through the LLM gateway, only what it can carry
            if pc.configured() and not routed():
                providers[name] = OpenAICompatibleProvider(name, pc.url(), pc.api_key())
    gateway = ModelGateway(settings, ledger, providers)
    generic = GatewayRuntime(gateway)
    runtimes: dict[str, AgentRuntime] = {"generic": generic}
    if settings.mode == "live":
        check_skills(settings.skills_dir or None)
        from .context import fit_problems

        if problems := fit_problems(settings, available):
            raise RuntimeError("Context caps don't fit: " + "; ".join(problems))
        runtimes["claude_code"] = ClaudeCodeRuntime(gateway)
        runtimes["codex"] = CodexRuntime(gateway)
    else:
        runtimes["claude_code"] = GatewayRuntime(
            gateway, name="claude_code", capabilities=frozenset({"text", "native_plugins", "subagents"})
        )
        runtimes["codex"] = GatewayRuntime(gateway, name="codex", capabilities=frozenset({"text", "code_execution"}))
    return gateway, runtimes, available


def default_canary(settings: Settings, ledger: Ledger, env=None):
    """A second config a share of new features runs with: VALXEL_CANARY_CONFIG_DIR (a config
    directory like config/), VALXEL_CANARY_PERCENT (1-50) and VALXEL_CANARY_DATA_CLASSES (general by
    default). Its roles must cover every role the config in use has."""
    import os

    env = env if env is not None else os.environ
    path, percent = env.get("VALXEL_CANARY_CONFIG_DIR", ""), int(env.get("VALXEL_CANARY_PERCENT", "0") or 0)
    if not path or percent <= 0:
        return None
    if percent > 50:
        raise ValueError("VALXEL_CANARY_PERCENT is at most 50: a canary is the smaller share")
    canary = load_settings(mode=settings.mode, database_url="", config_dir=path, artifact_dir=settings.artifact_dir,
                           governance_source=settings.governance_source, governance_root=settings.governance_root)
    missing = sorted(set(settings.roles) - set(canary.roles))
    if missing:
        raise ValueError(f"The canary config at {path} lacks roles {', '.join(missing)}")
    use_own_plugins(canary)
    gateway, runtimes, available = agent_stack(canary, ledger)
    classes = tuple(c for c in env.get("VALXEL_CANARY_DATA_CLASSES", "general").split(",") if c)
    return AgentStack(settings=canary, gateway=gateway, runtimes=runtimes, available_roles=frozenset(available),
                      percent=percent, data_classes=classes, config_dir=str(path))


def _artifact_store(settings):
    """The artifact store, with threads' files kept per workspace (valxel_sdlc.tenancy: files)."""
    from .tenancy import use_registry

    use_registry(settings.registry)
    return ArtifactStore(settings.artifact_dir)


def build_services(
    settings: Settings | None = None,
    *,
    ledger: Ledger | None = None,
    github: GitHub | None = None,
    openchoreo: OpenChoreo | None = None,
    catalog: CapabilityCatalog | None = None,
    governance_source: GovernanceSource | None = None,
    packages: PackageRegistry | None = None,
    diagrams: dict[str, DiagramPublisher] | None = None,
    trackers: dict[str, WorkTracker] | None = None,
) -> Services:
    settings = settings or load_settings()
    ledger = ledger or InMemoryLedger()
    gateway, runtimes, available = agent_stack(settings, ledger)
    if github is None or openchoreo is None:
        live_github, live_oc = default_delivery(settings)
        github, openchoreo = github or live_github, openchoreo or live_oc
    svc = Services(
        settings=settings,
        ledger=ledger,
        gateway=gateway,
        artifacts=_artifact_store(settings),
        github=github,
        openchoreo=openchoreo,
        catalog=catalog or default_catalog(),
        runtimes=runtimes,
        governance=GovernanceLoader(settings, governance_source or build_source(settings)),
        packages=packages or default_packages(github),
        diagrams=diagrams if diagrams is not None else default_diagrams(settings, github),
        trackers=trackers if trackers is not None else default_trackers(settings),
    )
    svc.quality = default_quality(svc)
    from .workspaces import InMemoryWorkspaceStore, Workspaces

    svc.workspaces = Workspaces(InMemoryWorkspaceStore(), settings.registry)
    svc.knowledge = default_knowledge(svc)
    svc.flags = default_flags(settings, svc)
    svc.provisioner = default_provisioner(settings, github, openchoreo)
    from .provision_queue import QueuedProvisioner, split

    if split():  # repos are created by `valxel provisioner`, with its own GitHub App (security S4)
        svc.provisioner = QueuedProvisioner(svc)
    # Lite mode (valxel_sdlc.lite): live lite products deploy through their VM runtime, everything
    # else through OpenChoreo. On for instances that make lite products, or when asked.
    import os as _os

    from .environments import default_mode

    if _os.environ.get("VALXEL_DELIVERY", "").lower() == "local" and local_runtime() != "openchoreo":
        from .lite.local import LocalRouter

        svc.openchoreo = LocalRouter(openchoreo, svc, tokens=local_tokens(settings),
                                     host=_os.environ.get("VALXEL_LOCAL_DOCKER", ""))
        if getattr(svc.provisioner, "openchoreo", None) is openchoreo:
            svc.provisioner.openchoreo = svc.openchoreo  # new components register with the local runtime
    elif default_mode() == "lite" or _os.environ.get("VALXEL_LITE_ROUTING", "").lower() in ("1", "true", "on"):
        from .lite.wiring import RuntimeRouter

        svc.openchoreo = RuntimeRouter(openchoreo, svc)
    svc.available_roles = frozenset(available)
    svc.telemetry = default_telemetry(settings)
    from .attachments import AttachmentStore

    svc.attachments = AttachmentStore(settings.artifact_dir)
    from .notify import Notifier

    svc.notifier = Notifier(settings.artifact_dir)
    svc.connections = make_connections(svc)
    from .integrations.estate_mapper import estate_mapper_client

    svc.estate_mapper = estate_mapper_client(stub=settings.mode != "live")
    svc.canary = default_canary(settings, ledger)
    from .evals import InMemoryEvalStore

    svc.evals = InMemoryEvalStore()
    return svc


def default_telemetry(settings: Settings):
    """Agent sessions as OpenTelemetry spans when VALXEL_OTEL_ENDPOINT is set (config/telemetry.yaml)."""
    from .config import config_version
    from .telemetry import Telemetry, load_config

    return Telemetry(load_config(settings.config_dir), config_version=config_version(settings))


def default_packages(github):
    """Live delivery tags shared-lane releases on GitHub and checks GitHub Packages; else in memory."""
    import os

    if os.environ.get("VALXEL_DELIVERY", "stub").lower() == "live":
        from .integrations.packages import GitHubPackages

        return GitHubPackages(github)
    return StubPackageRegistry()


def default_flags(settings: Settings, svc: Services):
    """Each product's own Flipt, from its product.yaml; see integrations/flags.py."""
    import os

    from .integrations.flags import ProductFlags

    def product_flags(product_id: str):
        try:
            product = svc.snapshot(product_id).product
        except Exception:
            return None
        return (product.tools or {}).get("flags") or {}, product.runtime or {}

    spec = (settings.tools.providers.get("flags", {}).get("flipt") or {})
    from .secret_ring import environ

    return ProductFlags(product_flags, live=os.environ.get("VALXEL_DELIVERY", "stub").lower() == "live", env=environ(),
                        token_prefix=spec.get("token_env_prefix", "VALXEL_FLIPT_TOKEN_"))


def default_provisioner(settings: Settings, github, openchoreo):
    """Live delivery creates repos with its own, broader GitHub App token (administration:write),
    used only by the provision step; stubs share the in-memory GitHub."""
    import os

    from .provisioning import RepoProvisioner

    if os.environ.get("VALXEL_DELIVERY", "stub").lower() == "live":
        from .integrations.github import PROVISIONING_PERMISSIONS, GitHubRest

        from .provision_queue import split
        from .signing import github_app_configured, github_app_tokens

        if split():
            return None  # the worker provisions (QueuedProvisioner is set below)
        # Inline: the Provisioning App if configured, else the one App (strict mode refuses this).
        app = "provisioner" if github_app_configured(app="provisioner") else "delivery"
        tokens = github_app_tokens(api=settings.github_api, permissions=PROVISIONING_PERMISSIONS, app=app)
        return RepoProvisioner(GitHubRest(tokens, api=settings.github_api), openchoreo)
    if os.environ.get("VALXEL_DELIVERY", "").lower() == "local":
        from .signing import github_app_configured, github_app_tokens

        if github_app_configured(app="provisioner"):  # a laptop with its own Apps (valxel dev github-apps)
            from .integrations.github import PROVISIONING_PERMISSIONS, GitHubRest

            tokens = github_app_tokens(api=settings.github_api, permissions=PROVISIONING_PERMISSIONS, app="provisioner")
            return RepoProvisioner(GitHubRest(tokens, api=settings.github_api), openchoreo)
    return RepoProvisioner(github, openchoreo)


def default_knowledge(services: Services):
    from .knowledge import Knowledge

    cfg = services.settings.knowledge
    return Knowledge(cfg, services) if cfg is not None else None


def default_quality(services: Services):
    """Live delivery reads each source from GitHub and OpenChoreo; otherwise one offline source
    stands in for all of them (tests inject results through it)."""
    import os

    from .quality import Quality, load_sources
    from .quality.sources import StubQuality

    cfg = services.settings.quality
    if cfg is None:
        return None
    if os.environ.get("VALXEL_DELIVERY", "stub").lower() == "live":
        sources = load_sources(cfg, services)
    else:
        stub = StubQuality(services)
        sources = {name: stub for name in cfg.sources}
        sources["stub"] = stub
    return Quality(cfg, sources)


def mcp_server(settings: Settings, capability: str, provider: str) -> McpHttp | None:
    """A live MCP connection when the platform has the server's URL and credentials, else None
    (the provider then runs as an offline stub, and /api/products says so)."""
    cfg = settings.tools.server_for(capability, provider)
    if cfg is None or not cfg.url or not cfg.auth_value():
        return None
    return McpHttp(cfg.name, cfg.url, headers={cfg.auth_header: cfg.auth_value()})


def default_diagrams(settings: Settings, github) -> dict[str, DiagramPublisher]:
    lucid = mcp_server(settings, "diagrams", "lucid")
    return {"drawio": DrawioPublisher(github),
            "lucid": LucidPublisher(lucid) if lucid else StubLucidPublisher()}


def default_trackers(settings: Settings) -> dict[str, WorkTracker]:
    out: dict[str, WorkTracker] = {}
    jira = mcp_server(settings, "work_tracking", "jira")
    atl = settings.tools.server_for("work_tracking", "jira")
    out["jira"] = JiraTracker(jira, cloud_id=atl.setting("cloud_id") if atl else "") if jira else StubTracker("jira")
    op = mcp_server(settings, "work_tracking", "openproject")
    op_cfg = settings.tools.server_for("work_tracking", "openproject")
    base = op_cfg.url.rsplit("/mcp", 1)[0] if op_cfg and op_cfg.url else ""
    out["openproject"] = OpenProjectTracker(op, base_url=base) if op else StubTracker("openproject")
    return out


def integration_modes(services: Services) -> dict[str, str]:
    """provider -> "live" or "stub", for the admin view."""
    modes = {}
    for name, pub in services.diagrams.items():
        modes[name] = "stub" if isinstance(pub, StubLucidPublisher) else "live"
    for name, tr in services.trackers.items():
        modes[name] = "stub" if isinstance(tr, StubTracker) else "live"
    from .outcomes.read import sources
    from .outcomes.sources import StubSource

    for name, src in sources(services).items():
        if name != "manual":
            modes[name] = "stub" if isinstance(src, StubSource) else "live"
    return modes


def flag_modes(services: Services, product_ids) -> dict[str, str]:
    """product id -> "flipt", "stub" or "none", for the admin view."""
    describe = getattr(services.flags, "describe", None)
    return {pid: describe(pid) for pid in product_ids} if callable(describe) else {}


class DeliveryConfigError(RuntimeError):
    pass


def default_delivery(settings: Settings) -> tuple[GitHub, OpenChoreo]:
    """VALXEL_DELIVERY=live opens real pull requests and runs real builds and deployments;
    anything else keeps both in memory. Live mode needs the GitHub App and OpenChoreo settings."""
    import os

    delivery = os.environ.get("VALXEL_DELIVERY", "stub").lower()
    if delivery == "local":  # the laptop tier (ADR 0007): GitHub for real, builds and deploys here
        from .integrations.github import DELIVERY_PERMISSIONS, GitHubRest

        github = GitHubRest(local_tokens(settings, DELIVERY_PERMISSIONS), api=settings.github_api)
        if local_runtime() == "openchoreo":  # OpenChoreo on this machine (`valxel dev cluster up`)
            return github, openchoreo_client(settings, needs="VALXEL_LOCAL_RUNTIME=openchoreo")
        return github, StubOpenChoreo()
    if delivery != "live":
        return StubGitHub(), StubOpenChoreo()
    from .integrations.github import DELIVERY_PERMISSIONS, GitHubRest

    from .signing import github_app_configured, github_app_tokens

    missing = [] if github_app_configured() else [
        "VALXEL_GITHUB_APP_ID and a key (VALXEL_GITHUB_APP_KMS_KEY_ID, VALXEL_GITHUB_APP_PRIVATE_KEY or "
        "VALXEL_GITHUB_APP_PRIVATE_KEY_FILE)"]
    missing += openchoreo_missing(settings)
    if missing:
        raise DeliveryConfigError(f"VALXEL_DELIVERY=live needs {', '.join(missing)}")
    tokens = github_app_tokens(api=settings.github_api, permissions=DELIVERY_PERMISSIONS)
    return GitHubRest(tokens, api=settings.github_api), openchoreo_client(settings)


def local_runtime() -> str:
    """Where a laptop's products build and deploy: docker (the lite runtime on this Docker, the
    default) or openchoreo (OpenChoreo in a local k3d cluster, the cluster tier's path)."""
    import os

    return (os.environ.get("VALXEL_LOCAL_RUNTIME") or "docker").lower()


def openchoreo_missing(settings: Settings) -> list[str]:
    oc = settings.tools.servers.get("openchoreo")
    missing = []
    if not oc or not oc.url:
        missing.append("VALXEL_OPENCHOREO_MCP_URL")
    if not oc or not oc.setting("token_url"):
        missing.append("VALXEL_OPENCHOREO_TOKEN_URL")
    if not oc or not oc.setting("client_secret"):
        missing.append("VALXEL_OPENCHOREO_CLIENT_SECRET")
    return missing


def openchoreo_client(settings: Settings, *, needs: str = "VALXEL_DELIVERY=live"):
    """OpenChoreo's MCP server with the tool's service client (client-credentials grant)."""
    from .integrations.openchoreo import OpenChoreoMcp

    missing = openchoreo_missing(settings)
    if missing:
        raise DeliveryConfigError(f"{needs} needs {', '.join(missing)}")
    oc = settings.tools.servers["openchoreo"]
    creds = ClientCredentials(oc.setting("token_url"), oc.setting("client_id") or "service_mcp_client",
                              oc.setting("client_secret"), scope=oc.setting("scope"),
                              resource=oc.setting("resource"))
    server = McpHttp("openchoreo", oc.url, auth=creds)
    def open_observer(url: str) -> McpHttp:
        # An observer's tokens name it as their audience when the API's name the API.
        ocreds = ClientCredentials(oc.setting("token_url"), oc.setting("client_id") or "service_mcp_client",
                                   oc.setting("client_secret"), scope=oc.setting("scope"),
                                   resource=url if oc.setting("resource") else None)
        return McpHttp("openchoreo-observer", url, auth=ocreds)

    # Each environment's observer comes from OpenChoreo's records (its data plane's observability
    # plane); observer_url is the one used when they don't name one.
    observer = open_observer(oc.setting("observer_url")) if oc.setting("observer_url") else None
    return OpenChoreoMcp(server, default_namespace=oc.setting("namespace") or "default",
                         console_url=oc.setting("console_url"), git_secret_ref=oc.setting("git_secret_ref"),
                         observer=observer, observers=open_observer)


def local_tokens(settings: Settings, permissions=None):
    """GitHub tokens on a laptop: the delivery App's when it's set up, else VALXEL_GITHUB_TOKEN (a
    personal token, per org with VALXEL_GITHUB_TOKEN__<ORG>)."""
    from .governance.sources import EnvTokenProvider
    from .signing import github_app_configured, github_app_tokens

    if github_app_configured():
        return github_app_tokens(api=settings.github_api, permissions=permissions)
    return EnvTokenProvider()


def make_connections(svc):
    """The workspaces' connections: GitHub installs (when the Apps' slugs and OAuth clients are set),
    the Delivery App's health check (when it can sign), and admins' emails through the notifier."""
    from .connections import AwsConnect, Connections, GitHubAppSettings, GitHubInstalls, aws_health, delivery_health
    from .signing import github_app_configured, github_app_tokens

    apps = {app: GitHubAppSettings.from_env(app) for app in ("delivery", "provisioner")}
    github = GitHubInstalls(apps, api=svc.settings.github_api) if any(apps.values()) else None
    health = {}
    if svc.settings.mode == "live" and github_app_configured():
        health["github"] = delivery_health(github_app_tokens(api=svc.settings.github_api))
    n = svc.notifier
    notify = (lambda to, subject, text: n._send_email(to, subject, text)) if n is not None and n.email_ready() else None
    from .oauth_connections import OAuthTools, clients_from_env, vault_for

    clients = clients_from_env()
    oauth = None
    if clients:
        public = (os.environ.get("VALXEL_PUBLIC_URL") or "http://localhost:8080").rstrip("/")
        oauth = OAuthTools(clients, redirect_uri=f"{public}/api/connections/oauth/callback", vault=vault_for())
    from .cloud import provider

    gcp = azure = None
    if provider() == "gcp":
        from .cloud.gcp.accounts import GcpConnect

        gcp = GcpConnect.from_env()
    if provider() == "azure":
        from .cloud.azure.accounts import AzureConnect

        azure = AzureConnect.from_env()
    conns = Connections(svc.workspaces, github=github,
                        aws=AwsConnect.from_env() if provider() == "aws" else None,
                        notify=notify, health=health, oauth=oauth, gcp=gcp, azure=azure)
    if azure is not None:
        from .cloud.azure.accounts import set_reach
        from .connections import azure_health

        set_reach(conns.azure_reach)  # cost and inventory reads sign in with the connection's IDs
        conns.health_checks["azure"] = azure_health(conns)
    if conns.aws is not None:
        conns.health_checks["aws"] = aws_health(conns)
    if conns.gcp is not None:
        from .connections import gcp_health

        conns.health_checks["gcp"] = gcp_health(conns)
    for tool in clients:
        conns.health_checks[tool] = oauth.health(tool)
    from .billing import provider_for

    conns.billing = provider_for()
    return conns

