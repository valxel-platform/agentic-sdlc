"""OpenChoreo targets, capacity, AWS resources and alarms for a feature's components."""

from __future__ import annotations

import logging

from ..integrations.openchoreo import PIPELINE
from ..state import FeatureState

log = logging.getLogger(__name__)


def oc_target(lane, repo: str) -> dict:
    """Where a repo builds and runs in OpenChoreo, from the owning product's runtime block."""
    rt = (lane.runtime if lane is not None else None) or {}
    return {"component": (rt.get("components") or {}).get(repo, repo), "project": rt.get("openchoreo_project"),
            "namespace": rt.get("namespace"), "pipeline": tuple(rt.get("pipeline") or PIPELINE)}


def _resource_owner(snap):
    """component short name -> (project, namespace): the component's lane runtime, or the product's
    for shared lanes (they run inside the product)."""
    lanes = snap.lane_of_repo()
    product_rt = snap.product.runtime or {}

    def target(component: str):
        repo = next((r for r in lanes if r.split("/", 1)[-1] == component), None)
        rt = ((lanes[repo].runtime if repo else None) or product_rt)
        return rt.get("openchoreo_project"), rt.get("namespace")

    return target


def _staging_targets(snap) -> dict[str, float]:
    """Requests or events per second per component for staging's load test: its pods at the plan's headroom."""
    cap = snap.capacity or {}
    util = float((cap.get("headroom") or {}).get("utilization", 0.6))
    out = {}
    for repo, c in (cap.get("components") or {}).items():
        pods = int((c.get("staging") or {}).get("min") or 0)
        per_pod = float(c.get("measured_per_pod") or c.get("per_pod") or 0)
        ratio = float((c.get("staging") or {}).get("cpu") or 1) / float(((c.get("production") or {}).get("growth") or {}).get("cpu") or 1)
        if pods and per_pod:
            out[repo] = round(pods * per_pod * ratio * util, 1)
    return out


def _capacity_change(services, state: FeatureState, snap) -> list[dict]:
    """The approved maximums the design's added load raises (empty without a capacity plan)."""
    from ..capacity import change

    ref = (state.get("artifacts") or {}).get("HLD")
    cap = getattr(snap, "capacity", None) or {}
    if not ref or not cap:
        return []
    try:
        return change(cap, services.artifacts.load(ref))
    except Exception:
        return []


def _apply_capacity(services, snap, target: dict, env: str, *, repo: str = "", role: str = "",
                    ref: str = "") -> dict | None:
    """The environment's replicas, CPU, memory and autoscaling from the product's approved capacity
    plan (runtime/capacity.yaml); for a job, its schedule, time zone and time limit from job.yaml at
    the commit being deployed (jobs.py); for a connector, the webhook paths its route exposes and the
    hosts its egress allows, from integration.yaml at that commit, plus the endpoint of each bucket
    its object-store pulls read and where its identity gets credentials (connectors.py); for an agent, the
    tools it may call and those it calls without a person, from agent.yaml (agent_tools.py), and its eval
    grader's release and whether it drives the suite (outside production). The last
    environment in the pipeline is production."""
    from .. import agent_tools, channels, connectors, jobs
    from ..environments import apply_capacity

    pipeline = list(target.get("pipeline") or [])
    name = "production" if pipeline and env == pipeline[-1] else env
    extra: dict = {}
    if repo and role in jobs.ROLES:
        extra = jobs.read_configs(services.github, repo, ref, name)
    elif repo and role == connectors.ROLE:
        extra = connectors.read_configs(services.github, repo, ref)
        bound = connectors.bucket_egress(services, snap, target, env,
                                         connectors.pull_resources(services.github, repo, ref))
        if bound:
            extra = {**extra, "egressHosts": sorted({*extra.get("egressHosts", []), *bound.get("egressHosts", [])}),
                     **({"egressCIDRs": bound["egressCIDRs"]} if bound.get("egressCIDRs") else {})}
    elif repo and role == channels.ROLE:
        extra = channels.read_configs(services.github, repo, ref)
    elif repo and role == agent_tools.ROLE:
        # Its tools, and for its eval grader (ADR 0017): the release it grades, and whether it drives
        # the eval suite against it (every environment but production).
        extra = {**agent_tools.read_configs(services.github, repo, ref), "evalsCommit": ref,
                 "evalsDrive": name != "production"}
    try:
        return apply_capacity(services, snap, target, name, extra=extra)
    except Exception:
        return None


def _ensure_alert_rules(services, snap, target: dict, role: str = "") -> list[str]:
    """Give a component the rules it lacks. A failure here never stops a deployment; the next
    deployment tries again."""
    from ..ops.alert_rules import traits_for

    traits = traits_for(getattr(snap, "alert_rules", None) or {}, target["component"].rsplit("/", 1)[-1], role=role)
    ensure = getattr(services.openchoreo, "ensure_traits", None)
    if not traits or not callable(ensure):
        return []
    try:
        return ensure(component=target["component"], traits=traits, project=target["project"],
                      namespace=target["namespace"])
    except Exception:
        return []


def _alarms_firing(services, state: FeatureState) -> list[dict]:
    from ..ops.firing import for_feature

    try:
        return for_feature(getattr(services, "alarms", None), state)
    except Exception:
        return []


def _build_cost(services, state: FeatureState) -> dict | None:
    from ..finops.views import build_so_far

    try:
        return build_so_far(getattr(services, "cost_ledger", None), state)
    except Exception:
        return None


def aws_summary(services, state: FeatureState, snap, ref) -> dict | None:
    """G4 and G6 see the cloud services, each component's access and the cost per environment (VX-19)."""
    from .. import resources

    # G6's ref is the release document. Read the approved prices, even after catalog changes.
    artifacts = state.get("artifacts") or {}
    if ref and ref == artifacts.get("REL"):
        from ..ops.cost_plan import normalized

        ref = artifacts.get("HLD")
        if state.get("cost_plan"):
            plan = normalized(state["cost_plan"])
            rows = [{**{"access": {}, "sizes": {}, "service": r["type"]}, **r} for r in plan.get("resources", [])]
            return {"resources": rows, "monthly_usd": plan["monthly_usd"],
                    "self_provisioned": plan.get("self_provisioned") or [],
                    "cloud": plan["provider"], "cloud_name": resources.cloud_name({"cloud": plan["provider"]}),
                    "accounts": plan.get("accounts", {}), "region": plan["region"],
                    "note": "Indicative catalog estimate approved at G4."}
    if not ref or not snap.aws_catalog:
        return None
    rt = snap.product.runtime or {}
    hld = services.artifacts.load(ref) if isinstance(ref, dict) else ""
    from .phase import _offerings

    offers = _offerings(services, state["product_id"]) if "new " in hld else {}
    return resources.summary(hld, snap.aws_catalog, list(rt.get("pipeline") or PIPELINE),
                             rt.get("cloud") or rt.get("aws"), offers)


def aws_plan(services, state: FeatureState, snap, ref) -> list[dict]:
    """The approved design's Resources, and the platform's sandboxes for each code-sandbox component
    (whether or not the product has an AWS catalog)."""
    from .. import resources
    from ..sandboxes import ROLE as CODE_SANDBOX

    if not ref:
        return []
    sandboxes = [r.name.split("/", 1)[-1] for lane in snap.lanes().values() for r in lane.repos
                 if r.role == CODE_SANDBOX]
    reporting = [r.name.split("/", 1)[-1] for lane in snap.lanes().values() for r in lane.repos
                 if r.role == "reporting"]
    hld = services.artifacts.load(ref)
    out = [] if not snap.aws_catalog and not sandboxes else resources.plan(
        hld, snap.aws_catalog or {}, _resource_owner(snap), product_id=state["product_id"],
        feature_id=state["feature_id"], data_class=snap.product.data_class, code_sandboxes=sandboxes,
        existing=_existing_types(services, snap), reporting=reporting)
    return out + realm_plan(services, state, snap, hld) + uptime_plan(services, state, snap)


def realm_plan(services, state: FeatureState, snap, hld: str) -> list[dict]:
    """The product's Keycloak realm, when the design names who may call its APIs (access_model.py):
    one keycloak-realm Resource for the whole product, bound like any other Resource."""
    from .. import access_model
    from .phase import access_record

    if not access_model.parse(hld)["apis"]:
        return []
    roles = {r.name: r.role for r in snap.product.repos or []}
    params = access_model.realm_parameters(state["product_id"], access_record(services, state["product_id"]), hld,
                                           roles)
    owner = next((a["audience"] for a in params["apis"]), "")
    project, namespace = _resource_owner(snap)(owner)
    return [{"name": f"{params['realm']}-realm", "type": access_model.RESOURCE_TYPE, "project": project,
             "namespace": namespace, "owner": owner, "stateful": True, "parameters": params, "sizes": {},
             "outputs": {"issuer": "the realm's issuer URL, which every API's token check is set to"}}]


UPTIME_TYPE = "uptime-check"
UPTIME_PATH = "/auth/me"  # every BFF answers it with 200, signed in or not (template-bff AuthController)
GRADER_TYPE = "agent-grader-alarms"
# role -> (type, name suffix, outputs): what the platform watches on each component of that role
WATCHED = {"bff": (UPTIME_TYPE, "uptime", {"id": "the cloud's check, from several places on the internet"}),
           "agent": (GRADER_TYPE, "grader", {})}


def uptime_plan(services, state: FeatureState, snap) -> list[dict]:
    """What the platform watches, until OpenChoreo already runs it: one uptime-check Resource per BFF,
    the product's only way in (T-190), whose checker requests the BFF's address once uptime_addresses
    sets it; and one agent-grader-alarms Resource per agent, the cloud's log alarms on its eval grader
    (ADR 0017). Both alarm through the plane's alarm queue."""
    from ..cloud import tags_for
    from ..repo_policy import component_name

    existing = _existing_types(services, snap)
    rt = snap.product.runtime or {}
    cloud = str((rt.get("cloud") or rt.get("aws") or {}).get("provider") or "aws")
    owner = _resource_owner(snap)
    out = []
    for r in snap.product.repos or []:
        if r.role not in WATCHED:
            continue
        kind, suffix, outputs = WATCHED[r.role]
        comp = component_name(snap.product, r.name)
        name = f"{comp}-{suffix}"[:63].rstrip("-")
        if name in existing:
            continue
        project, namespace = owner(r.name.split("/", 1)[-1])
        out.append({"name": name, "type": kind, "project": project, "namespace": namespace, "owner": comp,
                    "stateful": False, "sizes": {},
                    "parameters": {"component": comp, "tags": tags_for(cloud, {
                        "valxel:product": state["product_id"], "valxel:resource": name})},
                    "outputs": outputs})
    return out


def uptime_addresses(services, state: FeatureState, stage: str) -> str:
    """Once a stage's components are deployed: each uptime check's address there, the BFF's address
    and UPTIME_PATH, so the cloud's checker starts. Re-binding is idempotent; production is re-bound
    on behalf of the person who bound it at G6."""
    done = []
    for d in (state.get("deployments") or {}).values():
        spec = d.get("spec") or {}
        if d.get("kind") != "resource" or spec.get("type") != UPTIME_TYPE:
            continue
        env = d["env"]
        try:
            url = str(services.openchoreo.deployment(component=spec["parameters"]["component"], env=env,
                                                     project=spec["project"], namespace=spec.get("namespace"))
                      .get("url") or "")
        except Exception:  # not deployed there yet: checked once it is
            log.warning("no address for %s in %s", spec["parameters"]["component"], env, exc_info=True)
            continue
        if not url.startswith("https://"):
            continue
        production = stage == "production"
        services.openchoreo.bind_resource(
            name=spec["name"], env=env, size=d.get("size") or "small", project=spec["project"],
            namespace=spec.get("namespace"), pipeline=tuple(d.get("pipeline") or PIPELINE), retain=False,
            actor=d.get("bound_by") or f"agent:{stage}", actor_type="human" if production else "agent",
            configs={"url": url.rstrip("/") + UPTIME_PATH})
        done.append(f"{spec['parameters']['component']} at {url}")
    return f"uptime checks on {', '.join(done)}" if done else ""


def _existing_types(services, snap) -> dict[str, str]:
    """name -> type of the product's resources OpenChoreo already runs: one made under an old type
    name keeps it (resources.plan)."""
    lister = getattr(services.openchoreo, "list_resources", None)
    rt = snap.product.runtime or {}
    if not callable(lister) or not rt.get("openchoreo_project"):
        return {}
    try:
        return {r["name"]: r.get("type", "") for r in lister(project=rt["openchoreo_project"],
                                                              namespace=rt.get("namespace"))}
    except Exception:  # noqa: BLE001 - an unreadable inventory: new resources get the neutral type
        return {}


def bind_resource(services, state: FeatureState, res: dict, stage: str, *, actor: str, actor_type: str) -> dict:
    """Create or update an approved Resource and bind it to the stage's environment with its size."""
    from ..resources import size_for

    snap = services.feature_snapshot(state)
    pipeline = tuple((snap.product.runtime or {}).get("pipeline") or PIPELINE)
    env = env_for(stage, pipeline)
    spec = res.get("spec") or res
    applied = services.openchoreo.apply_resource(name=spec["name"], type=spec["type"], parameters=spec["parameters"],
                                                 project=spec["project"], namespace=spec.get("namespace"))
    t = (snap.aws_catalog.get("types") or {}).get(spec["type"]) or {}
    size = (size_for({"type": spec["type"], "sizes": spec.get("sizes") or {}}, env, snap.aws_catalog)
            if t.get("sizes") else (spec.get("sizes") or {}).get(env) or "small")  # a platform type: its own sizes
    rec = services.openchoreo.bind_resource(name=spec["name"], env=env, size=size, actor=actor, actor_type=actor_type,
                                            project=spec["project"], namespace=spec.get("namespace"), pipeline=pipeline,
                                            # Stored data outlives its binding: OpenChoreo keeps it (VX-19).
                                            retain=bool(spec.get("stateful")))
    return {"repo": f"resource:{spec['name']}", "kind": "resource", "component": spec["name"], "project": spec["project"],
            "namespace": spec.get("namespace"), "pipeline": list(pipeline), "env": env, "size": size,
            "release": rec.get("release") or applied.get("release", ""), "change": applied.get("change", ""),
            "spec": spec, "bound_by": actor}


def realm_redirects(services, state: FeatureState, stage: str) -> str:
    """Once a stage's components are deployed: the realm's sign-in addresses there, from each web
    app's BFF address (access_model.redirect_configs). Re-binding is idempotent, so a node that runs
    again changes nothing. Production is re-bound on behalf of the person who bound it at G6."""
    from .. import access_model

    deps = list((state.get("deployments") or {}).values())
    realm = next((d for d in deps if d.get("kind") == "resource"
                  and (d.get("spec") or {}).get("type") == access_model.RESOURCE_TYPE), None)
    if not realm:
        return ""
    env, spec = realm["env"], realm["spec"]
    urls = {}
    for d in deps:
        if d.get("role") in access_model.EDGE and d.get("env") == env:
            try:
                urls[access_model.client_of(d["repo"])] = services.openchoreo.deployment(
                    component=d["component"], env=env, project=d.get("project"),
                    namespace=d.get("namespace")).get("url") or ""
            except Exception:  # no address yet: no sign-in there yet
                log.warning("no address for %s in %s", d["repo"], env, exc_info=True)
    configs = access_model.redirect_configs(spec["parameters"], urls)
    if not configs["apps"]:
        return ""
    production = stage == "production"
    services.openchoreo.bind_resource(
        name=spec["name"], env=env, size=realm.get("size") or "small", project=spec["project"],
        namespace=spec.get("namespace"), pipeline=tuple(realm.get("pipeline") or PIPELINE), retain=True,
        actor=realm.get("bound_by") or f"agent:{stage}", actor_type="human" if production else "agent",
        configs=configs)
    return f"{spec['name']}: sign-in at " + ", ".join(sorted(configs["apps"])) + f" in {env}"


def env_for(stage: str, pipeline: tuple[str, ...]) -> str | None:
    """dev is the first environment, production the last, staging the one in between (if any)."""
    if stage == "dev":
        return pipeline[0]
    if stage == "production":
        return pipeline[-1]
    return pipeline[1] if len(pipeline) > 2 else None
