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


class GcpAssets:
    """`workspace_of(product_id)`: the product's workspace from the registry, whose own account the
    search runs as (ADR 0014)."""

    def __init__(self, search: Callable[..., list[dict]], workspace_of: Callable[[str], str] | None = None) -> None:
        self.search, self.workspace_of = search, workspace_of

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
    return GcpAssets(search_assets(connect), workspace_of) if connect else None
