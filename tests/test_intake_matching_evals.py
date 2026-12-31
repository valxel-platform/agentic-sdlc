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
        key: trace(case.target, relation=case.relation) if case.target else dict(trace("CAP-03"), offers=[])
        for key, case in ev.CASES.items()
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


def test_wrong_offers_count_even_with_target_present():
    def run(request, visible):
        if request == ev.CASES["invoice"].request:
            return trace("CAP-06", "CAP-03", "CAP-04", "CAP-08", "CAP-10", relation="same")
        if request == ev.CASES["shipping"].request:
            return trace("CAP-03", "CAP-04", "CAP-05")
        if request == ev.CASES["analytics"].request:
            return trace("CAP-02")
        return trace()

    report = ev.evaluate(run)
    for name in ("shipping", "invoice"):
        row = report["cases"][name]
        assert row["hit3"] and not row["passed"] and row["false_offer"]
    assert report["false_offers"] == 7
    assert report["cases_with_false_offers"] == 3


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {},
        {"id": "CAP-05", "reason": "ok"},
        {"relation": "extends", "reason": "ok"},
        {"id": [], "relation": "same", "reason": "ok"},
        {"id": "CAP-05", "relation": "extends", "reason": "  "},
    ],
)
def test_malformed_offer_fails_only_its_case(bad):
    def run(request, visible):
        if request == ev.CASES["shipping"].request:
            result = trace("CAP-05")
            result["offers"].append(bad)
            return result
        return trace("CAP-06", relation="same")

    report = ev.evaluate(run)
    assert not report["cases"]["shipping"]["passed"]
    assert report["cases"]["shipping"]["malformed"]
    assert report["cases"]["invoice"]["passed"]
    assert len(report["cases"]) == len(ev.CASES)


def test_no_retrieval_cannot_prove_a_request_is_new():
    assert not ev.grade(ev.CASES["abandoned"], trace())["passed"]


def names_trace(case):
    ids = [key for pid, key, _ in ev.CATALOG if pid in case.visible]
    offers = trace(case.target, relation=case.relation)["offers"] if case.target else []
    return dict(trace(), mode="names", retrieved=ids, judged=ids[::-1], offers=offers)


def test_names_requires_explicit_mode_and_has_no_recall_at_five(tmp_path, monkeypatch, capsys):
    import json

    traces = {key: names_trace(c) for key, c in ev.CASES.items()}
    path = tmp_path / "names.json"
    path.write_text(json.dumps(traces))
    monkeypatch.setattr(sys, "argv", ["intake", "--strict", "--traces", str(path)])
    assert ev.main() == 1
    capsys.readouterr()
    monkeypatch.setattr(sys, "argv", [*sys.argv, "--mode", "names"])
    assert ev.main() == 0
    report = json.loads(capsys.readouterr().out)
    assert report["retrieved_at_5"] is None
    assert all(group["retrieved_at_5"] is None for group in report["by_scope"].values())
    assert report["fully_covered"] == len(ev.CASES)
    assert report["correct_offers_at_3"] == report["targets"]
    assert report["cases"]["saved"]["eligible"] == 12
    assert report["cases"]["hidden"]["eligible"] == 11
    traces["hidden"]["mode"] = "words"
    path.write_text(json.dumps(traces))
    assert ev.main() == 1


@pytest.mark.parametrize("stage", ["retrieved", "judged"])
@pytest.mark.parametrize("change", ["omit", "repeat", "hidden"])
def test_names_requires_each_visible_id_once_even_for_new_requests(stage, change):
    case = ev.CASES["hidden"]
    result = names_trace(case)
    ids = result[stage]
    if change == "omit":
        ids.pop()
    else:
        ids.append(ids[0] if change == "repeat" else "CAP-12")
    row = ev.grade(case, result, mode="names")
    assert not row["passed"] and not row["covered"]
    assert row["leak"] == (change == "hidden")


@pytest.mark.parametrize("bad", ["relation", "extra", "selection", "message"])
def test_names_keeps_offer_and_visibility_checks(bad):
    case = ev.CASES["disputes"]
    result = names_trace(case)
    if bad == "relation":
        result["offers"][0]["relation"] = "same"
    elif bad == "extra":
        result["offers"].extend(trace("CAP-01")["offers"])
    elif bad == "selection":
        result["selected"] = case.target
    else:
        result["message"] = "CAP-12"
    assert not ev.grade(case, result, mode="names")["passed"]


def test_names_reports_truncation_even_when_all_sent_names_are_judged(monkeypatch):
    case = ev.CASES["hidden"]
    monkeypatch.setattr(ev, "CATALOG", [("store", f"ITEM-{i}", "Example") for i in range(201)])
    result = names_trace(case)
    result["retrieved"] = result["judged"] = result["retrieved"][:200]
    row = ev.grade(case, result, mode="names")
    assert row["omitted"] == 1 and not row["passed"]


def test_names_needs_recorded_traces(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["intake", "--mode", "names"])
    with pytest.raises(SystemExit) as err:
        ev.main()
    assert err.value.code == 2


def test_names_distinguishes_right_id_from_right_relation():
    def run(request, visible):
        case = next(c for c in ev.CASES.values() if c.request == request and c.visible == visible)
        result = names_trace(case)
        if case == ev.CASES["disputes"]:
            result["offers"][0]["relation"] = "same"
        return result

    report = ev.evaluate(run, mode="names")
    assert report["offered_at_3"] == report["targets"]
    assert report["correct_offers_at_3"] == report["targets"] - 1
    assert not report["passed"]


def test_embeddings_do_not_report_full_catalog_metrics():
    report = ev.evaluate(lambda *_: trace("CAP-01", "CAP-02", "CAP-03", "CAP-04", "CAP-05"))
    assert report["fully_covered"] is None
    assert report["retrieved_at_5"] > 0
    assert all(row[field] is None for row in report["cases"].values()
               for field in ("covered", "omitted", "unjudged"))


def test_live_capture_uses_only_fixture_and_preserves_actual_decision(monkeypatch):
    from types import SimpleNamespace

    class Agent:
        def __init__(self, services, sees):
            self.services, self.sees = services, sees

        def recheck(self, session):
            assert not self.sees("private") and "private" not in session.lanes
            assert self.services.catalog.lookup("private") == []
            assert self.services.catalog.lookup("store")
            assert session.draft.problem == ev.CASES["hidden"].request
            d = session.draft
            d.match = {"mode": "words", "retrieved": ["CAP-01"], "judged": []}
            d.similar = [{"id": "CAP-02"}, *trace("CAP-01")["offers"]]
            d.enhances = {"id": "CAP-01"}
            return "CAP-12"

    monkeypatch.setattr(ev, "IntakeAgent", Agent)
    svc = SimpleNamespace(settings=SimpleNamespace(mode="live"), gateway=object())
    case = ev.CASES["hidden"]
    row = ev.capture(svc, case.request, case.visible)
    assert row["mode"] == "words" and row["judged"] == []
    assert row["selected"] == {"id": "CAP-01"}
    assert row["offers"] == trace("CAP-01")["offers"]
    assert ev.grade(case, row)["leak"]


def test_live_and_replay_are_exclusive(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["intake", "--live", "--traces", "unused.json"])
    with pytest.raises(SystemExit) as err:
        ev.main()
    assert err.value.code == 2
