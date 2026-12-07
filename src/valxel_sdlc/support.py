"""Who may open a product's dashboards and agent traces, and where (the Support page).

Support reaches a product's Grafana (metrics and HTTP requests) and MLflow (its agents'
traces) only through the tool: the product's Support page links to them, and the tool is their only
sign-in (web/oidc_provider.py), so it decides, at each sign-in:

- Grafana: the product's own members (anyone who may see the product) and the workspace's Support
  group may open it, as Viewer; the workspace's admins and owners as Editor. It shows only that
  product's metrics, even on a plane products share (platform-foundation, docs/grafana.md).
- MLflow: there is one per cluster, so products that share their workspace's clusters share it
  (one for nonprod, one for prod), and a product with clusters of its own (always for PHI and
  payments) has its own. Only the groups a workspace admin has granted may open it: per workspace
  for the shared MLflow, per product for a product's own (workspaces.support). Agent traces can
  hold prompts and tool data, so nobody has it until then. Inside a shared MLflow, people with it
  see every sharing product's agent traces, filtered by product.

Each Grafana sign-in is for one product: Grafana puts a person in that product's organization only.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import UTC, datetime

PLANES = ("prod", "nonprod")
PLANE_KEYS = {"nonprod": "non_production", "prod": "production"}
EDITOR_ROLES = ("admin", "owner")


@dataclass(frozen=True)
class Access:
    grafana: str = ""     # "Viewer", "Editor" or "" (none)
    mlflow: bool = False

    def allows(self, to: str) -> bool:
        return bool(self.grafana) if to == "grafana" else self.mlflow if to == "mlflow" else False


def access(user, product_id: str, workspace: str, visible: list[str], mlflow_groups: list[str]) -> Access:
    """What `user` may open for the product. `visible` is the products they may see (lanes_for),
    `mlflow_groups` the product's granted groups (slugs in its workspace)."""
    groups = {g.lower() for g in getattr(user, "groups", []) or []}
    in_support = bool(workspace) and f"{workspace}/support".lower() in groups
    member = product_id in visible
    if not (member or in_support):
        return Access()
    role = (getattr(user, "roles", {}) or {}).get(workspace, "")
    grafana = "Editor" if role in EDITOR_ROLES else "Viewer"
    mlflow = bool(workspace) and any(f"{workspace}/{g}".lower() in groups for g in mlflow_groups)
    return Access(grafana=grafana, mlflow=mlflow)


def grafana_url() -> str:
    return os.environ.get("VALXEL_GRAFANA_URL", "").rstrip("/")


def clusters(product_id: str, runtime: dict | None) -> dict[str, str]:
    """The product's cluster on each plane: product.yaml's runtime.data_planes (the workspace's
    shared pair, or its own), else its own by name."""
    from .environments import names

    planes = (runtime or {}).get("data_planes") or {}
    own = names(product_id)
    return {plane: str(planes.get(key) or own[key]) for plane, key in PLANE_KEYS.items()}


def shares(runtime: dict | None) -> bool:
    return ((runtime or {}).get("cloud") or {}).get("placement") == "shared"


def mlflow_scope(product_id: str, workspace: str, runtime: dict | None) -> str:
    """Whose grant decides who opens the product's MLflow: its workspace's, when it shares the
    workspace's clusters (and so their MLflow), else its own."""
    return workspace if shares(runtime) and workspace else product_id


# Where MLflow opens after sign-in: the traces of the `agents` experiment, which every plane's
# MLflow creates first (id 1, platform-foundation gitops/apps/mlflow: mlflow-setup checks it), in
# MLflow's own hash routes. Products sharing a plane are told apart there by their spans'
# openchoreo.dev/project attribute.
MLFLOW_LANDING = "/#/experiments/1/traces"


def mlflow_url(cluster: str, runtime: dict | None = None) -> str:
    """A cluster's MLflow: the platform puts it at mlflow.<the cluster's domain>. A plane this tool
    built (AWS, Google Cloud, Azure) answers at <plane>.<VALXEL_PLANE_DOMAIN>; any other cluster by
    VALXEL_MLFLOW_URL ("https://mlflow.{cluster}.example.com")."""
    from .dataplanes import CLOUDS

    provider = ((runtime or {}).get("cloud") or {}).get("provider", "")
    plane_domain = os.environ.get("VALXEL_PLANE_DOMAIN", "").strip(".")
    if provider in CLOUDS and plane_domain:
        return f"https://mlflow.{cluster}.{plane_domain}"
    template = os.environ.get("VALXEL_MLFLOW_URL", "")
    return template.format(cluster=cluster).rstrip("/") if template else ""


def links(product_id: str, granted: Access, planes: dict[str, str], shared: bool = False,
          runtime: dict | None = None) -> list[dict]:
    """The Support page's links for the product, only those the person may open. Each goes through
    the tool (/api/support/open), which signs them in. `planes` is the product's cluster per plane."""
    out = []
    base = f"/api/support/open?product={product_id}"
    if granted.grafana and grafana_url():
        out.append({"to": "grafana", "label": "Dashboards", "role": granted.grafana,
                    "detail": "Grafana: requests, errors and latency per route",
                    "href": f"{base}&to=grafana"})
    if granted.mlflow:
        for plane in PLANES:
            if planes.get(plane) and mlflow_url(planes[plane], runtime):
                out.append({"to": "mlflow", "plane": plane, "cluster": planes[plane],
                            "label": f"Agent traces ({plane})",
                            "detail": ("MLflow: what agents did, step by step. Shared by the workspace's products: "
                                       f"filter by {product_id}" if shared else
                                       "MLflow: what the product's agents did, step by step"),
                            "href": f"{base}&to=mlflow&plane={plane}"})
    return out


# -- logs and request traces, read through each environment's OpenChoreo observer -----------------

MAX_LOG_LINES = 300
MAX_LINE = 2000


@dataclass(frozen=True)
class Scope:
    """Where a product's logs and traces may be read: its own OpenChoreo namespace and project, its
    components and its environments. Every read is pinned to these, never to what the browser asks
    beyond them, so products on a shared cluster stay apart."""
    namespace: str
    project: str
    components: tuple[str, ...]
    environments: tuple[str, ...]


def scope(product_id: str, runtime: dict | None) -> Scope:
    rt = runtime or {}
    comps = tuple(sorted({str(c) for c in (rt.get("components") or {}).values() if c}))
    envs = tuple(str(e) for e in (rt.get("pipeline") or []) if e) or ("production",)
    return Scope(namespace=str(rt.get("namespace") or "default"),
                 project=str(rt.get("openchoreo_project") or product_id.lower()),
                 components=comps, environments=envs)


def may_read(granted: Access, what: str, data_class: str) -> bool:
    """Request traces (their structure: hops, timings, status, routes) for everyone who may support
    the product. Log lines can carry customer data, so for a product whose data class isn't general
    only the groups an admin grants (the same grant as agent traces)."""
    if not granted.grafana:
        return False
    if what == "logs":
        return data_class == "general" or granted.mlflow
    return what == "traces"


def window_end(until: str) -> datetime | None:
    """A logs window's end: ISO 8601 or epoch milliseconds (Grafana's $__to). None means now; so does
    anything unreadable or in the future (a link's oddity reads up to now rather than failing)."""
    text = (until or "").strip()
    if not text:
        return None
    try:
        end = (datetime.fromtimestamp(int(text) / 1000, UTC) if text.isdigit()
               else datetime.fromisoformat(text.replace("Z", "+00:00")))
    except (ValueError, OverflowError, OSError):
        return None
    if end.tzinfo is None:
        end = end.replace(tzinfo=UTC)
    return None if end >= datetime.now(UTC) else end
