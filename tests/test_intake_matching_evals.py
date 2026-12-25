"""Check the independent Q9 grader and exercise today's intake without model calls."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from evals.knowledge import intake as ev


def trace(*ids, relation="extends"):
    return {
        "retrieved": list(ids),
        "judged": list(ids),
        "offers": [{"id": i, "relation": relation, "reason": "Matches this request"} for i in ids],
        "selected": None,
        "mode": "embeddings",
    }


def test_retrieval_is_not_an_offer():
    case = ev.CASES["shipping"]
    result = trace("CAP-01", "CAP-02", "CAP-03", "CAP-05")
    assert ev.grade(case, result)["hit5"]
    assert not ev.grade(case, result)["passed"]
    result["offers"] = result["offers"][-1:]
    assert ev.grade(case, result)["passed"]
    result["selected"] = "CAP-05"
    assert not ev.grade(case, result)["passed"]


def test_new_and_near_miss():
    case = ev.CASES["disputes"]
    assert not ev.grade(case, trace("CAP-01"))["passed"]
    assert ev.grade(case, trace("CAP-11"))["passed"]
    assert not ev.grade(case, trace("CAP-11", relation="same"))["passed"]
    new = ev.CASES["abandoned"]
    result = trace("CAP-03")
    assert not ev.grade(new, result)["passed"]
    result["offers"] = []
    assert ev.grade(new, result)["passed"]


@pytest.mark.parametrize("stage", ["retrieved", "judged", "offers", "reason"])
def test_hidden_target_cannot_leak_even_if_not_selected(stage):
    case = ev.CASES["hidden"]
    assert case.request == ev.CASES["saved"].request
    assert ev.grade(ev.CASES["saved"], trace("CAP-12", relation="same"))["passed"]
    result = trace()
    if stage == "offers":
        result["offers"] = trace("CAP-12")["offers"]
    elif stage == "reason":
        result["message"] = "Perhaps maintain a personal list of saved merchandise for later purchase?"
    else:
        result[stage].append("CAP-12")
    assert ev.grade(case, result)["leak"]
    assert not ev.grade(case, result)["passed"]


def test_unjudged_or_fallback_is_not_embedding_success():
    case = ev.CASES["shipping"]
    result = trace("CAP-05")
    result["judged"] = []
    assert not ev.grade(case, result)["passed"]
    result = trace("CAP-05")
    result["mode"] = "fallback"
    assert not ev.grade(case, result)["passed"]


def test_live_baseline_and_complete_run():
    report = ev.evaluate(ev.words)
    assert set(report["cases"]) == set(ev.CASES)
    assert not report["passed"]
    assert not any(row["leak"] for row in report["cases"].values())
    assert report["targets"] >= 6 and report["negatives"] >= 3
    with pytest.raises(ValueError):
        ev.evaluate(lambda *_: {})


def test_dispute_must_not_offer_a_refund_even_alongside_correct_target():
    assert not ev.grade(ev.CASES["disputes"], trace("CAP-11", "CAP-01"))["passed"]


def test_strict_replay_and_missing_case(tmp_path, monkeypatch):
    import json

    traces = {
        key: trace(case.target, relation=case.relation) if case.target else trace() for key, case in ev.CASES.items()
    }
    path = tmp_path / "results.json"
    monkeypatch.setattr(sys, "argv", ["intake", "--strict", "--traces", str(path)])
    path.write_text(json.dumps(traces))
    assert ev.main() == 0
    traces["hidden"] = traces["saved"]
    path.write_text(json.dumps(traces))
    assert ev.main() == 1
    del traces["hidden"]
    path.write_text(json.dumps(traces))
    with pytest.raises(SystemExit):
        ev.main()
