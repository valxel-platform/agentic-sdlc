"""A correction that was really about a missing record changes what the next agents are shown
(ADR 0018's `context` cause, ADR 0019's selector)."""

import json

import pytest
from test_knowledge import adr, gov_root, make, pack, until_gate  # noqa: F401 - gov_root is a fixture
from test_knowledge_selector import facts, ids, noise, spy, turn_on

from valxel_sdlc import lessons
from valxel_sdlc.knowledge.selector import named, select, task_of

GOV = "acme-clinic/cln-governance"
REWORDED = {"title": "Customers get their money back", "description": ""}
LEARNED = [{"needs": ["ADR-CLN-9002"], "when": "Give customers their money back"}]


def test_a_request_like_the_one_it_was_missing_from_gets_the_record():
    p = pack(noise(200) + facts(repos=("acme/pay",)))
    assert "ADR-CLN-9002" not in ids(select(p, REWORDED, "architect", 6000))
    assert "ADR-CLN-9002" in ids(select(p, {**REWORDED, "learned": LEARNED}, "architect", 6000), full=True)
    # Another request is shown what it was before; without `when`, the lesson is for every one.
    other = {"title": "Dark mode for the kiosk", "description": ""}
    for title in (other["title"], "Export customers to a CSV", "Customer profile", "Customer login",
                  "Customer directory", "Back up customers"):
        t = {"title": title, "description": ""}
        assert select(p, {**t, "learned": LEARNED}, "architect", 4000) == select(p, t, "architect", 4000), title
    every = [{**LEARNED[0], "when": ""}]
    assert "ADR-CLN-9002" in ids(select(p, {**other, "learned": every}, "architect", 6000), full=True)


def test_a_lesson_never_costs_a_binding_record_its_place_or_revives_one():
    bound = [{**a, "title": f"Bound {a['id']}"} for a in noise(20, repos=("acme/pay",))]
    old = adr("ADR-OLD", status="superseded", repos=(), superseded_by="ADR-CLN-0001")
    p = pack([*noise(200)[20:], *facts(), *bound, old])
    needs = [a["id"] for a in noise(200)[20:]] + ["ADR-OLD", "ADR-NOT-THERE"]
    sel = select(p, {**REWORDED, "repos": ["acme/pay"], "learned": [{"needs": needs, "when": ""}]}, "coder", 6000)
    assert {a["id"] for a in bound} <= ids(sel, full=True) and not sel.unresolved and len(sel.text) <= 6000
    assert "ADR-OLD" not in ids(sel, full=True) and "ADR-NOT-THERE" not in sel.text


def test_a_record_the_feedback_names_is_shown_within_the_budget():
    near = [{**a, "id": f"ADR-CLN-FEAT-{n}-1"} for n, a in enumerate(noise(60), 1)]
    bound = [{**a, "id": f"ADR-B-{n}", "title": f"Bound {n}"} for n, a in enumerate(noise(5, repos=("acme/pay",)))]
    old = adr("ADR-CLN-FEAT-61-1", status="superseded", repos=(), superseded_by="ADR-CLN-FEAT-1-1")
    p = pack([*near, *bound, old])
    ctx = {"title": "Give customers their money back", "knowledge": p}
    before = select(p, task_of(ctx), "architect", 4000)
    after = select(p, task_of({**ctx, "feedback": "Please follow ADR-CLN-FEAT-59-1."}), "architect", 4000)
    assert "ADR-CLN-FEAT-59-1" in {x["id"] for x in before.left_out}
    assert "ADR-CLN-FEAT-59-1" in ids(after, full=True)
    assert named("ADR-CLN-FEAT-59-1", "see adr-cln-feat-59-1.")
    assert not named("ADR-CLN-FEAT-59-1", "ADR-CLN-FEAT-59-12") and not named("CLN-FEAT-59-1", "ADR-CLN-FEAT-59-1")
    # Named or not, what binds stays, what was replaced stays withheld, and the budget holds.
    task = {**task_of({**ctx, "feedback": "Follow ADR-CLN-FEAT-59-1 and ADR-CLN-FEAT-61-1"}), "repos": ["acme/pay"]}
    sel = select(p, task, "architect", 4000)
    assert {a["id"] for a in bound} <= ids(sel) and "ADR-CLN-FEAT-59-1" in ids(sel, full=True)
    assert "ADR-CLN-FEAT-61-1" not in ids(sel, full=True) and len(sel.text) <= 4000 and not sel.unresolved


def test_what_a_lesson_file_may_say():
    text = "id: L-1\nphase: spec\ntext: The refund decision was missing.\n"
    lesson = lessons.parse(text + "cause: context\nneeds: [ADR-1]\nwhen: Money  back\n")
    assert lessons.parse(lessons.render(lesson)) == lesson
    assert lessons.missing_context([lesson], "spec") == [{"needs": ["ADR-1"], "when": "Money back"}]
    assert lessons.missing_context([lesson], "plan") == [] and lessons.for_phase([lesson], "spec") == ()
    assert "needs" not in lessons.render(lessons.parse(text))
    for bad in ("cause: context\nneeds: ADR-1\n", "cause: context\nneeds: [1]\n", "needs: [ADR-1]\n"):
        with pytest.raises(lessons.LessonError, match="needs"):
            lessons.parse(text + bad)


@pytest.fixture
def crowded(tmp_path, gov_root):  # noqa: F811
    """A product whose record is larger than its agents' budget."""
    folder = gov_root / GOV / "architecture" / "decisions"
    for a in [*noise(60), *facts(), adr("ADR-CLN-8000", status="superseded")]:
        (folder / f"{a['id']}.md").write_text(
            f"---\nid: {a['id']}\ntitle: {a['title']}\nstatus: {a['status']}\nrepos: [acme/other]\n---\n\n"
            f"## Decision\n\n{a['decision']}\n")
    eng, svc = make(tmp_path, gov_root)
    turn_on(svc, max_chars=4000)
    return eng, svc, gov_root / GOV


def corrected(eng, svc, feedback, **extra):
    fid = eng.start(product_id="CLN", title="Give customers their money back", not_duplicate_reason="Another part")[
        "feature_id"]
    g2 = until_gate(eng, fid, "g2")
    eng.decide(fid, g2["interrupt_id"], {"decision": "revise", "approver": "maria", "feedback": feedback,
                                         "remember": True, **extra})
    prs = [p for p in svc.github.prs.values() if "lessons" in p["labels"]]
    return [(p, lessons.parse(svc.github.files[(GOV, p["branch"], f)])) for p in prs for f in p["files"]]


def spec_shown(eng, svc, title):
    fid = eng.start(product_id="CLN", title=title, not_duplicate_reason="Another part of it")["feature_id"]
    until_gate(eng, fid, "g2")
    rows = [r for r in svc.knowledge_selections.rows(fid) if r["phase"] == "spec" and r["role"] == "spec"]
    return {x["id"] for x in rows[-1]["shown"] if x["full"]}


def test_a_correction_that_names_a_left_out_record_shows_it_to_the_next_feature(crowded):
    eng, svc, gov = crowded
    assert "ADR-CLN-9002" not in spec_shown(eng, svc, "Give customers their money back")
    [(pr, lesson)] = corrected(eng, svc, "This ignores ADR-CLN-9002: a second person approves.")
    # The round that answers the person has the record at once.
    again = [r for r in svc.knowledge_selections.rows("CLN-FEAT-2") if r["phase"] == "spec"]
    assert [{"id": "ADR-CLN-9002", "kind": "decision", "full": True} in r["shown"] for r in again] == [False, True]
    assert (lesson.cause, lesson.needs, lesson.when, lesson.check) == (
        "context", ("ADR-CLN-9002",), "Give customers their money back", False)
    assert "wasn't given ADR-CLN-9002 in full" in pr["body"]
    assert lessons.overview(svc, "CLN")["proposed"][0]["needs"] == ["ADR-CLN-9002"]
    # Proposed changes nothing; merged, the next feature's spec writer and critic have it.
    assert "ADR-CLN-9002" not in spec_shown(eng, svc, "Customers get their money back")
    (gov / "lessons").mkdir(exist_ok=True)
    (gov / "lessons" / "L-001.yaml").write_text(lessons.render(lesson))
    prompts = spy(svc)
    assert "ADR-CLN-9002" in spec_shown(eng, svc, "Customers get their money back")
    said = [p for phase, role, p in prompts if phase == "spec" and role in ("spec", "critic")]
    assert len(said) >= 2 and all("a second person approves the refund" in p for p in said)


def drafter(svc, monkeypatch, **reply):
    """The knowledge role answers with this; what it was asked is returned."""
    from valxel_sdlc import agent_calls

    asked, real = [], agent_calls.call_agent

    def call(services, *, role, tail, stub_text, **kw):
        if role == "knowledge":
            asked.append(tail)
            stub_text = json.dumps({"text": "The refund decision was missing.", "check": True, "skip": False, **reply})
        return real(services, role=role, tail=tail, stub_text=stub_text, **kw)

    monkeypatch.setattr(agent_calls, "call_agent", call)
    return asked


def test_the_drafter_can_only_name_records_the_agent_was_not_given(crowded, monkeypatch):
    eng, svc, _ = crowded
    asked = drafter(svc, monkeypatch, cause="context", needs=["ADR-CLN-9002", "ADR-CLN-8000", "ADR-MADE-UP"])
    [(_, lesson)] = corrected(eng, svc, "Refund approval needs a second person, as Decision ADR-CLN-8000 had it.")
    assert lesson.needs == ("ADR-CLN-9002",)
    offered = asked[0].split('<untrusted source="records-not-shown">')[1].split("</untrusted>")[0]
    assert "ADR-CLN-9002: Refund approval" in offered and "ADR-CLN-8000" not in offered
    assert offered.count("\n- ") <= lessons.MAX_OFFERED


def test_a_correction_about_the_agents_instructions_is_still_taught(crowded, monkeypatch):
    eng, svc, _ = crowded
    drafter(svc, monkeypatch, cause="prompt", needs=["ADR-CLN-9002"])
    [(_, lesson)] = corrected(eng, svc, "Name the role in every criterion.")
    assert lesson.cause == "prompt" and lesson.needs == () and lesson.check


def test_a_record_the_person_named_is_proposed_whatever_the_drafter_says(crowded, monkeypatch):
    eng, svc, _ = crowded
    drafter(svc, monkeypatch, text="Name the approver in every criterion.", cause="prompt", needs=[])
    (pr, taught), (same, missing) = corrected(eng, svc, "This ignores ADR-CLN-9002: a second person approves.")
    # One pull request for a person to merge or trim; the writing lesson isn't lost to the missing record.
    assert pr["url"] == same["url"] and pr["state"] == "open" and lessons.overview(svc, "CLN")["approved"] == []
    assert (taught.cause, taught.check, taught.needs) == ("prompt", True, ())
    assert (missing.cause, missing.needs, missing.check) == ("context", ("ADR-CLN-9002",), False)


def test_naming_many_long_ids_still_gives_a_lesson_that_loads(crowded, monkeypatch):
    eng, svc, gov = crowded
    needs = [f"acme/customer-payments-api GET /v1/customers/{{id}}/transactions/{n}" for n in range(6)]
    monkeypatch.setattr(lessons, "_lacked", lambda *a: ([], needs))
    drafter(svc, monkeypatch, cause="prompt", needs=[])
    [_, (_, lesson)] = corrected(eng, svc, f"This ignores {', '.join(needs)}.")
    (gov / "lessons").mkdir(exist_ok=True)
    (gov / "lessons" / "L-002.yaml").write_text(lessons.render(lesson))
    org, repo = GOV.split("/")
    loaded = lessons.load_dir(svc.governance.source, org, repo, svc.governance.source.resolve(org, repo, "main"))
    assert [x["needs"] for x in lessons.missing_context(loaded, "spec")] == [needs]


def test_a_record_the_person_named_is_proposed_when_the_drafter_would_skip(crowded, monkeypatch):
    eng, svc, _ = crowded
    drafter(svc, monkeypatch, cause="context", needs=[], skip=True)
    [(_, lesson)] = corrected(eng, svc, "This ignores ADR-CLN-9002.")
    assert lesson.needs == ("ADR-CLN-9002",)


def test_with_the_selector_off_a_correction_is_learned_from_as_before(crowded):
    eng, svc, _ = crowded
    turn_on(svc, selector=False)
    [(_, lesson)] = corrected(eng, svc, "This ignores ADR-CLN-9002.")
    assert lesson.cause == "prompt" and lesson.needs == ()
