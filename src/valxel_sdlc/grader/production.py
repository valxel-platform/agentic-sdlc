"""The production grader (ADR 0018, T-202, T-206): after the fact, never in the flow.

It reads the tool's feed (grader.feed) with its own cursor and, for each case written, applies rules
that need no model and keeps each product's pair metrics:

  rules           a critic rejection at a heading or id the document doesn't have (an invented
                  reason); a phase that escalated; people overturning the critic either way
  pair metrics    per product and phase: cases, first-time approvals, escalations, the critic
                  passing what people sent back (a false pass) or blocking what they approved
  proposed cases  overturns and invented reasons, for a person to accept into the cases (T-207)

Nothing here changes a result. Its state (the cursor, the counters, the proposals) and its report are
the grader's own, in its state directory.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from ..eval_case import people_approved
from . import feed

log = logging.getLogger(__name__)
STATE = "grader/production.json"
REPORT = "grader/production-report.json"
MAX_PROPOSALS = 500


def rules(case: dict) -> list[str]:
    """What this case shows, one word each: invented_location, escalated, critic_false_pass,
    critic_false_fail."""
    out = []
    items = (case.get("critic") or {}).get("items") or []
    if any(i.get("located") == "nowhere" for i in items):
        out.append("invented_location")
    if case.get("status") == "escalated":
        out.append("escalated")
    approved = people_approved_of(case)
    critic_passed = case.get("status") == "passed"
    if approved is False and critic_passed:
        out.append("critic_false_pass")
    if approved is True and not critic_passed:
        out.append("critic_false_fail")
    return out


def take(state: dict, case: dict) -> None:
    """Count one written case into the state. A case is written again when it's labelled: only its
    latest version counts (state['seen'] keeps what each id added)."""
    key = f"{case.get('product_id')}/{case.get('phase')}"
    found = rules(case)
    labelled = people_approved_of(case)
    mine = {"labelled": labelled is not None, "first_time": labelled is True, **{f: True for f in found}}
    before = state.setdefault("seen", {}).get(case["id"], {})
    counts = state.setdefault("metrics", {}).setdefault(key, {})
    for name in set(before) | set(mine):
        counts[name] = counts.get(name, 0) - int(bool(before.get(name))) + int(bool(mine.get(name)))
    counts["cases"] = counts.get("cases", 0) + (0 if before else 1)
    state["seen"][case["id"]] = mine
    if {"invented_location", "critic_false_pass", "critic_false_fail"} & set(found):
        props = state.setdefault("proposals", [])
        if all(p["case_id"] != case["id"] for p in props) and len(props) < MAX_PROPOSALS:
            props.append({"case_id": case["id"], "product_id": case.get("product_id"), "phase": case.get("phase"),
                          "why": [f for f in found if f != "escalated"]})


def people_approved_of(case: dict) -> bool | None:
    from ..eval_case import EvalCase

    return people_approved(EvalCase.from_dict(case))


def report(state: dict) -> dict:
    """Each product and phase's pair metrics as rates, and the proposals waiting."""
    out = {}
    for key, c in sorted((state.get("metrics") or {}).items()):
        n, labelled = c.get("cases", 0), c.get("labelled", 0)
        out[key] = {"cases": n, "labelled": labelled,
                    "first_time_rate": round(c.get("first_time", 0) / labelled, 4) if labelled else None,
                    "escalation_rate": round(c.get("escalated", 0) / n, 4) if n else None,
                    "critic_false_pass": c.get("critic_false_pass", 0),
                    "critic_false_fail": c.get("critic_false_fail", 0),
                    "invented_location": c.get("invented_location", 0)}
    return {"cursor": state.get("cursor", 0), "metrics": out, "proposals": len(state.get("proposals") or [])}


class DirStore:
    """The grader's state on disk (`--state-dir`). shortcut: a fresh directory re-reads the whole feed
    from the start (the counts come out the same; proposals are deduplicated by case id), move it to
    the report bucket if the feed grows past a few minutes' read."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def get(self, key: str) -> bytes | None:
        p = self.root / key
        return p.read_bytes() if p.exists() else None

    def put(self, key: str, data: bytes, content_type: str = "application/json") -> None:
        p = self.root / key
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)


def run_once(base_url: str, k: bytes, store, fetch=feed.fetch) -> dict:
    """Read everything written since the cursor, count it, save the state and the report."""
    raw = store.get(STATE)
    state = json.loads(raw) if raw else {"cursor": 0}
    while True:
        page = fetch(base_url, state["cursor"], k)
        for case in page["cases"]:
            take(state, case)
        if page["cursor"] == state["cursor"] or not page["cases"]:
            break
        state["cursor"] = page["cursor"]
        store.put(STATE, json.dumps(state).encode())  # each page kept: a crash re-reads one page at most
    out = report(state)
    store.put(STATE, json.dumps(state).encode())
    store.put(REPORT, json.dumps(out, indent=2).encode())
    log.info("heartbeat=evals-grader cursor=%s products=%d", state["cursor"], len(out["metrics"]))
    return out
