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


SUBSCRIPTION = "valxel-sdlc-alarms"  # platform-foundation gcp-data-plane alarms.tf
PUBSUB = "https://pubsub.googleapis.com/v1"


def pubsub_post(connect: Any) -> Callable[..., dict]:
    """POST to Pub/Sub as the project's valxel-agents account, which may consume the plane's alarm
    subscription and no other (deploy/gcp-connect)."""
    def post(project: str, path: str, body: dict, workspace: str = "") -> dict:
        import json
        from urllib.request import Request, urlopen

        req = Request(f"{PUBSUB}/{path}", data=json.dumps(body).encode(), method="POST",  # noqa: S310
                      headers={"Authorization": f"Bearer {connect.token(project, 'agents', workspace=workspace)}",
                               "Content-Type": "application/json"})
        with urlopen(req, timeout=30) as resp:  # noqa: S310 - fixed host
            return json.loads(resp.read() or b"{}")

    return post


class GcpAssets:
    """`workspace_of(product_id)`: the product's workspace from the registry, whose own account the
    search runs as (ADR 0014). `post(project, path, body, workspace)`: Pub/Sub, for the plane's alarms."""
    PROVIDER = "gcp"


    def __init__(self, search: Callable[..., list[dict]], workspace_of: Callable[[str], str] | None = None,
                 post: Callable[..., dict] | None = None) -> None:
        self.search, self.workspace_of, self.post = search, workspace_of, post

    def _sub(self, project: str) -> str:
        from urllib.parse import quote

        return f"projects/{quote(project)}/subscriptions/{SUBSCRIPTION}"

    def alarm_messages(self, *, account: str, region: str = "", product_id: str = "",
                       after: dict | None = None) -> list[dict]:
        """What Cloud Monitoring published to the plane's alarm topic: each message's incident, and
        what acknowledges it. Raises if the subscription can't be read."""
        if self.post is None:
            return []
        import base64

        ws = self.workspace_of(product_id) if self.workspace_of and product_id else ""
        got = self.post(account, f"{self._sub(account)}:pull", {"maxMessages": 100}, ws)
        return [{"body": base64.b64decode((m.get("message") or {}).get("data") or "").decode("utf-8", "replace"),
                 "ack": m["ackId"]} for m in got.get("receivedMessages") or []]

    def ack_alarms(self, *, account: str, region: str = "", acks: list, product_id: str = "") -> dict:
        ws = self.workspace_of(product_id) if self.workspace_of and product_id else ""
        if acks and self.post is not None:
            self.post(account, f"{self._sub(account)}:acknowledge", {"ackIds": list(acks)}, ws)
        return {}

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
    return GcpAssets(search_assets(connect), workspace_of, pubsub_post(connect)) if connect else None
