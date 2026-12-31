"""Cloud alarms, read from each data plane's own queue (T-199).

A plane's alarms don't call the tool: each cloud puts them somewhere in the plane's own account,
project or subscription that keeps them until the tool reads them, and the tool reads with the
read-only identity it already has there. No credential of ours is kept in a plane, and an alarm
raised while the tool is down waits for it:

  AWS     an SQS queue per region (*sdlc-alarms, 14 days), filled by the plane's AlarmRouting
          (platform-resources aws/alarm-routing-composition.yaml): alarms, Inspector and GuardDuty
          findings; read through VALXEL_AWS_INVENTORY_ROLE
  GCP     a Pub/Sub subscription (valxel-sdlc-alarms, 7 days) on the topic that is the plane's
          notification channel and Security Command Center's notification config; read as the
          project's valxel-agents account
  Azure   an event hub (valxel-sdlc-alarms, 7 days) the plane's action group and Defender for
          Cloud's continuous export publish to; read as the subscription's valxel-agents identity,
          from the last place recorded (a cluster note)

The source vouches for where an alarm came from: it is kept only if it names that account, project
or subscription, and a product that runs there (a security finding no product can be shown to own is
kept as unmatched, as its push route does). Messages are acknowledged once recorded
(FeatureEngine.alarm_changes): one that can't be recorded is read again next run; one that isn't a
Valxel alarm is acknowledged and dropped. The watcher runs it every 30 seconds.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from .signals import (
    from_azure_monitor,
    from_cloud_monitoring,
    from_cloudwatch,
    from_defender,
    from_guardduty,
    from_inspector,
    from_scc_finding,
    resolve_product,
)

log = logging.getLogger(__name__)

NOTE = "alarm-queues"  # Azure's read positions: {subscription: {namespace: {partition: sequence}}}
# Alarms, and the cloud's security findings routed to the same queue (tracker S-16): each parser
# takes its own kind of message and gives [] for the others.
PARSERS = {"aws": (from_cloudwatch, from_inspector, from_guardduty),
           "gcp": (from_cloud_monitoring, from_scc_finding),
           "azure": (from_azure_monitor, from_defender)}
SCOPE = {"aws": "account", "gcp": "project", "azure": "subscription"}
ROUTE_53 = "us-east-1"  # where uptime checks' alarms are, whatever the plane's region


def sources(services) -> dict[tuple[str, str, str], set[str]]:
    """(provider, account, region) -> the products running there, from each product's runtime."""
    out: dict[tuple[str, str, str], set[str]] = {}
    for pid in services.settings.registry:
        try:
            rt = services.snapshot(pid).product.runtime or {}
        except Exception:  # noqa: BLE001 - one product's config doesn't stop the others
            log.warning("alarm queues: product %s unreadable", pid)
            continue
        cloud = rt.get("cloud") or rt.get("aws") or {}
        provider = str(cloud.get("provider") or "aws")
        if provider not in PARSERS:
            continue
        region = str(cloud.get("region") or "")
        regions = sorted({region, ROUTE_53}) if provider == "aws" else [region]
        for account in {str(a) for a in (cloud.get("accounts") or {}).values() if a}:
            for r in regions:
                out.setdefault((provider, account.lower() if provider == "azure" else account, r), set()).add(pid)
    return out


def _signals(services, provider: str, account: str, products: set[str], body: str) -> list[dict]:
    try:
        payload = json.loads(body)
    except ValueError:
        log.warning("alarm queues: a message in %s %s isn't JSON; dropped", provider, account)
        return []
    keep = []
    if not isinstance(payload, dict):
        return []
    for sig in (s for parse in PARSERS[provider] for s in parse(payload)):
        where = str((sig.get("labels") or {}).get(SCOPE[provider]) or "")
        if where.lower() != account.lower():
            log.warning("alarm queues: %s %s carried an alarm for %r; dropped", provider, account, where)
            continue
        if sig.get("category") == "security":
            keep.append(sig)  # never dropped: ingest places it by this account, or keeps it as unmatched
            continue
        pid = resolve_product(services, sig)[0]
        if pid not in products:
            log.warning("alarm queues: %s %s carried an alarm for %r, which doesn't run there; dropped",
                        provider, account, pid or sig.get("product_id"))
            continue
        keep.append(sig)
    return keep


def run(engine: Any) -> dict:
    """The watcher's job: read every plane's queue, record what it holds, acknowledge it."""
    inv = getattr(engine.services, "aws_tags", None)
    if inv is None or not hasattr(inv, "alarm_messages"):
        return {}
    note = dict(engine.cluster.get(NOTE) or {})
    read = recorded = 0
    for (provider, account, region), products in sources(engine.services).items():
        if provider != getattr(inv, "PROVIDER", ""):
            continue  # an installation reads its own cloud (ADR 0014)
        where = {"account": account, "region": region}
        if provider == "gcp":
            where["product_id"] = sorted(products)[0]  # whose workspace's account reads the project
        try:
            msgs = inv.alarm_messages(**where, after=note.get(account))
        except Exception as exc:  # noqa: BLE001 - unreadable now: read next run, nothing lost
            log.warning("alarm queues: %s %s %s unreadable: %s", provider, account, region, type(exc).__name__)
            continue
        if not msgs:
            continue
        sigs = [s for m in msgs for s in _signals(engine.services, provider, account, products, m["body"])]
        # Alarms go on the alarm board (what G6 reads) and production ones into incidents; security
        # findings only open incidents, as from their push routes. Either raises: read again.
        alarms = [s for s in sigs if s.get("category") != "security"]
        if alarms:
            engine.alarm_changes(alarms, background=True)
        if len(alarms) < len(sigs):
            engine.ingest([s for s in sigs if s.get("category") == "security"], background=True)
        pos = inv.ack_alarms(**where, acks=[m["ack"] for m in msgs], after=note.get(account))
        if pos:
            note[account] = pos
        read, recorded = read + len(msgs), recorded + len(sigs)
    engine.cluster.put(NOTE, note)
    return {"read": read, "recorded": recorded}
