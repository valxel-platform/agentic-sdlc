"""What carries a product's labels in a Google Cloud project: Cloud Asset Inventory
(ResourceInventory; tracker CP-205). Run as the project's valxel-agents account (roles
cloudasset.viewer), impersonated for the job through GcpConnect."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .. import id_from_label, label_key, label_value

PRODUCT, FEATURE, RESOURCE = label_key("valxel:product"), label_key("valxel:feature"), label_key("valxel:resource")


def search_assets(connect: Any) -> Callable[..., list[dict]]:
    def search(project: str, query: str, workspace: str = "") -> list[dict]:
        from google.cloud import asset_v1  # the 'gcp' extra
        from google.oauth2.credentials import Credentials

        creds = Credentials(token=connect.token(project, "agents", workspace=workspace))
        client = asset_v1.AssetServiceClient(credentials=creds)
        pages = client.search_all_resources(request={"scope": f"projects/{project}", "query": query})
        return [{"name": r.name, "asset_type": r.asset_type, "labels": dict(r.labels)} for r in pages]

    return search


MONITORING = "https://monitoring.googleapis.com/v3"
OPEN_ALERTS = "state%3D%22OPEN%22"  # state="OPEN"


def monitoring_get(connect: Any) -> Callable[..., dict]:
    """GET a Cloud Monitoring v3 path as the project's valxel-agents account (roles/monitoring.viewer)."""
    def get(project: str, path: str, workspace: str = "") -> dict:
        import json
        from urllib.request import Request, urlopen

        req = Request(f"{MONITORING}/{path}",  # noqa: S310
                      headers={"Authorization": f"Bearer {connect.token(project, 'agents', workspace=workspace)}"})
        with urlopen(req, timeout=30) as resp:  # noqa: S310 - fixed host
            return json.loads(resp.read())

    return get


class GcpAssets:
    """`workspace_of(product_id)`: the product's workspace from the registry, whose own account the
    search runs as (ADR 0014). `get(project, path, workspace)`: Cloud Monitoring, for the alerts."""

    def __init__(self, search: Callable[..., list[dict]], workspace_of: Callable[[str], str] | None = None,
                 get: Callable[..., dict] | None = None) -> None:
        self.search, self.workspace_of, self.get = search, workspace_of, get

    def firing(self, *, account: str, region: str = "", product_id: str = "") -> list[dict]:
        """Every open alert in the project, as its webhook channel would send the incident
        (ops.signals.from_cloud_monitoring keeps Valxel's: the policy's documentation says whose)."""
        if self.get is None:
            return []
        from datetime import datetime
        from urllib.parse import quote

        ws = self.workspace_of(product_id) if self.workspace_of and product_id else ""
        alerts, page = [], ""
        while True:
            got = self.get(account, f"projects/{quote(account)}/alerts?filter={OPEN_ALERTS}"
                                    + (f"&pageToken={quote(page)}" if page else ""), ws)
            alerts += list(got.get("alerts") or [])
            page = got.get("nextPageToken") or ""
            if not page:
                break
        policies: dict[str, dict] = {}
        out = []
        for a in alerts:
            name = str((a.get("policy") or {}).get("name") or "")
            if not name.startswith(f"projects/{account}/alertPolicies/"):
                continue
            if name not in policies:
                policies[name] = self.get(account, quote(name), ws)
            pol = policies[name]
            opened = str(a.get("openTime") or "")
            try:
                started = str(int(datetime.fromisoformat(opened.replace("Z", "+00:00")).timestamp()))
            except ValueError:
                started = ""
            out.append({"incident": {
                "state": "open", "documentation": pol.get("documentation") or {},
                "policy_name": pol.get("displayName") or "", "scoping_project_id": account,
                "condition_name": next((c.get("displayName", "") for c in pol.get("conditions") or []), ""),
                "started_at": started, "summary": "", "url": ""}})
        return out

    def _found(self, product_id: str, account: str) -> list[dict]:
        query = f"labels.{PRODUCT}={label_value(product_id)}"
        if self.workspace_of is None:
            return self.search(account, query)
        return self.search(account, query, self.workspace_of(product_id))

    def resources(self, *, account: str, product_id: str) -> list[dict]:
        return [{"id": r["name"], "type": r["asset_type"], "feature_id": id_from_label(r["labels"].get(FEATURE, "")),
                 "labels": dict(r["labels"])} for r in self._found(product_id, account)]

    def tagged(self, *, product_id: str, account: str, region: str = "") -> list[dict]:
        """The shape ops.inventory reads from AWS's tagging API: arn (here the asset's full name),
        resource and feature."""
        return [{"arn": r["name"], "resource": r["labels"].get(RESOURCE, ""),
                 "feature": id_from_label(r["labels"].get(FEATURE, ""))} for r in self._found(product_id, account)]


def from_env(env: Any = None, workspace_of: Callable[[str], str] | None = None) -> GcpAssets | None:
    from .accounts import GcpConnect

    connect = GcpConnect.from_env(env)
    return GcpAssets(search_assets(connect), workspace_of, monitoring_get(connect)) if connect else None
