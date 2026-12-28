"""Test the Step 8 grader independently of whether the selector supports aliases yet."""

import sys
from pathlib import Path

import pytest

from valxel_sdlc.knowledge.selector import Selection

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from evals.knowledge import aliases as a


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


def test_alias_cannot_make_another_components_rule_mandatory():
    other = {"id": "BR-OPS-1", "owner": "shop/stock", "repos": ["shop/stock"], "status": "in_force",
             "statement": "Inspect goods", "why": "Evidence " * 2000}
    own = {"id": "BR-PAY-1", "owner": "shop/pay", "repos": ["shop/pay"], "status": "in_force",
           "statement": "Verify payment", "why": "Prevent duplicates"}
    term = {"term": "Restock", "meaning": "Replenish inventory", "aliases": ["take goods back"],
            "records": [other["id"]]}
    pack = {"architecture": {"rules": [own, other], "terms": [term]}}
    task = {"title": "Let the depot take goods back", "repos": ["shop/pay"], "changing": []}
    selected = a.knowledge.select(pack, task, "coder", a.FIXED)
    assert not selected.unresolved and len(selected.text) <= a.FIXED
    assert any(r["id"] == own["id"] and r["full"] for r in selected.shown)
    assert not any(r["id"] == other["id"] and r["full"] for r in selected.shown)
