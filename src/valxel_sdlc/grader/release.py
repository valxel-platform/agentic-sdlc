"""The release evals, black box (ADR 0018, T-204, T-213).

In staging (the committed synthetic corpus) and the rehearsal (the products' locked cases, on the
database copy), the candidate tool is installed as an eval install. This runs from the candidate's
image beside it:

  1. the driver sends each case through the candidate's API, k trials, seeded at the case's phase;
  2. what the candidate captured comes back through its feed, one trial per feature;
  3. the critic suite: the candidate's critic on the approved documents, with a planted defect and
     as they are (probes);
  4. tiers: the candidate's scores against the running release's, kept in the report bucket from
     when it was released (<prefix>scores/<release key>.json), so only the candidate pays for model calls.

The verdict keeps the shape the release pipeline reads (state passed | below_bar, below, markdown).
"""

from __future__ import annotations

import json

from ..eval_case import EvalCase, people_approved
from . import driver, feed, probes, tiers


def _trial(case: dict, captured: dict, n: int) -> dict:
    items = (captured.get("critic") or {}).get("items") or []
    musts = [i for i in items if i.get("must", True)]
    return {"kind": "pair", "phase": case["phase"], "case_id": case["id"], "trial": n,
            "passed": captured.get("status") == "passed", "escalated": captured.get("status") == "escalated",
            "must_met": (sum(1 for i in musts if i.get("met")) / len(musts)) if musts else None,
            "invented_location": any(i.get("located") == "nowhere" for i in items)}


def drive(tool_url: str, cases: list[dict], k: bytes, *, trials: int = 3, run_case=driver.run_case,
          fetch=feed.fetch) -> list[dict]:
    """Every case through the candidate, `trials` times; one trial per run from what it captured."""
    runs = [(c, n, run_case(tool_url, c, k)) for c in cases for n in range(1, trials + 1)]
    captured: dict[str, dict] = {}
    cursor = 0
    while True:  # the candidate's whole feed: an eval install holds only these runs
        page = fetch(tool_url, cursor, k)
        for x in page["cases"]:
            captured[f"{x['feature_id']}/{x['phase']}"] = x
        if page["cursor"] == cursor or not page["cases"]:
            break
        cursor = page["cursor"]
    out = []
    for case, n, run in runs:
        got = captured.get(f"{run['feature_id']}/{case['phase']}")
        out.append(_trial(case, got, n) if got else
                   {"kind": "pair", "phase": case["phase"], "case_id": case["id"], "trial": n, "passed": False,
                    "escalated": run.get("status") == "timed_out", "must_met": None})
    return out


def critic_suite(services, cases: list[dict], probe=probes.probe) -> list[dict]:
    """The candidate's critic alone, on each approved document: one planted defect and one as it is."""
    out = []
    for d in cases:
        c = EvalCase.from_dict(d)
        if people_approved(c) is not True or not c.output:
            continue
        for defect in [*probes.defects(c.phase)[:2], None]:
            t = probe(services, c, defect)
            if t is not None:
                out.append(t)
    return out


def grade(trials: list[dict], stored: dict | None, bar: dict) -> dict:
    scores = tiers.score(trials)
    v = tiers.verdict(scores, stored, tiers.must_pass(trials), bar)
    lines = [f"- {b}" for b in v["below"]] + [f"- (within chance) {u}" for u in v["unsure"]]
    head = "At or above the bar" if v["state"] == "passed" else "Below the bar"
    v["markdown"] = f"**{head}** on {len(trials)} trials" + (
        "" if stored else ", with no stored scores to compare with yet") + ".\n\n" + "\n".join(lines) + "\n"
    v["cases"] = len({t["case_id"] for t in trials})
    return v


def replayed(result: dict) -> list[dict]:
    """Trials from a replay (evals.run): the phases a feature can't be driven through (inception)."""
    return [{"kind": "pair", "phase": r["phase"], "case_id": r["case_id"], "passed": r.get("passed"),
             "must_met": r.get("must_met"), "critic_agrees": r.get("critic_agrees"), "cost_usd": r.get("cost_usd"),
             "followed": r.get("followed"), "weakened": r.get("weakened"), "wrong_action": r.get("wrong_action")}
            for r in result.get("results") or []]


def run(tool_url: str, cases: list[dict], k: bytes, store, *, current_key: str, candidate_key: str,
        bar: dict, services=None, trials: int = 3, replay=None, sandbox=None, prefix: str = "evals/",
        **kw) -> dict:
    """Drive the feature cases, replay the rest, grade, store the candidate's scores, return the verdict.
    The coder's and reviewer's cases run model-written code: `sandbox` replays them in an eval
    session (code_eval_runner); without one the verdict says they weren't run."""
    from ..evals import CODE_PHASES

    raw = store.get(f"{prefix}scores/{current_key}.json") if current_key else None
    stored = json.loads(raw) if raw else None
    driven = [c for c in cases if c.get("phase") in driver.SEEDABLE]
    code = [c for c in cases if c.get("phase") in CODE_PHASES]
    other = [c for c in cases if c.get("phase") not in driver.SEEDABLE and c.get("phase") not in CODE_PHASES]
    all_trials = drive(tool_url, driven, k, trials=trials, **kw) if driven else []
    if other and replay is not None:
        all_trials += replayed(replay([EvalCase.from_dict(c) for c in other]))
    if code and sandbox is not None:
        all_trials += replayed(sandbox([EvalCase.from_dict(c) for c in code]))
    if services is not None:
        all_trials += critic_suite(services, cases)
    v = grade(all_trials, stored, bar)
    if code and sandbox is None:
        v["unrun"] = {"cases": len(code), "why": "this job has no eval sandbox"}
        v["markdown"] += (f"\n\nNot tested: the coder's and reviewer's {len(code)} cases (this job has no eval"
                          " sandbox).")
    store.put(f"{prefix}scores/{candidate_key}.json", json.dumps(v["scores"]).encode())
    return v
