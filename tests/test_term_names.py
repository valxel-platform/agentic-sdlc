"""A term keeps the other names people use for it, and the records it is about (ADR 0021, section 6)."""

import pytest
import yaml
from test_business_rules import GOV, ONE, at, made, pack, rule, start  # noqa: F401 - made is a fixture

from evals.knowledge import aliases
from valxel_sdlc.duplicates import find_similar, spoken
from valxel_sdlc.knowledge import rules, select

REFUND = {"term": "Refund", "meaning": "Money returned to the card that paid", "aliases": ["money back", "return"],
          "records": ["BR-CLN-1"]}
RESTOCK = {"term": "Restock", "meaning": "Goods put back on the shelf", "aliases": ["return"],
           "records": ["BR-CLN-2"]}
PRD = ("## Terms\n- Refund: Money returned\n    also: money back, return funds\n"
       "    records: {}\n- Shelf: Where stock is\n")


def ids(sel, full=True):
    return {x["id"] for x in sel.shown if x["full"] is full}


@pytest.mark.parametrize("text, name, there", [
    ("give their money back", "money back", True), ("Refunding a card", "refund", True),
    ("the money backdrop", "money back", False), ("back to money", "money back", False), ("anything", "", False)])
def test_a_name_is_used_as_a_whole_phrase(text, name, there):
    assert bool(spoken(text, name)) is there


def test_the_glossary_keeps_the_names_and_refuses_what_isnt_a_list():
    text = rules.render_glossary([{**REFUND, "feature": "F"}])
    [got] = rules.parse_glossary(text)
    assert (got["aliases"], got["records"]) == (["money back", "return"], ["BR-CLN-1"])
    with pytest.raises(ValueError, match="must be lists"):
        rules.parse_glossary("terms:\n- {term: a, meaning: b, aliases: money back}")


def test_a_shared_name_says_neither_term():
    p = pack(terms=[REFUND, RESTOCK])
    assert [t["term"] for t in rules.means(p, "Give their money back")] == ["Refund"]
    assert rules.means(p, "Return to the first page") == []
    assert [t["term"] for t in rules.means(p, "Return the goods and restock")] == ["Restock"]


@pytest.mark.parametrize("theirs", ["returns", "Return!", " return ", "RETURNING"])
@pytest.mark.parametrize("flip", [False, True])
def test_a_shared_name_is_shared_however_it_is_written(theirs, flip):
    """It is compared the way it is matched, or both terms would be found."""
    both = [{**REFUND, "aliases": ["return", "returns", "money back"]}, {**RESTOCK, "aliases": [theirs]}]
    p = pack(rule("BR-CLN-1", "Pay the card"), rule("BR-CLN-2", "Fill the shelf"), terms=both[::-1] if flip else both)
    assert rules.means(p, "Return to the previous page after saving") == []
    assert [t["term"] for t in rules.means(p, "Returns: give the money back")] == ["Refund"]
    alone = {**p, "architecture": {**p["architecture"], "terms": both[:1]}}
    assert [t["term"] for t in rules.means(alone, "Return it")] == ["Refund"]  # its own two spellings don't clash


FORMS = ["address addresses", "process processing processes", "fee fees", "invoice invoices", "note notes",
         "charge charges charged charging", "policy policies", "access accesses",
         "plan plans planned planning", "visit visits visited", "state states stated",
         "load loading", "fix fixes fixed", "case cases", "box boxes"]


@pytest.mark.parametrize("name, asked", [(a, b) for f in FORMS for a in f.split() for b in f.split()])
def test_every_form_of_a_name_finds_its_term_and_is_shared_with_every_other(name, asked):
    """"addresses" and "processing" once missed even themselves."""
    mine, theirs = {**REFUND, "aliases": [name]}, {**RESTOCK, "aliases": [asked]}
    assert [t["term"] for t in rules.means(pack(terms=[mine]), f"Check {asked} now")] == ["Refund"]
    assert rules.means(pack(terms=[mine, theirs]), f"Check {asked} now") == []


OTHERS = [("order state", "Order stats"), ("order stats", "Order states"), ("custom", "Customer"), ("plan", "Planes"),
          ("price", "Prick"), ("po", "POS"), ("cars", "Care"),
          ("order stats", "Order stated"), ("rat", "Rated"), ("plan", "Planed")]


@pytest.mark.parametrize("name, asked", OTHERS)
def test_another_word_that_looks_like_a_name_isnt_it(name, asked):
    assert rules.means(pack(terms=[{**REFUND, "aliases": [name]}]), asked) == []


@pytest.mark.parametrize("role", ["discovery", "spec"])
@pytest.mark.parametrize("asked, there", [("Order stats", False), ("Order states", True), ("Order state", True)])
def test_a_role_isnt_given_the_record_of_a_word_that_looks_alike(role, asked, there):
    p = aliases.pack()
    p["architecture"]["terms"] = [{"term": "Lifecycle", "meaning": "m", "aliases": ["order state"],
                                   "records": [aliases.STOCK]}]
    next(c for c in p["capabilities"]["live"] if c["id"] == aliases.STOCK)["name"] = "Show current fulfillment stage"
    assert (aliases.STOCK in ids(select(p, {"title": asked, "description": "", "repos": []}, role, 12000))
            | ids(select(p, {"title": asked, "description": "", "repos": []}, role, 12000), full=False)) is there


def test_intake_doesnt_take_stats_for_state():
    [same] = find_similar("Order stats", "", [{"feature_id": "F1", "status": "released", "title": "Order state"}], [])
    assert same["score"] == 0.5 and not same["duplicate"]


@pytest.mark.parametrize("role", ["discovery", "spec", "architect"])
def test_a_request_in_other_words_finds_the_record(role):
    p = pack(rule("BR-CLN-1", "A reversed payment goes to the original card", repos=["o/pay"], why="It has to"),
             *[rule(f"BR-CLN-{n}", f"Unrelated matter {n}", repos=["o/other"], why="x " * 60) for n in range(10, 30)],
             terms=[REFUND])
    task = {"title": "Give shoppers their money back", "description": "", "repos": []}
    assert "BR-CLN-1" in ids(select(p, task, role, 9000))
    if role == "discovery":  # without the name it is only a title: no word in common
        p["architecture"]["terms"] = []
        assert "BR-CLN-1" in ids(select(p, task, role, 9000), full=False)


def test_a_coder_isnt_given_another_component_s_rule_by_a_name():
    p = pack(rule("BR-CLN-1", "Refunds go to the original card", repos=["o/pay"]), terms=[REFUND])
    sel = select(p, {"title": "Money back button", "repos": ["o/web"]}, "coder", 9000)
    assert "BR-CLN-1" not in {x["id"] for x in sel.shown} and "Refund" in {x["id"] for x in sel.shown}
    assert not sel.unresolved


def test_a_term_needs_one_record_to_use_all_its_words():
    p = pack(rule("BR-CLN-1", "Settlement is daily", repos=["o/pay"]),
             rule("BR-CLN-2", "Keep the reference", repos=["o/pay"]),
             terms=[{"term": "Settlement reference", "meaning": "m"}])
    sel = select(p, {"title": "x", "repos": ["o/pay"]}, "coder", 9000)
    assert "Settlement reference" not in {x["id"] for x in sel.shown}


def test_a_spec_gives_names_and_only_records_that_exist():
    got = rules.parse(PRD.format("BR-CLN-1"))["terms"]
    assert got == [{"term": "Refund", "meaning": "Money returned", "aliases": ["money back", "return funds"],
                    "records": ["BR-CLN-1"]}, {"term": "Shelf", "meaning": "Where stock is"}]
    body = "## Business rules\n- None: x\n" + PRD
    assert not [f for f in rules.problems(body.format("BR-CLN-1"), pack(rule("BR-CLN-1")), "F") if "Terms" in f]
    gone = rules.problems(body.format("BR-CLN-1, CAP-NO-1"), pack(rule("BR-CLN-1")), "F")
    assert any("is about CAP-NO-1, which the product doesn't have" in f for f in gone)
    known = pack(rule("BR-CLN-1"), terms=[{"term": "Refund", "meaning": "Money returned"}])
    assert any("already in the glossary" in f for f in rules.problems(body.format("BR-CLN-1"), known, "F"))


def test_the_lines_under_a_repeated_term_dont_go_to_another():
    doc = "## Terms\n- A: one\n- B: two\n- A: one\n    also: x\n"
    assert rules.parse(doc)["terms"] == [{"term": "A", "meaning": "one"}, {"term": "B", "meaning": "two"}]


def test_a_released_feature_s_names_reach_the_glossary(made, monkeypatch):  # noqa: F811
    from valxel_sdlc.agents import templates

    monkeypatch.setattr(templates, "_rule_lines", lambda ctx: [
        f"- BR-{ctx['feature_id']}-1: {ONE} (AC-1)", "", "## Terms", "- Membership: A paid plan",
        "    also: monthly plan"])
    eng, svc, _ = made
    fid = start(eng)
    assert at(eng, fid, "g2")["rules"]["terms"][0]["aliases"] == ["monthly plan"]
    eng.auto_drive(fid, approver="maria")
    [term] = yaml.safe_load(svc.github.files[(GOV, "main", "glossary.yaml")])["terms"]
    assert term["aliases"] == ["monthly plan"] and term["feature"] == fid
