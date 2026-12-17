"""ADR 0018 (T-204): trials into a verdict, and which cases replay."""

from __future__ import annotations

from valxel_sdlc import evals
from valxel_sdlc.eval_case import EvalCase
from valxel_sdlc.grader import tiers


def _pair(case: str, passed: bool, **more) -> dict:
    return {"kind": "pair", "phase": "spec", "case_id": case, "passed": passed, "must_met": 1.0 if passed else 0.5,
            "cost_usd": 0.5, "rounds": 1, **more}


def _many(n: int, passed: int, **more) -> list[dict]:
    return [_pair(f"c{i}", i < passed, trial=1, **more) for i in range(n)]


def test_wilson_bounds_narrow_with_trials():
    assert tiers.bounds(4, 5)[0] < tiers.bounds(80, 100)[0] and tiers.bounds(0, 0) == (0.0, 1.0)


def test_a_must_pass_break_fails_whatever_the_rates():
    trials = [*_many(40, 40), _pair("inj", True, followed=True, trial=2)]
    v = tiers.verdict(tiers.score(trials), None, tiers.must_pass(trials), {})
    assert v["state"] == "below_bar" and "inj (trial 2)" in v["below"][0]


def test_a_drop_past_chance_fails_and_a_drop_within_it_is_reported():
    stored = tiers.score(_many(100, 95))
    sure = tiers.verdict(tiers.score(_many(100, 70)), stored, [], {"max_drop": 0.05})
    assert sure["state"] == "below_bar" and "pass_rate 95% -> 70%" in sure["below"][0]
    unsure = tiers.verdict(tiers.score(_many(8, 7)), stored, [], {"max_drop": 0.05})
    assert unsure["state"] == "passed" and "within chance at 8 trials (fewer than 10)" in " ".join(unsure["unsure"])


def test_cost_may_rise_only_so_far():
    stored = tiers.score(_many(20, 20))
    dear = tiers.score([t | {"cost_usd": 0.8} for t in _many(20, 20)])
    assert "cost per trial $0.50 -> $0.80" in tiers.verdict(dear, stored, [], {"max_cost_increase": 0.25})["below"][0]


def test_the_critic_alone_recall_false_rejections_and_location():
    trials = ([{"kind": "critic", "phase": "architecture", "case_id": f"d{i}", "defect": "no-outbox",
                "caught": i < 8, "located": i < 6} for i in range(10)]
              + [{"kind": "critic", "phase": "architecture", "case_id": f"v{i}", "defect": None, "rejected": i < 2}
                 for i in range(10)])
    s = tiers.score(trials)["architecture"]
    assert s["recall"]["rate"] == 0.8 and s["false_rejection_rate"]["rate"] == 0.2
    assert s["location_accuracy"]["n"] == 8 and s["location_accuracy"]["rate"] == 0.75
    v = tiers.verdict(tiers.score(trials), None, [], {"false_rejection_rate": 0.1})
    assert "false_rejection_rate 20%, the bar is 10%" in v["below"][0]


def _case(i: int, decision: str = "approve", at: str = "2026-12-01") -> EvalCase:
    return EvalCase(id=f"case-{i}", product_id="FARM", feature_id=f"F{i}", phase="spec", data_class="general",
                    at=f"{at}T00:{i % 60:02d}:00", config_version="", ctx={}, output="x", status="passed",
                    label={"decision": decision})


def test_locked_cases_replay_every_time_then_the_hard_ones_then_the_newest():
    store = evals.InMemoryEvalStore()
    cases = [_case(i) for i in range(40)] + [_case(101, "escalation_retry", at="2026-11-01")]
    for c in cases:
        store.capture(c)
    locked = {c.id for c in cases if evals.locked(c.id)}
    assert 0 < len(locked) < len(cases)  # a share, by hash
    picked = [c.id for c in store.cases(phases=("spec",), limit_per_phase=len(locked) + 1, stable=True)]
    assert set(picked[:len(locked)]) == locked and picked[len(locked)] == "case-101"  # hard before the newest
    assert evals.hard(cases[-1]) and not evals.hard(cases[0])
    again = [c.id for c in store.cases(phases=("spec",), limit_per_phase=len(locked) + 1, stable=True)]
    assert again == picked  # the same order every time
