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


def sample(case_id: str, percent: float) -> bool:
    """A stable share of cases: the same case is in or out on every read."""
    import hashlib

    return int(hashlib.sha256(f"probe:{case_id}".encode()).hexdigest(), 16) % 10000 < percent * 100


def probe_case(state: dict, case: dict, services, budget: dict, percent: float, probe=None, judge=None) -> None:
    """For a sampled case people decided: the sampled judge (does the critic agree with them?) and, for
    an approved document, a critic probe with a planted defect and one on the document as it is. Each
    model call counts against today's budget; a case is probed once."""
    from ..eval_case import EvalCase
    from . import probes

    probe, judge = probe or probes.probe, judge or probes.judge
    done = state.setdefault("probed", [])
    if services is None or case["id"] in done or not sample(case["id"], percent) or people_approved_of(case) is None:
        return
    c, key = EvalCase.from_dict(case), f"{case.get('product_id')}/{case.get('phase')}"
    counts = state.setdefault("probes", {}).setdefault(key, {})
    defects = probes.defects(c.phase)
    calls = 1 + (2 if people_approved_of(case) and defects else 0)
    if budget["left"] < calls:
        return
    budget["left"] -= calls
    done.append(case["id"])
    j = judge(services, c)
    if j is not None:
        counts["judged"] = counts.get("judged", 0) + 1
        counts["agreed"] = counts.get("agreed", 0) + int(j["critic_agrees"])
    if calls == 1:
        return
    import hashlib

    d = defects[int(hashlib.sha256(case["id"].encode()).hexdigest(), 16) % len(defects)]  # the same on every read
    t = probe(services, c, d)
    if t is not None:
        counts["planted"] = counts.get("planted", 0) + 1
        counts["caught"] = counts.get("caught", 0) + int(t["caught"])
        counts["located"] = counts.get("located", 0) + int(t["located"])
        counts["invented"] = counts.get("invented", 0) + int(t["invented_location"])
    v = probe(services, c, None)
    counts["valid"] = counts.get("valid", 0) + 1
    counts["rejected"] = counts.get("rejected", 0) + int(v["rejected"])


def below_floor(state: dict, floor: float | None) -> dict[str, float]:
    """{product/phase: recall} where the critic's recall on planted defects is below the floor, with
    enough probes that the gap isn't chance (its upper bound is under the floor)."""
    from .tiers import bounds

    if floor is None:
        return {}
    out = {}
    for key, c in (state.get("probes") or {}).items():
        n, k = c.get("planted", 0), c.get("caught", 0)
        if n and bounds(k, n)[1] < floor:
            out[key] = round(k / n, 4)
    return out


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
    critic = {}
    for key, c in sorted((state.get("probes") or {}).items()):
        critic[key] = {"judged": c.get("judged", 0),
                       "agreement": round(c["agreed"] / c["judged"], 4) if c.get("judged") else None,
                       "planted": c.get("planted", 0),
                       "recall": round(c["caught"] / c["planted"], 4) if c.get("planted") else None,
                       "location_accuracy": round(c["located"] / c["caught"], 4) if c.get("caught") else None,
                       "false_rejection_rate": round(c["rejected"] / c["valid"], 4) if c.get("valid") else None,
                       "invented_location": c.get("invented", 0)}
    return {"cursor": state.get("cursor", 0), "metrics": out, "critic": critic,
            "below_floor": state.get("below_floor") or {}, "proposals": len(state.get("proposals") or [])}


CASES = "grader/cases.json"
NOTES = "grader/notes.json"


class Notes:
    """The grader's own notes (drift's anchor and runs), as the tool keeps its in the cluster's notes."""

    def __init__(self, store) -> None:
        self.store = store
        raw = store.get(NOTES)
        self.data = json.loads(raw) if raw else {}

    def get(self, key: str):
        return self.data.get(key)

    def put(self, key: str, value) -> None:
        self.data[key] = value
        self.store.put(NOTES, json.dumps(self.data, default=str).encode())


def cached_store(store):
    """The cases the grader has read, as an eval store: drift and replays run on them, not on the tool's
    database. shortcut: one JSON file of every case; move it to the bucket with the state when it grows."""
    from .. import evals
    from ..eval_case import EvalCase

    out = evals.InMemoryEvalStore()
    raw = store.get(CASES)
    for d in (json.loads(raw) if raw else {}).values():
        out.capture(EvalCase.from_dict(d))
    return out


def do_requests(base_url: str, k: bytes, store, services, *, get=None, post=None, drift_run=None,
                replay=None, governance=None) -> int:
    """Fetch what the tool asks, do it here, post each result. Returns how many were done."""
    from .. import drift

    get, post = get or feed.requests, post or feed.result
    reqs = get(base_url, k)
    if not reqs or services is None:
        return 0
    from dataclasses import replace as dc_replace

    svc = dc_replace(services, evals=cached_store(store))
    notes = Notes(store)
    done = 0
    for r in reqs:
        if r["kind"] == "safe_mode":
            res = (replay or drift.replay_scoped)(svc, notes, r["product_id"], r.get("phases") or None)
            post(base_url, r["id"], {"normal": res.get("normal"), "says": res.get("says", "")}, k)
        elif r["kind"] == "governance" and governance is not None:
            post(base_url, r["id"], governance(svc, r), k)
        else:
            continue
        done += 1
    (drift_run or drift.run)(svc, notes)  # weekly: drift.run decides when it's due; keeps the anchor
    return done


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


def run_once(base_url: str, k: bytes, store, fetch=feed.fetch, send=feed.propose, *, services=None,
             percent: float = 5.0, calls_per_day: int = 60, floor: float | None = None,
             send_floors=feed.floors, probe=None, judge=None, today: str = "") -> dict:
    """Read everything written since the cursor, count it, save the state and the report."""
    raw = store.get(STATE)
    state: dict = json.loads(raw) if raw else {"cursor": 0}
    from datetime import UTC, datetime

    day = today or datetime.now(UTC).date().isoformat()
    spent = state.setdefault("calls", {})
    budget = {"left": max(0, calls_per_day - spent.get(day, 0))}
    while True:
        page = fetch(base_url, state["cursor"], k)
        cached = json.loads(store.get(CASES) or b"{}")
        for case in page["cases"]:
            cached[case["id"]] = case
            take(state, case)
            probe_case(state, case, services, budget, percent, probe, judge)
        if page["cursor"] == state["cursor"] or not page["cases"]:
            break
        state["cursor"] = page["cursor"]
        store.put(CASES, json.dumps(cached).encode())
        store.put(STATE, json.dumps(state).encode())  # each page kept: a crash re-reads one page at most
    sent = set(state.setdefault("sent", []))
    new = [p for p in state.get("proposals") or [] if p["case_id"] not in sent]
    for i in range(0, len(new), 100):  # the tool takes 100 at a time
        send(base_url, new[i:i + 100], k)
        state["sent"] = sorted(sent | {p["case_id"] for p in new[:i + 100]})
    spent.clear()
    spent[day] = calls_per_day - budget["left"]
    state["below_floor"] = below_floor(state, floor)
    send_floors(base_url, state["below_floor"], k)
    out = report(state)
    store.put(STATE, json.dumps(state).encode())
    store.put(REPORT, json.dumps(out, indent=2).encode())
    log.info("heartbeat=evals-grader cursor=%s products=%d", state["cursor"], len(out["metrics"]))
    return out
