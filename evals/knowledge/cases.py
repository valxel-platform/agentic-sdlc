"""Synthetic knowledge packs for ADR 0019 section 6."""

from dataclasses import dataclass, field

Key = tuple[str, str]
REPO = "shop/payments"
OP = ("contract", f"{REPO} POST /refunds")
ADR = ("decision", "ADR-9000")
CAP = ("capability", "PAY-CAP-1")
INC = ("incident", "PAY-INC-1")


@dataclass
class Case:
    name: str
    pack: dict
    expected: set[Key]
    request: str = "Change refund processing to prevent duplicate refunds"
    unread: set[str] = field(default_factory=set)
    forbidden_full: set[Key] = field(default_factory=set)

    def task(self):
        return {
            "title": self.request,
            "description": "",
            "repos": [REPO],
            "changing": [OP[1]] if OP in self.expected else [],
        }


def pack(count=1, operations=1, incidents=1):
    decisions = [
        {
            "id": f"ADR-{i:04}",
            "status": "accepted",
            "repos": ["shop/catalog"],
            "title": f"Catalog partition {i} cache policy",
            "decision": "Refresh inventory snapshots after each import and invalidate stale entries.",
        }
        for i in range(1, count)
    ]
    decisions.append(
        {
            "id": ADR[1],
            "status": "accepted",
            "repos": [REPO],
            "title": "Refund authorization",
            "decision": "Require a supervisor for every refund.",
        }
    )
    ops = [f"GET /accounts/{i:02}" for i in range(1, operations)] + ["POST /refunds"]
    history = [
        {"id": f"PAY-INC-{i}", "title": "Dashboard latency", "severity": "low", "status": "closed"}
        for i in range(incidents, 1, -1)
    ]
    history.append(
        {
            "id": INC[1],
            "title": "Duplicate refunds",
            "cause": "Retries ignored idempotency keys",
            "severity": "high",
            "status": "closed",
        }
    )
    return {
        "architecture": {"adrs": decisions},
        "contracts": {"apis": {REPO: {"operations": ops, "version": "1", "path": "openapi.yaml"}}},
        "capabilities": {"live": [{"id": CAP[1], "name": "Reverse a settled card payment"}]},
        "incidents": {"incidents": history},
    }


def cases():
    for count in (10, 40, 100, 200):
        yield Case(f"decisions-{count}", pack(count), {ADR, OP, CAP, INC})
    yield Case("operation-26", pack(operations=26), {OP})
    yield Case("incident-11", pack(incidents=11), {INC})
    crowded = pack(100)
    yield Case("paraphrase", crowded, {CAP}, "Give shoppers their money back after checkout")
    stale = pack()
    stale["architecture"]["adrs"].append(
        {
            "id": "ADR-0001",
            "title": "Automatic refunds",
            "status": "superseded",
            "superseded_by": ADR[1],
            "repos": [REPO],
            "decision": "Never require a supervisor.",
        }
    )
    yield Case("superseded", stale, {ADR}, forbidden_full={("decision", "ADR-0001")})
    conflict = pack()
    conflict["architecture"]["adrs"].append(
        {
            "id": "ADR-9001",
            "title": "Automatic refunds",
            "status": "accepted",
            "repos": [REPO],
            "decision": "Never require a supervisor for refunds.",
        }
    )
    yield Case("conflict", conflict, {ADR, ("decision", "ADR-9001")})
    broken = pack()
    del broken["incidents"]
    broken["errors"] = {"incidents": "TimeoutError: unavailable"}
    yield Case("unread", broken, {ADR}, unread={"incidents"})
