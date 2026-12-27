"""Guard the step 2 oracle. Run the independent red/green acceptance gate with --strict."""

import sys
from pathlib import Path

import pytest

from valxel_sdlc.knowledge.selector import Selection

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from evals.knowledge import reach


def sample():
    case = next(c for c in reach.cases() if c.name == "one-part")
    row = {"kind": "rule", "id": reach.RULE, "full": True}
    return case, Selection(text="BR-CLN-1: Refunds\nEvidence for BR-CLN-1.", shown=[row])


def test_grader_checks_detail_in_both_trace_and_prompt():
    case, result = sample()
    assert reach.grade(case, result)["pass"]
    result.text = "BR-CLN-1: Refunds"
    assert not reach.grade(case, result)["pass"]
    result.shown[0]["full"] = False
    assert reach.grade(case, result)["wrong_detail"] == [reach.RULE]
    case.titles, case.full = case.full, ()
    assert reach.grade(case, result)["pass"]
    result.text += "\nEvidence for BR-CLN-1."
    assert not reach.grade(case, result)["pass"]


@pytest.mark.parametrize("fault", ["footer", "missing", "extra", "duplicate", "budget", "hold", "wrong_kind"])
def test_a_good_score_cannot_hide_wrong_context(fault):
    case, result = sample()
    if fault == "footer":
        result.text += "\nLeft out: BR-CLN-3: Renewals"
    elif fault == "missing":
        result.shown.clear()
    elif fault == "extra":
        result.shown.append({"kind": "rule", "id": reach.CALLER, "full": True})
    elif fault == "duplicate":
        result.shown *= 2
    elif fault == "budget":
        case.budget = len(result.text) - 1
    elif fault == "hold":
        result.unresolved = True
    else:
        result.shown[0]["kind"] = "decision"
    assert not reach.grade(case, result)["pass"]


def test_missing_required_evidence_or_detail_must_stop():
    holds = {case.name: case for case in reach.cases() if case.hold}
    assert set(holds) == {"oversized-body", "unreadable", "unknown-owner", "ambiguous-part"}
    for case in holds.values():
        assert not reach.grade(case, Selection())["pass"]
        assert reach.grade(case, Selection(unresolved=True))["pass"]


def test_real_selector_and_independent_cases():
    cases = list(reach.cases())
    assert {c.role for c in cases} == {"architect", "coder", "reviewer", "planner", "ops", "discovery", "spec"}
    assert len({c.name for c in cases}) == len(cases)
    for case in cases:
        assert not set(case.full).intersection(case.titles)
    rows = reach.report()
    assert set(rows) == {c.name for c in cases}
    assert rows["architecture"]["pass"]
    assert not rows["billing"]["missing"]
    assert not rows["missing-implements"]["missing"]


def test_strict_exit_status(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["reach", "--strict"])
    monkeypatch.setattr(reach, "report", lambda: {"first": {"pass": True}, "second": {"pass": False}})
    assert reach.main() == 1
    monkeypatch.setattr(reach, "report", lambda: {"first": {"pass": True}})
    assert reach.main() == 0
