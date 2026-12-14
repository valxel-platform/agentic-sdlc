"""Whether the inception, mapping and program flows ran as designed (config/health.yaml `flows`),
read from each thread's own events: nothing new is recorded. The hourly health job (valxel_sdlc.health)
runs it and raises one alert listing the threads that don't match.

  after      an event happened before any of the events the design says must come first
             (the architecture drafted before the brief was approved)
  max        an event repeated more often than the design expects (a fourth send-back at a gate)
  waiting    a thread has waited on a person longer than `wait_days`
"""

from __future__ import annotations

from datetime import datetime


def _matches(ev: dict, pattern: str) -> bool:
    node, _, kind = pattern.partition(":")
    return ev.get("node") == node and kind in ("*", ev.get("kind"))


def check_thread(thread_id: str, kind: str, state: dict, rules: dict, *, waiting: bool, now: datetime) -> list[dict]:
    """What in one thread doesn't match its flow's design: [{thread, kind, rule, says}]."""
    out: list[dict] = []
    events = sorted((e for e in state.get("events") or [] if e.get("at")), key=lambda e: e["at"])

    def add(rule: str, says: str) -> None:
        out.append({"thread": thread_id, "kind": kind, "rule": rule, "says": says})

    for pattern, needs in (rules.get("after") or {}).items():
        seen: set[str] = set()
        for e in events:
            if _matches(e, pattern) and not any(n in seen for n in needs):
                add("after", f"{e['node']}:{e.get('kind', '')} at {e['at']} came before {' or '.join(needs)}")
                break
            seen.add(f"{e.get('node')}:{e.get('kind')}")
    for pattern, limit in (rules.get("max") or {}).items():
        n = sum(1 for e in events if _matches(e, pattern))
        if n > int(limit):
            add("max", f"{pattern} happened {n} times (the design expects at most {limit})")
    days = rules.get("wait_days")
    if waiting and days and events:
        last = datetime.fromisoformat(events[-1]["at"].replace("Z", "+00:00"))
        idle = (now - last).total_seconds() / 86400
        if idle > float(days):
            add("waiting", f"waiting on a person for {idle:.0f} days (the design allows {days})")
    return out


def check(engine, flows: dict, *, now: datetime) -> list[dict]:
    """Every inception, mapping and program thread the engine knows, against config/health.yaml `flows`."""
    from .inception.graph import PRODUCT_ID as INCEPTION
    from .roadmap.estate_mapping import PRODUCT_ID as ESTATE

    product = {"inception": INCEPTION, "mapping": ESTATE, "program": ESTATE}
    out: list[dict] = []
    for kind, rules in (flows or {}).items():
        if kind not in product:
            continue
        for row in engine._rows(product[kind], kind):
            fid = row["feature_id"]
            out += check_thread(fid, kind, engine._state(fid), rules or {}, waiting=bool(engine.pending(fid)), now=now)
    return out
