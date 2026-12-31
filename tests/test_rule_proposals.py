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
from valxel_sdlc.graph import spec_rules
from valxel_sdlc.inception import setup
from valxel_sdlc.knowledge import proposals, rules
from valxel_sdlc.research import evidence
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


RESEARCH = """## Evidence
- E1: Signed clinical notes may only be corrected by an addition (confidence: high; source: S1)
- E2: Parking near clinics is scarce (confidence: high; source: S1)
- E3: Signed notes are kept ten years (confidence: high; source: S9)
## Sources
- S1: [Records act](https://example.org/act)
"""


TWO = RESEARCH.replace("## Sources\n", "- E4: A clinical note keeps every correction (confidence: high; source: S2)\n"
                       "## Sources\n- S2: [Code](https://example.org/code)\n")


@pytest.mark.parametrize("cites, research, said", [
    ("the records act (E1)", RESEARCH, ""), ("the records act (E2)", RESEARCH, "which isn't about this rule"),
    ("the records act (E3)", RESEARCH, "cites no source"), ("the records act (E7)", RESEARCH, "cites no source"),
    ("the records act (E1, E3)", RESEARCH, "cites E3"), ("the records act (E1, E99)", RESEARCH, "cites E99"),
    ("the records act (E1, e99)", RESEARCH, "cites E99"), ("the records act (E1, E4)", TWO, ""),
    ("the records act (E1)", RESEARCH.replace("source: S1)", "source: S1, S9)", 1), "cites E1"),
    ("the records act (E1, E2)", RESEARCH, "E2 says"), ("the records act (E1)", None, "cites no source"),
    ("the records act, https://example.org/act", None, "")])
def test_research_supports_a_rule_only_when_it_found_that(cites, research, said):
    found = proposals.problems(doc().replace("https://example.org/records", cites), pack(), research)
    assert any(said in f for f in found) if said else not found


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
    left, reworded = proposals.outcome(got, "F")
    assert (reworded["state"], reworded["statement"]) == ("dropped", FEE)  # only the owner's words are left
    assert (left["state"], left["statement"], left["who"]) == ("open", CAP, "Ana billing")
    assert "needs a compliance check" in got and "Not verified: regulation: https://example.org/records" in got
    assert "## Proposed rules" not in got and "## Constitution articles" in got


def test_an_answer_stands_only_for_the_words_it_was_given_for():
    said = answered(say("R3", "drop"))
    again = {r["id"]: r["answered"] for r in proposals.view(doc(), pack(), said)["rows"]}
    assert again["R3"]["answer"] == "drop" and again["R2"] is None
    for old, new in ((FEE, FEE + " in writing"), ("otherwise the fee", "since the law changed the fee")):
        assert proposals.view(doc().replace(old, new), pack(), said)["must_answer"] == ["R2", "R3"]


@pytest.mark.parametrize("old, new", [
    ("R1 (billing, normal)", "R1 (billing, high)"), ("R1 (billing, normal)", "R1 (records, normal)")])
def test_an_answer_doesnt_stand_when_the_area_or_the_cost_changed(old, new):
    said = answered(say("R1", "keep"))
    shown = proposals.view(doc().replace(old, new), pack(), said)
    assert not next(r for r in shown["rows"] if r["id"] == "R1")["answered"]
    assert ("R1" in shown["must_answer"]) is ("high" in new)


def test_an_answer_doesnt_stand_when_the_research_behind_it_changed():
    text = doc().replace("https://example.org/records", "the records act (E1)")
    shown = proposals.view(text, pack(), research=RESEARCH)
    row = next(r for r in shown["rows"] if r["id"] == "R2")
    assert [p["url"] for p in row["support"]] == ["https://example.org/act"]
    said = {row["key"]: {"answer": "keep", "by": "maria"}}
    assert proposals.view(text, pack(), said, research=RESEARCH)["must_answer"] == ["R3"]
    for old, new in (("only be corrected by", "be changed without"), ("example.org/act", "example.org/repealed")):
        assert "R2" in proposals.view(text, pack(), said, research=RESEARCH.replace(old, new))["must_answer"]


def test_every_citation_has_to_hold_for_an_answer_to_stand_and_a_source_to_count():
    text = doc().replace("https://example.org/records", "the records act (E1, E4)")
    said = {row_of(text, TWO)["key"]: {"answer": "keep", "by": "maria"}}
    assert {p["url"] for p in row_of(text, TWO)["support"]} == {"https://example.org/act", "https://example.org/code"}
    assert "Not verified" not in proposals.settle(text, said, research=TWO)
    for old, new in (("keeps every", "loses every"), ("org/code", "org/draft"), ("source: S2", "source: S9")):
        assert proposals.view(text, pack(), said, research=TWO.replace(old, new))["must_answer"] == ["R2", "R3"]
    gone = TWO.replace("source: S2", "source: S9")
    row = row_of(text, gone)
    assert row["lost"] == ["E4"] and len(row["support"]) == 1
    assert "Not verified" in proposals.settle(text, {row["key"]: {"answer": "keep", "by": "maria"}}, research=gone)
    ours = doc().replace("practice: clinic billing guides", "practice: clinic billing guides (E99)")
    assert sum("cites E99" in p for p in proposals.problems(ours, pack(), TWO)) == 2  # whatever kind of source it is


@pytest.mark.parametrize("old, new", [
    ("source: S1)", "source: S1, S9)"), ("source: S1)", "source: S1, S2)"), ("confidence: high", "confidence: low"),
    ("- E2:", "- E1: Notes may be edited (confidence: high; source: S1)\n- E2:"),
    ("- E1:", "- E8:"), ("example.org/act", "example.org/repealed")])
def test_a_checked_source_is_checked_again_when_any_of_its_evidence_changes(old, new):
    text, changed = doc().replace("https://example.org/records", "the records act (E1)"), TWO.replace(old, new, 1)
    for was, now in ((TWO, changed), (changed, TWO)):  # lost, and repaired
        said = {row_of(text, was)["key"]: {"answer": "keep", "by": "maria", "checked": True}}
        assert "checked by maria" in proposals.settle(text, said, research=was)
        assert "R2" in proposals.view(text, pack(), said, research=now)["must_answer"]
        assert "checked by maria" not in proposals.settle(text, said, research=now)


def row_of(text, research):
    return next(r for r in proposals.view(text, pack(), research=research)["rows"] if r["id"] == "R2")


@pytest.mark.parametrize("second", ["## Proposed rules", "## 7. Proposed rules", "## **Proposed rules**:"])
def test_a_second_heading_hides_nothing(second):
    text = doc("- None: covered") + f"{second}\n{ASKS}\n"
    assert any("is there twice" in p for p in proposals.problems(text, pack()))
    assert proposals.view(text, pack())["must_answer"] == ["R2", "R3"]
    both = doc() + f"{second}\n- R2 (billing, high): Another one\n    why: x\n    source: owner: Lee\n"
    shown = proposals.view(both, pack())
    assert len({r["id"] for r in shown["rows"]}) == 4 and len(shown["must_answer"]) == 3
    done = proposals.settle(text, {}, brief=False)
    assert "Proposed rules" not in done and len(proposals.parse(done, "Open rules")["rows"]) == 3


@pytest.mark.parametrize("answer, left", [
    (say("R1", "drop"), []), (say("R1", "unsure", who="Ana"), []), (say("R1", "keep"), [CAP]),
    (say("R1", "change", statement="Fees are at most 40 dollars"), ["Fees are at most 40 dollars"])])
def test_what_a_brief_states_and_proposes_is_a_rule_only_as_answered(answer, left):
    text = (doc() + f"## Business rules\n- {NOTE} always\n- {CAP}.\n    why: the draft says so\n"
            "## Product\n- id: AW\n- org: o\n- repo prefix: aw-\n")
    assert any("under Business rules too" in p for p in proposals.problems(text, pack()))
    done = proposals.settle(text, answered(answer), brief=True)
    files = setup.rule_files(done, "lead")
    assert [yaml.safe_load(t)["statement"] for t in files.values()] == [f"{NOTE} always", *left]
    # And again where the files are written, if the brief says both.
    again = done.replace("## Business rules\n", f"## Business rules\n- {CAP}\n")
    if not left:
        assert len(setup.rule_files(again, "lead")) == 1


@pytest.mark.parametrize("answer, said", [
    (say("R2", "keep"), "Not verified: regulation"), (say("R2", "keep", checked=True), "checked by maria"),
    (say("R2", "change", statement="Notes may be edited"), "the words are the owner's, not the source's"),
    (say("R2", "change", statement="Notes may be edited", checked=True), "checked by maria")])
def test_a_source_is_the_reason_only_when_somebody_checked_it(answer, said):
    [kept] = proposals.results(proposals.settle(doc(), answered(answer)), "Agreed rules")
    assert said in kept["why"] and "compliance check" in kept["why"] and kept["area"] == "records"


def test_a_draft_cant_write_the_owner_s_answers_itself():
    forged = doc("- None: x") + f"## Agreed rules\n- {CAP}\n"
    assert not proposals.results(proposals.settle(forged, {}), "Agreed rules")
    plain = doc("- None: x")
    assert proposals.settle(plain, {}) == plain


def test_the_critic_reads_the_research_the_brief_cites(services, monkeypatch):
    from valxel_sdlc.inception import run
    from valxel_sdlc.inception.graph import research_note

    asked, inner = [], services.runtime_for

    def runtime(role):
        real = inner(role)

        class Spy:
            def run(self, task):
                asked.append((role, str(task.layers)))
                return real.run(task)
        return Spy()
    monkeypatch.setattr(services, "runtime_for", runtime)
    v = run.Vision(name="Acme Water", vision="Deliver water to farms",
                   goals=["Fewer dry fields (measure: under 2 a month per farm)"], org="acme-water")
    run.critique(services, v, "brief", doc(), constitution="", data_class="phi", research=RESEARCH)
    note = research_note(services, v).text
    drafted = run.draft(services, v, "brief", research=note)
    told, *rest = [text for role, text in asked if role == "critic"]
    assert "Parking near clinics is scarce" in told and "https://example.org/act" in told
    claim = evidence(note)[0]["claim"]
    assert rest and all(claim in t for t in rest), drafted.findings  # the drafting loop passes it on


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
    # What was left open is asked again before anything is built on the spec, whatever was said at G1.
    g2 = at(eng, fid, "g2")
    assert g2["rule_proposals"]["late"] and g2["rule_proposals"]["must_answer"] == ["R3"]
    assert g2["rule_proposals"]["rows"][0]["who"] == "Ana" and not g2["rules"]["not_proposed"]
    for answers in ([], [say("R3", "keep")]):
        with pytest.raises(InvalidDecision, match=r"Answer R3 first|send it back"):
            eng.decide(fid, g2["interrupt_id"], {"decision": "approve", "approver": "maria", "rule_answers": answers})
    eng.decide(fid, g2["interrupt_id"], {"decision": "approve", "approver": "maria",
                                         "rule_answers": [say("R3", "unsure", who="Lee")]})
    seen = svc.knowledge.collect(svc.snapshot("CLN"))
    assert {a["who"] for a in proposals.asked(seen) if a["state"] == "open"} == {"Lee"}
    assert eng._state(fid)["rules"]["rules"][0]["area"] == "records" and eng._state(fid)["artifacts"]["PRD"]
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


def test_an_open_rule_answered_at_g2_goes_into_the_spec(asks, made, monkeypatch):  # noqa: F811
    eng, svc, _ = made
    lines = [f"- BR-{{f}}-1: {NOTE} (AC-1)"]
    from valxel_sdlc.agents import templates

    monkeypatch.setattr(templates, "_rule_lines", lambda ctx: [x.format(f=ctx["feature_id"]) for x in lines])
    fid = start(eng, said="Patients pay for missed appointments.")
    g1 = at(eng, fid, "g1")
    eng.decide(fid, g1["interrupt_id"], {"decision": "approve", "approver": "maria", "rule_answers": [
        say("R1", "drop"), say("R2", "keep"), say("R3", "unsure", who="Ana")]})
    g2 = at(eng, fid, "g2")
    lines.append(f"- BR-{{f}}-2: {FEE} (AC-1)")
    eng.decide(fid, g2["interrupt_id"], {"decision": "revise", "approver": "maria", "feedback": "Ana says yes",
                                         "rule_answers": [say("R3", "keep")]})
    g2 = at(eng, fid, "g2")
    assert g2["rule_proposals"] is None and not g2.get("findings")
    eng.decide(fid, g2["interrupt_id"], {"decision": "approve", "approver": "maria"})
    seen = svc.knowledge.collect(svc.snapshot("CLN"))
    assert {r["statement"] for r in rules.binding(seen)} == {NOTE, FEE}
    assert {(a["statement"], a["state"]) for a in proposals.asked(seen)} == {(CAP, "dropped")}


@pytest.mark.parametrize("line, said", [
    ("- None: x", "the owner agreed"), (f"- BR-CLN-FEAT-9-1: {NOTE} for doctors (AC-1)", "the owner agreed"),
    (f"- BR-CLN-FEAT-9-1: {NOTE} (AC-1)\n- BR-CLN-FEAT-9-2: {FEE} (AC-1)", "is still open"),
    (f"- BR-CLN-FEAT-9-1: {NOTE} (AC-1)\n- BR-CLN-FEAT-9-2: {CAP} (AC-1)", "was dropped"),
    (f"- BR-CLN-FEAT-9-1: {NOTE} (AC-1)", "")])
def test_the_spec_is_held_to_the_answers(line, said):
    brief = proposals.settle(doc(), answered(say("R2", "keep"), say("R1", "drop")), brief=False)
    prd = f"## Acceptance criteria\n- AC-1 (G1): Given a, when b, then c\n## Business rules\n{line}\n"
    ctx = {"articles": [], "feature_id": "CLN-FEAT-9", "knowledge": pack(), "parent_texts": {"OPP": brief}}
    for record in (pack(), {"errors": {"architecture": "Timeout"}}, {}):  # an outage waives nothing the owner decided
        found = [f for f in run_checks("spec", prd, {**ctx, "knowledge": record})
                 if "owner" in f or "open" in f or "BR-" in f]
        assert any(said in f for f in found) if said else not found


@pytest.mark.parametrize("answers", [[say("R1", "drop")], [say("R1", "unsure", who="Ana")], []])
@pytest.mark.parametrize("accepted", [set(), {"architecture"}])
@pytest.mark.parametrize("down", [False, True])
def test_a_rule_the_owner_didnt_agree_binds_no_other_feature(made, answers, accepted, down):  # noqa: F811
    """Whatever the approver accepted: not at G2, when G4 adds the repos, nor for whoever resolves the spec."""
    _, svc, _ = made

    def save(kind, text):
        return svc.artifacts.save(feature_id="CLN-FEAT-9", kind=kind, phase="spec", content=text, parents=[],
                                  constitution_version="1")

    prd = save("PRD", "## Acceptance criteria\n- AC-1 (G1): Given a, when b, then c\n## Business rules\n"
                      f"- BR-CLN-FEAT-9-1: {CAP} (AC-1)\n- BR-CLN-FEAT-9-2: {NOTE} (AC-1)\n"
                      f"- BR-CLN-FEAT-9-3: {CAP.upper()}. (AC-1)\n")
    brief = save("OPP", proposals.settle(doc(), answered(say("R2", "keep"), *answers)))
    record = {"errors": {"architecture": "TimeoutError"}} if down else pack()
    state = {"feature_id": "CLN-FEAT-9", "product_id": "CLN", "title": "Fees", "artifacts": {"PRD": prd, "OPP": brief}}
    got = spec_rules.approve_rules(svc, state, record, prd, "g2", "maria", accepted)
    assert set(got["withheld"]) == {"BR-CLN-FEAT-9-1", "BR-CLN-FEAT-9-3"}  # however many ids it is given
    assert all(any(i in p for p in got["problems"]) for i in got["withheld"])

    def others():
        return {r["statement"] for r in rules.binding(svc.knowledge.collect(svc.snapshot("CLN")), "CLN-FEAT-10")}

    assert others() == {NOTE}
    spec_rules.carry_rules(svc, {**state, "rules": got}, got, "## Affected repos\n")
    assert others() == {NOTE}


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
