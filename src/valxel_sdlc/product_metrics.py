"""A product's own metrics in its cloud's store, read the way the platform's Grafana reads them
(platform-foundation docs/grafana.md), so goals and the incident triage see the same numbers people
see on the product's dashboards.

    AWS           the plane account's metrics reader in the tools cluster's grafana namespace
                  (http://metrics-reader-<account>-<region>.grafana.svc), with ?project=<project>: the
                  reader pins every query to that project and signs it for CloudWatch. Products share
                  a plane's account, and the reader is what keeps one product from reading another's.
    Google Cloud  Managed Service for Prometheus' query API for the plane's project, as the project's
                  valxel-agents account (roles/monitoring.viewer), impersonated for 15 minutes
    Azure         the plane's Azure Monitor workspace (found by the plane's name in the subscription),
                  as the subscription's valxel-agents identity (Monitoring Data Reader)

On Google Cloud and Azure nothing pins a query to one product, so where a workspace's products share
a plane only queries this module writes (the triage's, each naming its project) go there; a goal's
own PromQL is refused (store_for(..., own_query=True)).
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

TIMEOUT_S = 15
AZURE_PROMETHEUS_SCOPE = "https://prometheus.monitor.azure.com/.default"
AZURE_MONITOR_API = "2023-04-03"


class NoStore(Exception):
    """The product's metrics can't be read from here; the message says why."""


@dataclass
class Store:
    """A Prometheus HTTP API: `url` is its base (…/api/v1 follows), `params` go on every request."""
    url: str
    params: dict = field(default_factory=dict)
    headers: Callable[[], dict] = dict
    http: Any = None  # callable(url, params, headers) -> json

    def _get(self, path: str, params: dict) -> dict:
        return (self.http or _http_get)(f"{self.url}/api/v1/{path}", {**self.params, **params}, self.headers())

    def query(self, promql: str, at: float) -> dict:
        return self._get("query", {"query": promql, "time": f"{at:.0f}"})

    def query_range(self, promql: str, start: float, end: float, step_s: int) -> dict:
        return self._get("query_range", {"query": promql, "start": f"{start:.0f}", "end": f"{end:.0f}",
                                         "step": f"{step_s}s"})


def store_for(product_id: str, runtime: dict | None, plane: str, *, own_query: bool = False,
              gcp: Any = None, azure: Any = None, http: Any = None, arm: Any = None, workspace: str = "") -> Store:
    """The store holding the product's metrics on `plane` (prod or nonprod). Raises NoStore.
    `workspace`: the product's, which Google Cloud's token is for (ADR 0014)."""
    from . import support
    from .cloud import onboarding
    from .environments import names

    rt = runtime or {}
    cloud = rt.get("cloud") or {}
    provider = cloud.get("provider", "")
    account = onboarding.plane_accounts(cloud).get(support.PLANE_KEYS.get(plane, ""), "")
    if not provider or not account:
        raise NoStore(f"{product_id}'s runtime.cloud doesn't say where its {plane} plane is")
    if provider == "aws":
        region = cloud.get("region", "")
        if not region:
            raise NoStore(f"{product_id}'s runtime.cloud has no region")
        return Store(url=f"http://metrics-reader-{account}-{region}.grafana.svc",
                     params={"project": names(product_id)["project"]}, http=http)
    if own_query and support.shares(rt):
        raise NoStore(f"{product_id} shares its workspace's {plane} plane, where nothing keeps one product's "
                      "metrics from another's: read this goal with sql, or from the product's own planes")
    if provider == "gcp":
        from .cloud.gcp.accounts import GcpConnect

        connect = gcp or GcpConnect.from_env()
        if connect is None:
            raise NoStore("VALXEL_GCP_SERVICE_ACCOUNT isn't set, so the tool can't act in Google Cloud")
        gcp_token, ws = connect.token, workspace
        return Store(url=f"https://monitoring.googleapis.com/v1/projects/{account}/location/global/prometheus",
                     headers=lambda: {"Authorization": f"Bearer {gcp_token(account, 'agents', workspace=ws)}"},
                     http=http)
    if provider == "azure":
        from .cloud.azure.accounts import AzureConnect

        connect = azure or AzureConnect.from_env()
        if connect is None:
            raise NoStore("VALXEL_AZURE_FEDERATION_ISSUER isn't set, so the tool can't act in Azure")
        plane_name = support.clusters(product_id, rt)[plane]
        endpoint = azure_query_endpoint(account, plane_name, connect.token(account, "agents"), arm=arm)
        return Store(url=endpoint.rstrip("/"), http=http,
                     headers=lambda: {"Authorization":
                                      f"Bearer {connect.token(account, 'agents', scope=AZURE_PROMETHEUS_SCOPE)}"})
    raise NoStore(f"{product_id}'s runtime.cloud names {provider!r}, not aws, gcp or azure")


def azure_query_endpoint(subscription: str, plane: str, token: str, *, arm: Any = None) -> str:
    """The plane's Azure Monitor workspace's Prometheus query endpoint: the workspace the plane stack
    made, named for the plane (platform-foundation tofu/modules/azure-data-plane/observability.tf)."""
    from .cloud.azure.accounts import arm_get

    got = (arm or arm_get)(f"/subscriptions/{subscription}/providers/Microsoft.Monitor/accounts", token,
                           AZURE_MONITOR_API)
    for ws in got.get("value") or []:
        if ws.get("name") == plane:
            endpoint = ((ws.get("properties") or {}).get("metrics") or {}).get("prometheusQueryEndpoint", "")
            if endpoint:
                return endpoint
    raise NoStore(f"no Azure Monitor workspace named {plane} in subscription {subscription}")


# ------------------------------------------------------------------ the triage's HTTP view

def http_red(store: Store, *, project: str, component: str, start: float, end: float,
             step_s: int = 300) -> dict[str, list]:
    """A component's requests, server errors and latency from the templates' own metrics
    (http_server_requests_seconds), in the shape the observer's HTTP view has: {name: [{time, value}]}.
    Every selector names the project and the component."""
    sel = f'project="{_label(project)}",component="{_label(component)}"'
    queries = {
        "requestCount": f"sum(rate(http_server_requests_seconds_count{{{sel}}}[5m])) * 60",
        "errorCount": f'sum(rate(http_server_requests_seconds_count{{{sel},outcome="SERVER_ERROR"}}[5m])) * 60',
        "latencyP95": f"histogram_quantile(0.95, sum by (le) (rate(http_server_requests_seconds_bucket{{{sel}}}[5m])))",
    }
    out: dict[str, list] = {}
    for name, q in queries.items():
        body = store.query_range(q, start, end, step_s)
        result = ((body or {}).get("data") or {}).get("result") or []
        values = result[0].get("values", []) if result else []
        out[name] = [{"time": float(t), "value": float(v)} for t, v in values if not math.isnan(float(v))]
    return out


def _label(value: str) -> str:
    return str(value).replace("\\", "\\\\").replace('"', '\\"')


def _http_get(url: str, params: dict, headers: dict) -> dict:
    import httpx

    r = httpx.get(url, params=params, headers=headers, timeout=TIMEOUT_S, trust_env=not url.startswith("http://"))
    r.raise_for_status()
    return r.json()



def fill_http(observed: dict, product_id: str, runtime: dict | None, component: str, *, plane: str = "prod",
              minutes: int = 60, now: float | None = None, **store_kw) -> dict:
    """The observer's per-call HTTP view is empty on Google Cloud and Azure: OpenChoreo's metrics
    modules there don't implement it. Fill it from the templates' own metrics in the cloud's store,
    and say so (metrics.http_source). Leaves `observed` as it is when the observer has numbers, or
    when the store can't be read (metrics.http_note says why)."""
    import time

    from .environments import names

    metrics = observed.setdefault("metrics", {})
    http = metrics.get("http") or {}
    if any(isinstance(v, list) and v for v in http.values()):
        return observed
    rt = runtime or {}
    project = rt.get("openchoreo_project") or names(product_id)["project"]
    end = now if now is not None else time.time()
    try:
        store = store_for(product_id, rt, plane, **store_kw)
        red = http_red(store, project=project, component=component.rsplit("/", 1)[-1], start=end - minutes * 60,
                       end=end)
    except Exception as exc:  # noqa: BLE001 - best effort: triage works without it
        metrics["http_note"] = f"no HTTP metrics from the observer or the cloud's store: {str(exc)[:200]}"
        return observed
    metrics["http"] = {k: v[-12:] for k, v in red.items()}
    metrics["http_source"] = "the templates' http_server_requests_seconds, from the cloud's metrics store"
    observed["available"] = True
    return observed
