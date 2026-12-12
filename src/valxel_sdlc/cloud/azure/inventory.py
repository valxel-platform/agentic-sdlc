"""What carries a product's tags in an Azure subscription: Azure Resource Graph
(ResourceInventory; tracker CP-405). Run as the subscription's valxel-agents identity (Reader),
signed in for the job through AzureConnect."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any
from urllib.request import Request, urlopen

from .accounts import ARM

PRODUCT, FEATURE, RESOURCE = "valxel:product", "valxel:feature", "valxel:resource"
ID = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
API = "2022-10-01"


def resource_graph(connect: Any) -> Callable[[str, str], list[dict]]:
    def query(subscription: str, kql: str) -> list[dict]:
        token, out, skip = connect.token(subscription, "agents"), [], ""
        while True:
            body = {"subscriptions": [subscription], "query": kql,
                    "options": {"resultFormat": "objectArray", **({"$skipToken": skip} if skip else {})}}
            req = Request(f"{ARM}/providers/Microsoft.ResourceGraph/resources?api-version={API}",  # noqa: S310
                          data=json.dumps(body).encode(), method="POST",
                          headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
            with urlopen(req, timeout=30) as resp:  # noqa: S310 - fixed host
                got = json.loads(resp.read())
            out += list(got.get("data") or [])
            skip = got.get("$skipToken") or ""
            if not skip:
                return out

    return query


EVENTHUBS = "https://eventhubs.azure.net/.default"
ALARM_HUB = "valxel-sdlc-alarms"  # platform-foundation azure-data-plane alarms.tf


def eventhub_read(connect: Any, wait_s: float = 5.0) -> Callable[[str, str, dict], list[tuple[str, int, str]]]:
    """Read a plane's alarm hub as the subscription's valxel-agents identity (Data Receiver on that hub
    only): every event after `positions` ({partition: sequence number}; none: all the hub keeps), as
    (partition, sequence number, body). Stops once a wait brings nothing new."""
    def read(subscription: str, namespace: str, positions: dict) -> list[tuple[str, int, str]]:
        import threading
        import time

        from azure.core.credentials import AccessToken
        from azure.eventhub import EventHubConsumerClient

        class _Token:
            def get_token(self, *scopes, **_kw):
                return AccessToken(connect.token(subscription, "agents", scope=EVENTHUBS), int(time.time()) + 300)

        client = EventHubConsumerClient(f"{namespace}.servicebus.windows.net", "$Default", ALARM_HUB, _Token())
        got: list[tuple[str, int, str]] = []
        quiet = threading.Event()

        def on_batch(ctx, events):
            got.extend((ctx.partition_id, e.sequence_number, e.body_as_str()) for e in events)
            if not events:
                quiet.set()

        start = {p: int(n) for p, n in positions.items()} or "-1"
        worker = threading.Thread(target=client.receive_batch, args=(on_batch,), daemon=True,
                                  kwargs={"max_wait_time": wait_s, "starting_position": start,
                                          "starting_position_inclusive": False})
        worker.start()
        quiet.wait(timeout=60)
        client.close()
        worker.join(timeout=10)
        return got

    return read


class AzureResources:
    PROVIDER = "azure"

    def __init__(self, query: Callable[[str, str], list[dict]],
                 read: Callable[[str, str, dict], list[tuple[str, int, str]]] | None = None) -> None:
        self.read = read
        self.query = query

    def _found(self, product_id: str, account: str) -> list[dict]:
        if not ID.match(product_id or ""):
            raise ValueError(f"not a product id: {product_id!r}")
        # The id is checked above: letters, digits, `_` and `-` only, so it can't end the string.
        kql = (f"resources | where tags['{PRODUCT}'] =~ '{product_id}' "
               "| project id, type, tags")
        return [{"id": r.get("id", ""), "type": r.get("type", ""), "tags": dict(r.get("tags") or {})}
                for r in self.query(account, kql)]

    def resources(self, *, account: str, product_id: str) -> list[dict]:
        return [{"id": r["id"], "type": r["type"], "feature_id": r["tags"].get(FEATURE, ""), "labels": r["tags"]}
                for r in self._found(product_id, account)]

    def tagged(self, *, product_id: str, account: str, region: str = "") -> list[dict]:
        """The shape ops.inventory reads from AWS's tagging API: arn (here the resource ID), resource
        and feature."""
        return [{"arn": r["id"], "resource": r["tags"].get(RESOURCE, ""), "feature": r["tags"].get(FEATURE, "")}
                for r in self._found(product_id, account)]

    def alarm_messages(self, *, account: str, region: str = "", after: dict | None = None) -> list[dict]:
        """What the plane's action group published to its alarm event hub (platform-foundation
        azure-data-plane alarms.tf): each event's body, and its place in the hub, read from after the
        last place acknowledged (`after`: {namespace: {partition: sequence number}})."""
        if self.read is None:
            return []
        out = []
        for ns in self.query(account, "resources | where type =~ 'microsoft.eventhub/namespaces' "
                                      "and name endswith '-alarms' | project name"):
            name = str(ns.get("name") or "")
            for part, seq, body in self.read(account, name, dict((after or {}).get(name) or {})):
                out.append({"body": body, "ack": (name, part, seq)})
        return out

    def ack_alarms(self, *, account: str, region: str = "", acks: list, after: dict | None = None) -> dict:
        """The read position to keep: each partition's last sequence number recorded."""
        pos = {ns: dict(v) for ns, v in (after or {}).items()}
        for ns, part, seq in acks:
            pos.setdefault(ns, {})[part] = max(int(seq), int(pos[ns].get(part, -1)))
        return pos


def from_env(env: Any = None, connect: Any = None) -> AzureResources | None:
    from .accounts import AzureConnect

    connect = connect or AzureConnect.from_env(env)
    return AzureResources(resource_graph(connect), eventhub_read(connect)) if connect else None
