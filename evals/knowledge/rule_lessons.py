"""#446 O6. Measure rule authority and context lessons at the selector's output, before any model call."""

import json
from dataclasses import dataclass

from valxel_sdlc.knowledge.selector import select

BUDGET = 4000
CURRENT = "BR-CLN-1"
OLD = "BR-CLN-2"
REMOTE = "BR-CLN-3"
ABSENT = "BR-CLN-4"
BILLING = "clinic/billing"
REQUEST = "Customers get their money back"


@dataclass
class Case:
    name: str
    pack: dict
    expected: dict[str, bool]  # rule id -> full body required (False means historical title only)
    include: tuple[str, ...]
    exclude: tuple[str, ...]
    role: str = "spec"
    title: str = REQUEST
    needs: tuple[str, ...] = ()
    history: tuple[str, ...] = ()


def cases():
    current = dict(id=CURRENT, status="in_force", owner=BILLING, repos=[BILLING],
                   statement="Return funds to the original card", why="Keep the original payment trail")
    old = dict(id=OLD, status="superseded", superseded_by=CURRENT, owner=BILLING, repos=[BILLING],
               statement="Issue store credit", why="Obsolete rationale")
    remote = dict(id=REMOTE, status="in_force", owner="clinic/ledger", repos=["clinic/ledger"],
                  statement="Retain settlement references", why="Reconcile the daily ledger")
    proposed = dict(id=CURRENT, status="approved", feature="CLN-20", repos=[], statement="Send a voucher")
    pending = {"rules": [{"feature": "CLN-20", "rules": [proposed]}]}
    live = ("in force", "Return funds to the original card", "Keep the original payment trail")
    stale = ("Send a voucher", "CLN-20", "Obsolete rationale")

    yield Case("approved-before-release", {"capabilities": pending}, {CURRENT: True},
               ("approved, in flight", "CLN-20", "Send a voucher"), live)
    stopped = {"features": [{"feature_id": "CLN-20", "title": "Pilot", "status": "stopped"}]}
    # A stopped feature stays in history, but its rule no longer binds.
    yield Case("stopped-before-release", {"capabilities": pending, "features": stopped},
               {}, ("Pilot",), (CURRENT, "Send a voucher", "approved, in flight"), history=("CLN-20",))
    yield Case("release-wins-over-stale-snapshot", {"architecture": {"rules": [current]}, "capabilities": pending},
               {CURRENT: True}, live, stale)
    yield Case("lesson-cannot-revive-history", {"architecture": {"rules": [current, old]}},
               {CURRENT: True, OLD: False}, (*live, "superseded by BR-CLN-1", "Issue store credit"),
               stale, needs=(OLD,))

    scoped = {"architecture": {"rules": [current, remote]}}
    ledger = ("Retain settlement references", "Reconcile the daily ledger")
    hidden = (REMOTE, *ledger)
    yield Case("no-lesson", scoped, {CURRENT: True}, live, hidden, role="coder")
    yield Case("matching-lesson", scoped, {CURRENT: True, REMOTE: True}, (*live, *ledger), (),
               role="coder", needs=(REMOTE,))
    yield Case("unrelated-request", scoped, {CURRENT: True}, live, hidden,
               role="coder", title="Export customer profiles", needs=(REMOTE,))
    # The authorized pack omits this id entirely. A lesson cannot look it up or inject it.
    yield Case("unavailable-id", scoped, {CURRENT: True}, live, (*hidden, ABSENT), role="coder", needs=(ABSENT,))


def evaluate(case):
    task = {"title": case.title, "description": "", "repos": [BILLING] if case.role == "coder" else [],
            "learned": [{"needs": list(case.needs), "when": "Give customers their money back"}] if case.needs else []}
    result = select(case.pack, task, case.role, BUDGET)
    actual = sorted((r["kind"], r["id"], r["full"]) for r in result.shown)
    expected = sorted([("rule", key, full) for key, full in case.expected.items()] +
                      [("feature", key, True) for key in case.history])
    missing = [s for s in (*case.expected, *case.history, *case.include) if s not in result.text]
    leaked = [s for s in case.exclude if s in result.text]
    complete = not (missing or leaked or result.unresolved or result.unread) and len(result.text) <= BUDGET
    return {
        "pass": actual == expected and complete,
        "expected": expected, "shown": actual, "missing": missing, "unexpected": leaked,
        "held": result.unresolved, "unread": result.unread, "characters": len(result.text),
    }


def report():
    return {case.name: evaluate(case) for case in cases()}


if __name__ == "__main__":
    rows = report()
    print(json.dumps(rows, indent=2))
    raise SystemExit(int(not all(row["pass"] for row in rows.values())))
