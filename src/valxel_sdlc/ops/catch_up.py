"""Signals the tool missed while it couldn't receive them (T-196).

Alerts are pushed to the tool. When it is down, some senders keep trying (EventBridge for a day,
Grafana at every group interval) and some don't (an Azure action group gives up within minutes,
a Cloud Monitoring webhook and GlitchTip try once), and resolutions are the first thing lost. So
the watcher runs this every five minutes; it does real work after a gap (the tool wasn't running)
and hourly:

- cloud alarms: what is firing now in each product account (CloudWatch, Azure Monitor, Cloud
  Monitoring), read through the cloud inventory's read-only identity, against the alarm board.
  Firing there and not here opens or joins an incident, as the webhook would have; firing here and
  not there is resolved.
- Grafana: it resends a firing alert every repeat interval, so a Grafana alert the tool hasn't
  heard about for longer than that has cleared and its resolution was lost.
- GlitchTip, after a gap only: unresolved production issues first seen during it. Its alerts are
  events, not state, so there is nothing to compare hourly.

Every signal goes through the same path as its webhook (FeatureEngine.alarm_changes or ingest) and
carries labels.caught_up, so an incident shows that the tool found it late. A source that can't be
read whole is skipped, never taken as "nothing firing".
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

from .error_tracking import api_token, from_glitchtip
from .signals import from_azure_monitor, from_cloud_monitoring, from_cloudwatch, resolve_product, still_firing

log = logging.getLogger(__name__)

NOTE = "signal-catch-up"  # the cluster note: {"alive": last run, "reconciled": last full reconcile}
GAP_S = 600  # no run for this long: the tool (or its watcher) was away
HOURLY_S = 3600
# platform-foundation gitops/apps/grafana/base/sync: repeat_interval 4h, plus two group intervals.
GRAFANA_REPEAT_S = 4 * 3600 + 2 * 300
CLEARED = "No longer firing at its source: the tool missed the resolution and found it on catch-up."
PARSERS = {"cloudwatch": from_cloudwatch, "azure-monitor": from_azure_monitor,
           "cloud-monitoring": from_cloud_monitoring}
SCOPE = {"cloudwatch": "account", "azure-monitor": "subscription", "cloud-monitoring": "project"}
SOURCE = {"aws": "cloudwatch", "azure": "azure-monitor", "gcp": "cloud-monitoring"}


def _ts(at: str) -> float:
    try:
        return datetime.fromisoformat(str(at).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, UTC).isoformat()


def key(sig: dict) -> tuple:
    """One alarm, however it was reported: the webhook's fingerprint and a listing's can differ."""
    labels = sig.get("labels") or {}
    return (sig["source"], labels.get(SCOPE.get(sig["source"], ""), ""), labels.get("resource", ""),
            labels.get("alarm") or sig.get("title", ""), sig.get("env", ""))


def _caught(sig: dict, **extra) -> dict:
    return {**sig, **extra, "labels": {**(sig.get("labels") or {}), "caught_up": "true"}}


def reconcile(believed: list[dict], current: list[dict], now: str) -> list[dict]:
    """The changes that bring what the tool believes is firing in line with what the source says:
    firing there and not here, then firing here and not there (resolved now)."""
    have = {key(s): s for s in believed if s["status"] == "firing"}
    seen = {key(s): s for s in current if s["status"] == "firing"}
    return ([_caught(s) for k, s in seen.items() if k not in have]
            + [_caught(s, status="resolved", at=now, detail=CLEARED) for k, s in have.items() if k not in seen])


def _products(services) -> list[tuple[str, dict]]:
    out = []
    for pid in services.settings.registry:
        try:
            out.append((pid, services.snapshot(pid).product.runtime or {}))
        except Exception:  # noqa: BLE001 - one product's config doesn't stop the others
            log.warning("catch-up: product %s unreadable", pid)
    return out


def cloud_changes(services, now: str) -> list[dict]:
    """Every product account's firing alarms against the board, per (product, account)."""
    inv, board = getattr(services, "aws_tags", None), getattr(services, "alarms", None)
    if inv is None or board is None or not hasattr(inv, "firing"):
        return []
    changes: list[dict] = []
    listed: dict[tuple[str, str], list[dict] | None] = {}
    for pid, rt in _products(services):
        cloud = rt.get("cloud") or rt.get("aws") or {}
        source = SOURCE.get(cloud.get("provider") or "aws", "")
        region = cloud.get("region") or ""
        # On AWS, uptime checks' alarms are in us-east-1, where Route 53's metrics are.
        regions = sorted({region, "us-east-1"}) if source == "cloudwatch" else [region]
        for account in sorted(set((cloud.get("accounts") or {}).values())):
            for r in regions:
                if (account, r) not in listed:
                    try:
                        raw = inv.firing(account=account, region=r, **(
                            {"product_id": pid} if source == "cloud-monitoring" else {}))
                    except Exception as exc:  # noqa: BLE001 - unreadable: skipped, never "nothing firing"
                        log.warning("catch-up: %s %s unreadable: %s", source, account, type(exc).__name__)
                        listed[(account, r)] = None
                        continue
                    listed[(account, r)] = [s for e in raw for s in PARSERS[source](e)]
            if any(listed[(account, r)] is None for r in regions):
                continue  # a region unread: what's firing in the account isn't known whole
            current = [s for r in regions for s in listed[(account, r)] or [] if resolve_product(services, s)[0] == pid]
            believed = [s for s in board.firing(pid) if s["source"] == source
                        and (s.get("labels") or {}).get(SCOPE[source], "").lower() == str(account).lower()]
            changes += reconcile(believed, current, now)
    return changes


def grafana_resolved(services, now: float) -> list[dict]:
    """Grafana alerts still open here that Grafana hasn't resent within its repeat interval."""
    out, done = [], set()
    for pid in services.settings.registry:
        for iid in services.signals.open_incidents(pid):
            for s in still_firing(services.signals.for_incident(iid)):
                # Only signals that say when they were last received (older ones can't be judged).
                if s["source"] != "prometheus" or not s.get("seen") or s["fingerprint"] in done:
                    continue
                if now - _ts(s["seen"]) > GRAFANA_REPEAT_S:
                    done.add(s["fingerprint"])
                    out.append(_caught(s, status="resolved", at=_iso(now), detail=CLEARED))
    return out


def glitchtip_missed(services, since: float, *, opener=None) -> list[dict]:
    """Unresolved production issues GlitchTip first saw since `since` that never reached the tool."""
    from urllib.parse import quote, urlencode
    from urllib.request import Request, build_opener

    board = getattr(services, "alarms", None)
    out = []
    for pid, rt in _products(services):
        choice = rt.get("error_tracking") or {}
        url, token = str(choice.get("url") or "").rstrip("/"), api_token(pid)
        if choice.get("provider") != "glitchtip" or not url or not token:
            continue
        org = str(choice.get("organization") or pid.lower())
        known = {s["fingerprint"] for s in board.firing(pid)} if board is not None else set()
        q = urlencode({"query": "is:unresolved", "environment": "production"})
        req = Request(f"{url}/api/0/organizations/{quote(org)}/issues/?{q}",  # noqa: S310 - the product's own GlitchTip
                      headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
        try:
            # shortcut: first page only (GlitchTip's newest 100); more after a long outage waits for its own alert.
            with (opener or build_opener()).open(req, timeout=10) as resp:
                issues = json.loads(resp.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            log.warning("catch-up: GlitchTip for %s unreadable: %s", pid, type(exc).__name__)
            continue
        for i in issues if isinstance(issues, list) else []:
            if not isinstance(i, dict) or _ts(str(i.get("firstSeen") or "")) < since:
                continue
            project = str((i.get("project") or {}).get("slug") or "")
            payload = {"attachments": [{"title": str(i.get("title") or ""),
                                        "title_link": f"{url}/{org}/issues/{i.get('id')}",
                                        "fields": [{"title": "Project", "value": project},
                                                   {"title": "Environment", "value": "production"}]}]}
            out += [_caught(s) for s in from_glitchtip(payload, pid) if s["fingerprint"] not in known]
    return out


def run(engine: Any, *, clock=None) -> dict:
    """The watcher's job: catch up after a gap, and reconcile the clouds and Grafana hourly."""
    import time

    t = (clock or time.time)()
    note = dict(engine.cluster.get(NOTE) or {})
    alive, reconciled = float(note.get("alive") or 0), float(note.get("reconciled") or 0)
    gap = bool(alive) and t - alive > GAP_S
    out: dict = {"gap_s": round(t - alive) if gap else 0}
    if gap or t - reconciled >= HOURLY_S:
        now = _iso(t)
        alarms = cloud_changes(engine.services, now)
        if gap:
            alarms += glitchtip_missed(engine.services, alive)
        out["alarms"] = engine.alarm_changes(alarms, background=True) if alarms else {}
        grafana = grafana_resolved(engine.services, t)
        out["grafana"] = engine.ingest(grafana, background=True) if grafana else []
        out["changes"] = len(alarms) + len(grafana)
        note["reconciled"] = t
        if out["changes"]:
            log.warning("catch-up: %d signal changes the tool hadn't received", out["changes"])
    note["alive"] = t
    engine.cluster.put(NOTE, note)
    return out
