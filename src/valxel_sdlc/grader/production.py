"""The production grader (ADR 0018, T-202, T-206): after the fact, never in the flow.

It reads the tool's feed (grader.feed) with its own cursor and, for each case written, applies rules
that need no model and keeps each product's pair metrics:

  rules           a critic rejection at a heading or id the document doesn't have (an invented
                  reason); a phase that escalated; people overturning the critic either way
  pair metrics    per product and phase: cases, first-time approvals, escalations, the critic
                  passing what people sent back (a false pass) or blocking what they approved
  proposed cases  overturns, invented reasons and probe misses, for a person to accept into the cases
                  (T-207), each with the grader's guess at its cause, which the person settles
  causes          failures grouped by cause (lessons.CAUSES) per product and phase, in the report:
                  only `prompt` ones become lessons; the rest need a fix in the tool (a tracker item)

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
# The grader's guess at a failure's cause from what its rules saw. The critic and the checks are the
# grader of the writer's work, so their misses are `grader`; an escalation is the flow's (`control`).
# A person curating the case settles it; `prompt`, `context`, `tool` and `model` take a person's reading.
CAUSE_OF = {"invented_location": "grader", "critic_false_pass": "grader", "critic_false_fail": "grader",
            "probe_miss": "grader", "escalated": "control"}
# A triage's failures are the triage agent's, not a check's: the cause is left to the person, except a
# missed action with neither a root-cause analysis nor the requests' traces to go on (`context`).
TRIAGE_FAILURES = ("wrong_first_action", "needless_action", "missed_action", "unverified_target")


def rules(case: dict) -> list[str]:
    """What this case shows, one word each: invented_location, escalated, critic_false_pass,
    critic_false_fail; for a triage, triage_rules."""
    if case.get("phase") == "triage":
        return triage_rules(case)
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


def triage_rules(case: dict) -> list[str]:
    """A triage against what fixed its incident, once it closed (the label): wrong_first_action (its
    first flag off or rollback wasn't one that fixed it), needless_action (it proposed one when it
    recovered without any), missed_action (it proposed none when one fixed it); and unverified_target
    (it named a target it wasn't shown), from the start. Nothing on an incident that didn't recover:
    nothing says what the right action was."""
    from ..evals import triage_score
    from ..ops.incident import parse_actions
    from ..ops.remediation import mitigations

    out = ["unverified_target"] if (case.get("ctx") or {}).get("unverified") else []
    label = case.get("label") or {}
    passed, wrong = triage_score(case.get("output") or "", label, (case.get("ctx") or {}).get("component", ""))
    if passed is False:
        if wrong:
            out.append("needless_action" if not label.get("mitigations") else "wrong_first_action")
        elif not mitigations(parse_actions(case.get("output") or "")):
            out.append("missed_action")
    return out


def take(state: dict, case: dict) -> None:
    """Count one written case into the state. A case is written again when it's labelled: only its
    latest version counts (state['seen'] keeps what each id added)."""
    key = _key(case)
    found = rules(case)
    if case.get("phase") == "triage":  # what fixed the incident labels it, not a person's approval
        from ..evals import triage_score

        right = triage_score(case.get("output") or "", case.get("label") or {},
                             (case.get("ctx") or {}).get("component", ""))[0]
        kind = (case.get("label") or {}).get("kind", "")  # what broke, tagged at the postmortem
        mine = {"labelled": right is not None, "right_first": right is True, **{f: True for f in found},
                **({f"kind:{kind}": right is not None, f"kind:{kind}:right": right is True} if kind else {})}
    else:
        labelled = people_approved_of(case)
        mine = {"labelled": labelled is not None, "first_time": labelled is True, **{f: True for f in found}}
    before = state.setdefault("seen", {}).get(case["id"], {})
    counts = state.setdefault("metrics", {}).setdefault(key, {})
    for name in set(before) | set(mine):
        counts[name] = counts.get(name, 0) - int(bool(before.get(name))) + int(bool(mine.get(name)))
    counts["cases"] = counts.get("cases", 0) + (0 if before else 1)
    state["seen"][case["id"]] = mine
    if {"invented_location", "critic_false_pass", "critic_false_fail", *TRIAGE_FAILURES} & set(found):
        _propose(state, case, [f for f in found if f != "escalated"])
    cur = case.get("curation") or {}
    for p in state.get("proposals") or []:  # a person's ruling, once it comes back through the feed
        if p["case_id"] == case["id"] and cur:
            p["cause"] = "" if cur.get("decision") == "reject" else (cur.get("cause") or p.get("cause", ""))
            p["curated"] = True


def _key(case: dict) -> str:
    """product/phase, and @canary for a feature that pinned its product's governance canary (ADR 0018):
    the report shows the two side by side, so a person sees the change's effect before everyone moves."""
    canary = (case.get("ctx") or {}).get("governance_variant") == "canary"
    return f"{case.get('product_id')}/{case.get('phase')}" + ("@canary" if canary else "")


def _propose(state: dict, case: dict, why: list[str]) -> None:
    props = state.setdefault("proposals", [])
    if all(p["case_id"] != case["id"] for p in props) and len(props) < MAX_PROPOSALS:
        props.append({"case_id": case["id"], "product_id": case.get("product_id"), "phase": case.get("phase"),
                      "why": why, "cause": next((CAUSE_OF[w] for w in why if w in CAUSE_OF), "") or _blind(case, why)})


def _blind(case: dict, why: list[str]) -> str:
    """`context` for a triage that missed the action with nothing but alerts and logs to go on."""
    inc = (case.get("ctx") or {}).get("incident") or {}
    done = (inc.get("analysis") or {}).get("status") == "completed"
    return "context" if why == ["missed_action"] and not done and not inc.get("traced") else ""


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
    if (services is None or case["id"] in done or case.get("phase") == "triage"  # no critic there to probe
            or not sample(case["id"], percent) or people_approved_of(case) is None):
        return
    c, key = EvalCase.from_dict(case), _key(case)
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
    if t is not None and not t["caught"]:
        _propose(state, case, ["probe_miss"])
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
    out: dict[str, float] = {}
    for key, c in (state.get("probes") or {}).items():
        n, k = c.get("planted", 0), c.get("caught", 0)
        if n and bounds(k, n)[1] < floor:
            plain = key.removesuffix("@canary")  # the tool adds scrutiny per product and phase: either share
            out[plain] = min(out.get(plain, 1.0), round(k / n, 4))
    return out


def people_approved_of(case: dict) -> bool | None:
    from ..eval_case import EvalCase

    return people_approved(EvalCase.from_dict(case))


def report(state: dict) -> dict:
    """Each product and phase's pair metrics as rates, and the proposals waiting."""
    out = {}
    for key, c in sorted((state.get("metrics") or {}).items()):
        n, labelled = c.get("cases", 0), c.get("labelled", 0)
        if key.split("@")[0].endswith("/triage"):  # right first time against what fixed the incident
            out[key] = {"cases": n, "labelled": labelled,
                        "right_first_rate": round(c.get("right_first", 0) / labelled, 4) if labelled else None,
                        **{f: c.get(f, 0) for f in TRIAGE_FAILURES},
                        # right first time per kind of failure: a kind triage handles badly shows here
                        "by_kind": {k[5:]: {"cases": v, "right_first_rate": round(c.get(f"{k}:right", 0) / v, 4)}
                                    for k, v in sorted(c.items()) if k.startswith("kind:") and k.count(":") == 1 and v}}
            continue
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
            "below_floor": state.get("below_floor") or {}, "proposals": len(state.get("proposals") or []),
            "causes": causes(state)}


def causes(state: dict) -> dict[str, dict]:
    """Failures grouped by cause: {cause: {"cases": n, "settled": n people ruled on, "where": {product/phase: n}}}.
    A rejected case isn't a failure; a case with no cause yet is under ''."""
    out: dict[str, dict] = {}
    for p in state.get("proposals") or []:
        if p.get("curated") and not p.get("cause"):
            continue  # rejected
        g = out.setdefault(p.get("cause") or "", {"cases": 0, "settled": 0, "where": {}})
        g["cases"] += 1
        g["settled"] += int(bool(p.get("curated")))
        key = f"{p.get('product_id')}/{p.get('phase')}"
        g["where"][key] = g["where"].get(key, 0) + 1
    return dict(sorted(out.items()))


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
