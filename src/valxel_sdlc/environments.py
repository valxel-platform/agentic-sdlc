"""A product's own environments, set up at its product gate, and the capacity each deployment runs with.

    one OpenChoreo control plane, workflow plane and non-production observability plane, shared
    each product:  <pid>-nonprod   data plane (cluster) for dev, staging and change-set environments
                   <pid>-prod      data plane (cluster) for production
                   <pid>-observe   production observability plane: production logs never leave the product

    product gate approved
      -> clusters: a pull request to the platform's infrastructure repo (VALXEL_INFRA_REPO) adding the
         product's two data-plane clusters and its production observability plane, from the platform's
         templates (platform/openchoreo/clusters.yaml); the platform's GitOps creates them and registers
         them with the control plane
      -> environments: once the data planes are registered, the product's project, its dev and staging
         environments on <pid>-nonprod, production on <pid>-prod (created for the person who approved
         the gate, VX-3), and the deployment pipeline dev -> staging -> production. Until then the step
         waits; `valxel environments --product <PID>` (or the setup API) finishes it.
    every deployment
      -> the release binding gets that environment's capacity from runtime/capacity.yaml
         (valxel_sdlc.capacity.binding_configs): replicas, CPU, memory, and the autoscaler's range

A lite product (`runtime.mode: lite`) is hosted while it is built: no clusters of its own; its
project, dev and staging live in Valxel's lite namespace on the shared non-production data plane
(VALXEL_SHARED_DATA_PLANE, VALXEL_LITE_NAMESPACE), isolated from other products as OpenChoreo
isolates projects. It has no production until it goes live on the customer's VM (lite mode, part
4); until then its G6 waits for go-live.

Every step is safe to repeat.
"""

from __future__ import annotations

import os

import yaml

STAGES = ("dev", "staging", "production")
NON_PRODUCTION = ("dev", "staging")
AUTOSCALER = "autoscaler"  # the platform's ClusterTrait (platform/openchoreo/autoscaler.yaml)
# Non-production runs on spot nodes and scales to zero outside working hours (the platform's
# scheduler reads `awake`); production never does.
AWAKE = "Mon-Fri 07:00-19:00 America/Chicago"


MODES = ("full", "lite")
LITE_PHASES = ("hosted", "live")


def shared_plane() -> str:
    """The shared non-production data plane, where lite products run while they are built."""
    return os.environ.get("VALXEL_SHARED_DATA_PLANE", "") or "valxel-shared-nonprod"


def lite_namespace() -> str:
    """The OpenChoreo namespace hosted lite products share; each is its own project in it."""
    return os.environ.get("VALXEL_LITE_NAMESPACE", "") or "valxel-lite"


def default_mode() -> str:
    """The runtime mode new products get at their product gate (VALXEL_RUNTIME_MODE: full | lite)."""
    mode = (os.environ.get("VALXEL_RUNTIME_MODE", "") or "full").lower()
    return mode if mode in MODES else "full"


def hosted(runtime: dict | None) -> bool:
    """A lite product that hasn't gone live: it runs on the shared plane, with no production yet."""
    rt = runtime or {}
    return rt.get("mode") == "lite" and (rt.get("phase") or "hosted") == "hosted"


def names(product_id: str) -> dict:
    pid = product_id.lower()
    return {"project": pid, "non_production": f"{pid}-nonprod", "production": f"{pid}-prod",
            "observability": f"{pid}-observe", "pipeline": f"{pid}-pipeline"}


def runtime_entry(product_id: str, tier: int, mode: str = "full", today: str = "") -> dict:
    """What product.yaml's runtime says about where the product runs."""
    n = names(product_id)
    if mode == "lite":
        # Hosted while built; `hosted_since` starts the 90-day hosted period.
        return {"tier": tier, "stage": "pilot", "mode": "lite", "phase": "hosted", "hosted_since": today,
                "namespace": lite_namespace(),
                "data_planes": {"non_production": shared_plane()},
                "observability": {"non_production": "shared"}}
    return {"tier": tier, "stage": "pilot",
            "data_planes": {"non_production": n["non_production"], "production": n["production"]},
            "observability": {"non_production": "shared", "production": n["observability"]}}


def cluster_files(product_id: str, tier: int, template: str, zones: int, awake: str = AWAKE, *,
                  owner: str = "", planes: dict | None = None) -> dict[str, str]:
    """The product's clusters for the infrastructure repo, from the platform's template (a YAML
    document with {product}, {name}, {kind}, {zones} and {tier} placeholders, one per cluster kind).
    With `owner` (a workspace whose clusters the product shares) they're the workspace's, named
    `planes`."""
    n = {**names(product_id), **{k: v for k, v in (planes or {}).items() if k in ("non_production", "production")}}
    if owner:
        n["observability"] = n["production"].rsplit("-", 1)[0] + "-observe"
    who = (owner or product_id).lower()
    out = {}
    for kind, name, z, spot, awake in (("data-plane", n["non_production"], 1, "true", awake),
                                       ("data-plane", n["production"], zones, "false", ""),
                                       ("observability-plane", n["observability"], min(zones, 2), "false", "")):
        text = template.format(product=who, name=name, kind=kind, zones=z, tier=tier, spot=spot,
                               awake=awake)
        out[f"clusters/{who}/{name}.yaml"] = text
    return out


DEFAULT_TEMPLATE = """# {name}: the {kind} cluster of product {product} (tier {tier}), created by the platform's
# GitOps from this file and registered with the shared OpenChoreo control plane.
apiVersion: platform.valxel.io/v1alpha1
kind: ProductCluster
metadata:
  name: {name}
  labels: {{ valxel.io/product: "{product}", valxel.io/plane: "{kind}" }}
spec:
  plane: {kind}
  zones: {zones}
  nodes: {{ min: 1, max: 10, architecture: arm64, spot: {spot} }}
  awake: "{awake}"
"""


def setup(services, *, product_id: str, tier: int, approver: str, infra_repo: str | None = None,
          template: str = "", zones: int = 2, thread_id: str = "", awake: str = AWAKE,
          mode: str = "full", cloud: dict | None = None, planes: dict | None = None) -> list[dict]:
    """The product's clusters and its OpenChoreo project, environments and pipeline (when its data
    planes are registered). Returns the steps, like inception setup. On AWS, Google Cloud and Azure
    the tool builds the two data planes itself in the product's accounts (dataplanes.py); on an
    installation whose cloud isn't known the clusters are a pull request to the infrastructure repo."""
    steps: list[dict] = []
    gh = services.github
    infra_repo = infra_repo if infra_repo is not None else os.environ.get("VALXEL_INFRA_REPO", "")

    def step(name: str, fn) -> None:
        try:
            steps.append({"step": name, "ok": True, **(fn() or {})})
        except Exception as exc:  # recorded; the rest still runs
            steps.append({"step": name, "ok": False, "error": f"{type(exc).__name__}: {exc}"})

    def clusters() -> dict:
        if mode == "lite":
            return {"skipped": True, "why": "lite mode: on the shared non-production plane until it goes live on "
                                            "its own VMs; no clusters of its own"}
        shared = (cloud or {}).get("placement") == "shared" and (cloud or {}).get("workspace")
        # A workspace's shared clusters are proposed by the first product that shares them; the
        # pull request for the next is empty, and the platform team closes it.
        files = cluster_files(product_id, tier, template or DEFAULT_TEMPLATE, zones, awake,
                              owner=str((cloud or {})["workspace"]) if shared else "", planes=planes)
        if not infra_repo:
            return {"skipped": True, "files": sorted(files),
                    "why": "VALXEL_INFRA_REPO isn't set: give the platform team these cluster definitions"}
        branch = f"valxel/clusters-{product_id.lower()}"
        for path, text in files.items():
            gh.put_file(repo=infra_repo, branch=branch, path=path, content=text,
                        message=f"{thread_id or product_id}: {path}")
        pr = gh.open_pr(repo=infra_repo, branch=branch, title=f"Clusters for {product_id}", files=sorted(files),
                        labels=["valxel", "inception"],
                        body=(f"The data-plane clusters and production observability plane for {product_id} (tier "
                              f"{tier}), approved at its product gate by {approver}. Once they're registered with "
                              "the control plane, the tool creates the product's environments."))
        return {"url": pr["url"], "repo": infra_repo, "files": sorted(files)}

    from .cloud import UnknownCloud
    from .cloud import provider as installation_cloud

    try:
        here = installation_cloud()
    except UnknownCloud:
        here = ""
    from . import dataplanes

    if mode != "lite" and here in dataplanes.CLOUDS:

        step("data_planes", lambda: dataplanes.build(services, product_id=product_id, cloud=cloud or {"provider": here},
                                                     approver=approver, zones=zones, thread_id=thread_id,
                                                     infra_repo=infra_repo))
    else:
        step("clusters_pr", clusters)
    if mode != "lite":
        # The product's file for the platform's telemetry: its Grafana organization and the data
        # class its agent traces get (platform_products.py).
        from . import platform_products

        step("telemetry_pr", lambda: platform_products.propose(services, product_id=product_id, cloud=cloud,
                                                               infra_repo=infra_repo, thread_id=thread_id))
    step("environments", lambda: environments(services, product_id=product_id, approver=approver, mode=mode,
                                              planes=planes))
    return steps


def hosted_environments(services, *, product_id: str, approver: str) -> dict:
    """A lite product while it is built: its project, dev and staging in the lite namespace on the
    shared non-production data plane. No production: that comes with go-live, on the customer's VM."""
    n, ns, plane = names(product_id), lite_namespace(), shared_plane()
    oc = services.openchoreo
    if not callable(getattr(oc, "ensure_environment", None)):
        return {"skipped": True, "why": "this OpenChoreo client can't create environments"}
    if oc.data_plane(name=plane, namespace=ns).get("state") != "ready":
        return {"waiting": [plane],
                "why": f"waiting for the shared data plane {plane} in namespace {ns}; the platform registers it "
                       f"once for all lite products, then run `valxel environments --product {product_id}`"}
    done = {"project": oc.ensure_project(project=n["project"], pipeline=n["pipeline"], namespace=ns),
            "pipeline": oc.ensure_pipeline(name=n["pipeline"], stages=list(NON_PRODUCTION), namespace=ns)}
    for env in NON_PRODUCTION:
        done[env] = oc.ensure_environment(name=env, data_plane=plane, production=False, actor="agent:setup",
                                          namespace=ns, labels={"valxel.io/plane": "shared"})
    who = approver.split(",")[0].strip() or "unknown"
    return {"created": done, "approved_by": who, "hosted": True, "namespace": ns}


def environments(services, *, product_id: str, approver: str, mode: str = "full",
                 planes: dict | None = None) -> dict:
    """The project, environments and pipeline, once both data planes are registered. `planes`: the
    product's data planes when they aren't its own (a workspace's shared clusters, product.yaml
    runtime.data_planes)."""
    if mode == "lite":
        return hosted_environments(services, product_id=product_id, approver=approver)
    n = {**names(product_id), **{k: v for k, v in (planes or {}).items() if k in ("non_production", "production")}}
    oc = services.openchoreo
    if not callable(getattr(oc, "ensure_environment", None)):
        return {"skipped": True, "why": "this OpenChoreo client can't create environments"}
    waiting = [dp for dp in (n["non_production"], n["production"]) if oc.data_plane(name=dp).get("state") != "ready"]
    if waiting:
        return {"waiting": waiting,
                "why": f"waiting for the data planes {', '.join(waiting)}; run `valxel environments --product "
                       f"{product_id}` once the platform has registered them"}
    done = {"project": oc.ensure_project(project=n["project"], pipeline=n["pipeline"]),
            "pipeline": oc.ensure_pipeline(name=n["pipeline"], stages=list(STAGES))}
    labels = {"valxel.io/product": product_id.lower()}
    for env in NON_PRODUCTION:
        done[env] = oc.ensure_environment(name=env, data_plane=n["non_production"], production=False,
                                          actor="agent:setup", labels=labels)
    who = approver.split(",")[0].strip() or "unknown"
    done["production"] = oc.ensure_environment(name="production", data_plane=n["production"], production=True,
                                               actor=f"human:{who}", labels=labels)
    return {"created": done, "approved_by": who}


# ------------------------------------------------------------------------------ on deployment

def apply_capacity(services, snap, target: dict, env: str, *, extra: dict | None = None) -> dict | None:
    """Give a component's binding in `env` its capacity, and `extra` settings of its type (a job's
    schedule, a connector's routes and egress). A failure never stops a deployment; the next deployment tries again."""
    from .capacity import binding_configs

    cap = getattr(snap, "capacity", None) or {}
    configure = getattr(services.openchoreo, "configure_binding", None)
    if not callable(configure) or not (cap or extra):
        return None
    got = binding_configs(cap, target["component"], env) if cap else None
    if not got and not extra:
        return None
    configs, traits = got or ({}, {})
    configs = {**configs, **(extra or {})}
    short = target["component"].rsplit("/", 1)[-1]
    try:
        if traits:
            ensure = getattr(services.openchoreo, "ensure_traits", None)
            if callable(ensure):
                ensure(component=target["component"], project=target.get("project"), namespace=target.get("namespace"),
                       traits=[{"name": AUTOSCALER, "kind": "ClusterTrait", "instanceName": f"{short}-{AUTOSCALER}",
                                "parameters": {}}])
            traits = {f"{short}-{AUTOSCALER}": traits[AUTOSCALER]}
        configure(component=target["component"], env=env, configs=configs, traits=traits,
                  project=target.get("project"), namespace=target.get("namespace"))
    except Exception as exc:
        return {"component": target["component"], "env": env, "error": f"{type(exc).__name__}: {exc}"}
    return {"component": target["component"], "env": env, "replicas": configs.get("replicas"),
            "autoscaler": traits or None, **({"settings": extra} if extra else {})}


def load(text: str) -> dict:
    raw = yaml.safe_load(text or "") or {}
    return raw if isinstance(raw, dict) else {}
