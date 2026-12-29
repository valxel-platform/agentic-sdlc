"""Rules worked out with the owner (#446, step 6): proposed with a reason and a source, answered at the brief gate or
G1, and binding only in the words the owner accepted, once the gate that records rules approves them."""

import pytest
import yaml
from fastapi.testclient import TestClient
from test_api import SECRET, sign_in, wait_idle
from test_business_rules import at, made, pack, rule, start, write  # noqa: F401 - made is a fixture
from test_inception_gates import BODY, COUNCIL, wait_idle_status

from valxel_sdlc import decisions
from valxel_sdlc.api.app import create_app
from valxel_sdlc.evaluators.checks import run_checks
from valxel_sdlc.gate_decisions import InvalidDecision
from valxel_sdlc.inception import setup
from valxel_sdlc.knowledge import proposals, rules
from valxel_sdlc.web.auth import AuthConfig

FEE = "A clinic may charge for a missed appointment only when the patient was told the fee beforehand"
NOTE = "A signed clinical note is never edited; a correction is added to it"
CAP = "A no-show fee is at most 50 US dollars"
ASKS = f"""- R1 (billing, normal): {CAP}
    why: patients complain about higher ones
    source: practice: clinic billing guides
- R2 (records, high): {NOTE}
    why: an edited note can't be relied on in a dispute
    source: regulation: https://example.org/records
- R3 (billing, high): {FEE}
    why: otherwise the fee can't be collected
    source: practice: clinic billing guides
    ask: May a clinic charge for a missed appointment?"""


def doc(body=ASKS):
    return f"# Opportunity brief: x\n## Proposed rules\n{body}\n## Constitution articles\n- VX-6\n"


def say(i, answer, **more):
    return {"id": i, "answer": answer, **more}


# --------------------------------------------------------------------------- what is proposed


def test_a_well_formed_proposal_passes_and_the_costly_ones_come_first():
    assert proposals.problems(doc(), pack()) == []
    seen = proposals.view(doc(), pack())
    assert [r["id"] for r in seen["rows"]] == ["R2", "R3", "R1"] and seen["must_answer"] == ["R2", "R3"]
    assert all(r["answered"] is None for r in seen["rows"])  # nothing is chosen for the owner


@pytest.mark.parametrize("change, said", [
    (lambda d: d.replace("## Proposed rules", "## Other"), "No '## Proposed rules'"),
    (lambda d: doc("- None:"), "say why there are none"),
    (lambda d: doc("- We should bill fairly"), "isn't in the form"),
    (lambda d: d.replace("    why: otherwise the fee can't be collected\n", ""), "R3: say why:"),
    (lambda d: d.replace("https://example.org/records", "the law"), "R2: cites no source that can be opened"),
    (lambda d: d.replace("practice: clinic", "everyone: clinic", 1), "R1: start its source with one of"),
    (lambda d: d.replace("R3 (", "R1 ("), "R1 is there twice"),
    (lambda d: d.replace("    ask:", "    conflicts: BR-CLN-99\n    ask:"), "conflicts with BR-CLN-99"),
    (lambda d: d + "## Agreed rules\n- Whatever the agent likes\n", "written from the owner's answers"),
])
def test_what_the_writer_must_fix(change, said):
    assert any(said in p for p in proposals.problems(change(doc()), pack()))


def test_a_rule_already_recorded_or_dropped_isnt_asked_again():
    p = pack(rule("BR-CLN-1", NOTE))
    p["architecture"]["asked"] = [{"statement": FEE, "state": "dropped", "why": "", "who": "", "from": "x"},
                                  {"statement": CAP, "state": "open", "why": "", "who": "Ana", "from": "x"}]
    found = proposals.problems(doc(), p)
    assert [f.split(" ", 1)[0] for f in found] == ["R2", "R3"] and "already BR-CLN-1" in found[0]
    assert CAP in proposals.guide(p) and "<untrusted" in proposals.guide(p)
    assert [a["statement"] for a in proposals.view(doc("- None: x"), p)["open"]] == [CAP]


def test_research_counts_as_a_source_only_when_it_found_one():
    row = {"source": "regulation: privacy law (E1)"}
    note = "## Evidence\n- E1: It applies (confidence: high; source: {})\n"
    assert proposals.cited(row, note.format("S1")) and not proposals.cited(row, note.format("unsourced"))
    assert not proposals.cited({"source": "regulation: privacy law (E7)"}, note.format("S1"))


# --------------------------------------------------------------------------- the answers


def item():
    return {"rule_proposals": proposals.view(doc(), pack())}


@pytest.mark.parametrize("answers, said", [
    ([], "Answer R2, R3 first"), ([say("R2", "keep")], "Answer R3 first"),
    ([say("R9", "keep")], "one of the rules asked about"), ([say("R2", "maybe")], "one of the rules asked about"),
    ([say("R2", "change", statement=" ")], "in your words"),
    ([say("R2", "change", statement="x" * 301)], "in your words"),
    ([say("R2", "unsure")], "name who should decide")])
def test_an_answer_that_says_nothing_is_refused(answers, said):
    with pytest.raises(InvalidDecision, match=said):
        proposals.check(item(), {"decision": "approve", "approver": "maria", "rule_answers": answers})


def test_nothing_unanswered_holds_a_decision_that_isnt_an_approval():
    d = {"decision": "revise", "approver": "maria", "rule_answers": [say("R1", "drop")]}
    proposals.check(item(), d)
    assert [a["answer"] for a in d["rule_answers"].values()] == ["drop"]


def answered(*answers, text=None):
    d = {"decision": "revise", "approver": "maria", "rule_answers": list(answers)}
    shown = {"rule_proposals": proposals.view(text or doc(), pack(rule("BR-CLN-1", "Old")))}
    proposals.check(shown, d)
    return d["rule_answers"]


def test_the_document_says_exactly_what_the_owner_said():
    got = proposals.settle(doc(), answered(say("R2", "keep"), say("R3", "change", statement="Tell  patients\nfirst"),
                                           say("R1", "unsure", who="Ana (billing)")), brief=False)
    assert {r["statement"] for r in proposals.results(got, "Agreed rules")} == {NOTE, "Tell patients first"}
    [left] = proposals.outcome(got, "F")
    assert (left["state"], left["statement"], left["who"]) == ("open", CAP, "Ana billing")
    assert "needs a compliance check" in got and "## Proposed rules" not in got and "## Constitution articles" in got


def test_an_answer_stands_only_for_the_words_it_was_given_for():
    said = answered(say("R3", "drop"))
    again = {r["id"]: r["answered"] for r in proposals.view(doc(), pack(), said)["rows"]}
    assert again["R3"]["answer"] == "drop" and again["R2"] is None
    for old, new in ((FEE, FEE + " in writing"), ("otherwise the fee", "since the law changed the fee")):
        assert proposals.view(doc().replace(old, new), pack(), said)["must_answer"] == ["R2", "R3"]


def test_a_conflicting_rule_is_replaced_only_by_name():
    text = doc().replace("    ask:", "    conflicts: BR-CLN-1\n    ask:")
    got = proposals.settle(text, answered(say("R3", "keep"), text=text), brief=False)
    prd = "## Business rules\n- BR-F-1: " + FEE + " (AC-1){}\n"
    assert "Supersedes BR-CLN-1" in " ".join(proposals.unkept(prd.format(""), got))
    assert not proposals.unkept(prd.format(". Supersedes BR-CLN-1"), got)


# --------------------------------------------------------------------------- a feature


@pytest.fixture
def asks(monkeypatch):
    from valxel_sdlc.agents import templates

    inner = templates.discovery
    said = {"text": ASKS}

    def discovery(ctx, defective):
        body = inner(ctx, defective)
        none = "- None: the request needs no rule beyond the ones already said"
        assert none in body
        return body.replace(none, said["text"])
    monkeypatch.setitem(templates.PHASE_TEMPLATES, "discovery", discovery)
    return said


def spec_with(monkeypatch, *lines):
    from valxel_sdlc.agents import templates

    monkeypatch.setattr(templates, "_rule_lines", lambda ctx: [x.format(f=ctx["feature_id"]) for x in lines])


def test_a_feature_s_owner_answers_at_g1_and_the_spec_keeps_to_it(asks, made, monkeypatch):  # noqa: F811
    eng, svc, _ = made
    spec_with(monkeypatch, f"- BR-{{f}}-1: {NOTE} (AC-1)")
    fid = start(eng, said="Patients pay for missed appointments.")
    g1 = at(eng, fid, "g1")
    assert g1["rule_proposals"]["must_answer"] == ["R2", "R3"]
    assert "business rules" in decisions.low_risk({**g1, "findings": []}, "general")[1]
    with pytest.raises(InvalidDecision, match="Answer R2, R3 first"):
        eng.decide(fid, g1["interrupt_id"], {"decision": "approve", "approver": "maria"})
    eng.decide(fid, g1["interrupt_id"], {"decision": "approve", "approver": "maria", "rule_answers": [
        say("R1", "drop"), say("R2", "keep"), say("R3", "unsure", who="Ana")]})
    state = eng._state(fid)
    brief = svc.artifacts.load(state["artifacts"]["OPP"])
    assert [r["statement"] for r in proposals.results(brief, "Agreed rules")] == [NOTE]
    rec = next(g for g in state["gate_decisions"] if g["gate"] == "g1")
    assert {a["answer"] for a in rec["rule_answers"].values()} == {"drop", "keep", "unsure"}
    # Nothing binds before G2, and the next feature is told what was asked.
    seen = svc.knowledge.collect(svc.snapshot("CLN"))
    assert NOTE not in {r["statement"] for r in rules.binding(seen)}
    assert {(a["statement"], a["state"]) for a in proposals.asked(seen)} == {(FEE, "open"), (CAP, "dropped")}
    g2 = at(eng, fid, "g2")
    assert [w["who"] for w in g2["rules"]["waiting"]] == ["Ana"]
    eng.decide(fid, g2["interrupt_id"], {"decision": "approve", "approver": "maria"})
    assert [r["statement"] for r in rules.binding(svc.knowledge.collect(svc.snapshot("CLN")))] == [NOTE]


def test_sent_back_the_answers_stand_and_nothing_is_recorded(asks, made):  # noqa: F811
    eng, svc, _ = made
    fid = start(eng, said="Patients pay for missed appointments.")
    g1 = at(eng, fid, "g1")
    eng.decide(fid, g1["interrupt_id"], {"decision": "revise", "approver": "maria", "feedback": "Name the clinics",
                                         "rule_answers": [say("R2", "keep")]})
    again = at(eng, fid, "g1")
    assert again["rule_proposals"]["must_answer"] == ["R3"]
    assert proposals.asked(svc.knowledge.collect(svc.snapshot("CLN"))) == []
    eng.decide(fid, again["interrupt_id"], {"decision": "approve", "approver": "maria",
                                            "rule_answers": [say("R3", "drop")]})
    brief = svc.artifacts.load(eng._state(fid)["artifacts"]["OPP"])
    assert [r["statement"] for r in proposals.results(brief, "Agreed rules")] == [NOTE]


@pytest.mark.parametrize("line, said", [
    ("- None: x", "the owner agreed"), (f"- BR-CLN-FEAT-9-1: {NOTE} for doctors (AC-1)", "the owner agreed"),
    (f"- BR-CLN-FEAT-9-1: {NOTE} (AC-1)\n- BR-CLN-FEAT-9-2: {FEE} (AC-1)", "is still open"),
    (f"- BR-CLN-FEAT-9-1: {NOTE} (AC-1)\n- BR-CLN-FEAT-9-2: {CAP} (AC-1)", "was dropped"),
    (f"- BR-CLN-FEAT-9-1: {NOTE} (AC-1)", "")])
def test_the_spec_is_held_to_the_answers(line, said):
    brief = proposals.settle(doc(), answered(say("R2", "keep"), say("R1", "drop")), brief=False)
    prd = f"## Acceptance criteria\n- AC-1 (G1): Given a, when b, then c\n## Business rules\n{line}\n"
    ctx = {"articles": [], "feature_id": "CLN-FEAT-9", "knowledge": pack(), "parent_texts": {"OPP": brief}}
    found = [f for f in run_checks("spec", prd, ctx) if "owner" in f or "open" in f or "BR-" in f]
    assert any(said in f for f in found) if said else not found


# --------------------------------------------------------------------------- a new product


def test_a_new_product_s_rules_are_the_ones_its_owner_kept(engine, services, monkeypatch):
    from valxel_sdlc.inception import templates

    inner, asked = templates.TEMPLATES["brief"], "- None: nothing here needs a rule beyond the ones the vision states"
    monkeypatch.setitem(templates.TEMPLATES, "brief", lambda v, ctx: inner(v, ctx).replace(asked, ASKS))
    with TestClient(create_app(engine, auth=AuthConfig(mode="dev", secret=SECRET), web_dist=None)) as client:
        sign_in(client, "lead", teams=COUNCIL)
        tid = client.post("/api/inceptions", json=BODY).json()["feature_id"]
        [gate] = wait_idle(engine, tid)["pending"]
        url = f"/api/features/{tid}/decisions/{gate['interrupt_id']}"
        assert client.post(url, json={"decision": "approve"}).status_code in (409, 422)
        r = client.post(url, json={"decision": "approve", "rule_answers": [
            say("R1", "drop"), say("R2", "keep"), say("R3", "unsure", who="Ana")]})
        assert r.status_code == 202, r.text
        v = wait_idle(engine, tid)
        assert not [k for k in services.github.files if "rules/" in k[2]]  # not before the product gate
        [gate] = v["pending"]
        client.post(f"/api/features/{tid}/decisions/{gate['interrupt_id']}", json={"decision": "approve"})
        wait_idle_status(engine, tid, "set_up")
    files = {p: t for (repo, _, p), t in services.github.files.items() if repo == "acme-water/aw-governance"}
    [(path, text)] = [(p, t) for p, t in files.items() if p.startswith("rules/")]
    got = yaml.safe_load(text)
    assert path == "rules/BR-AW-1.yaml" and got["statement"] == NOTE and got["applies_to"] == {"owner": "product"}
    assert "https://example.org/records" in got["why"] and "compliance check" in got["why"]
    assert {(a["statement"], a["state"]) for a in proposals.outcome(files["architecture/brief.md"], "")} == {
        (FEE, "open"), (CAP, "dropped")}


def test_a_rule_the_owner_replaced_stops_holding():
    old = rule("BR-AW-1", "Fees are never charged")
    have = {"BR-AW-1": {**rules.parse_rule(old, "rules/BR-AW-1.yaml"), "text": old}}
    brief = (f"## Business rules\n- {FEE} (replaces BR-AW-1)\n    why: x\n"
             "## Product\n- id: AW\n- org: o\n- repo prefix: aw-\n")
    files = setup.rule_files(brief, "lead", have)
    assert yaml.safe_load(files["rules/BR-AW-2.yaml"])["supersedes"] == ["BR-AW-1"]
    assert yaml.safe_load(files["rules/BR-AW-1.yaml"])["superseded_by"] == "BR-AW-2"


def test_the_record_remembers_what_the_first_brief_left_open(made):  # noqa: F811
    _, svc, gov = made
    (gov / "architecture" / "brief.md").write_text(proposals.settle(doc(), answered(say("R2", "drop")), brief=True))
    write(gov, "BR-CLN-5", CAP)  # recorded since: no question any more
    got = proposals.asked(svc.knowledge.collect(svc.snapshot("CLN"), only=("architecture",)))
    assert {(a["statement"], a["state"], a["from"]) for a in got} == {
        (NOTE, "dropped", "the product's brief"), (FEE, "open", "the product's brief")}
