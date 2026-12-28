"""Test the Step 8 grader independently of whether the selector supports aliases yet."""

import pytest

from evals.knowledge import aliases as a
from valxel_sdlc.knowledge.selector import Selection


def result(*ids):
    return Selection(shown=[{"kind": "capability", "id": i, "full": True} for i in ids],
                     left_out=[{"kind": "capability", "id": i} for i in a.TARGETS if i not in ids])


def test_wrong_sense_fails_even_with_right_answer():
    assert a.grade(result(a.CARD), a.CARD)["pass"]
    assert not a.grade(result(a.CARD, a.STOCK), a.CARD)["pass"]
    assert not a.grade(result(), a.CARD)["pass"]
    assert not a.grade(result(a.CARD), None)["pass"]


def test_negative_needs_a_real_choice_and_a_resolved_budget():
    assert a.grade(result(), None)["pass"]
    assert not a.grade(Selection(), None)["pass"]
    s = result(a.CARD)
    s.unresolved = True
    assert not a.grade(s, a.CARD)["pass"]
    s.unresolved = False
    s.text = "x" * (a.FIXED + 1)
    assert not a.grade(s, a.CARD)["pass"]


def test_both_roles_before_repo_selection(monkeypatch):
    calls = []

    def select(pack, task, role, budget):
        assert task["repos"] == task["changing"] == []
        assert budget == 12000
        calls.append((role, task["title"]))
        return result()

    monkeypatch.setattr(a.knowledge, "select", select)
    rows = a.measure([("card", "one"), ("stock", "two"), ("neither", "three")])
    assert len(rows) == 6
    assert set(calls) == {(r, t) for r in ("spec", "discovery") for t in ("one", "two", "three")}
    assert sum(row["pass"] for row in rows) == 2


@pytest.mark.parametrize("data", [[], [["card", "one"]], [["card", " "], ["stock", "two"], ["neither", "three"]],
                                  [["card", "one"], ["stock", "ONE"], ["neither", "three"]]])
def test_incomplete_or_repeated_blind_requests_cannot_pass(data):
    with pytest.raises(ValueError):
        a.validate(data)


def test_direct_ids_reach_both_roles_and_distractors_overflow():
    rows = a.measure([("card", a.CARD), ("stock", a.STOCK)])
    assert len(rows) == 4 and all(row["pass"] for row in rows)


def test_stale_reference_cannot_become_a_capability():
    assert not a.grade(result(a.STALE), None)["pass"]


def test_blind_inputs_exclude_the_reference_set():
    with pytest.raises(ValueError, match="built-in"):
        a.validate([list(pair) for pair in a.PROBES])
