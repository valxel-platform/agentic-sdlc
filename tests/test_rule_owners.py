"""Every rule and decision has one owner (ADR 0021, section 1): the design names it, G4 approves it, the release
records it, and the record binds its owner instead of every repo the feature touched."""

import pytest
import yaml
from test_business_rules import GOV, ONE, at, made, pack, rules_pr, start  # noqa: F401

from valxel_sdlc.evaluators.checks import run_checks
from valxel_sdlc.knowledge import owners, rules
from valxel_sdlc.knowledge.record import parse_adr, render_adr
from valxel_sdlc.knowledge.selector import records

API, BFF, WEB = "acme-clinic/cln-intake-api", "acme-clinic/cln-bff", "acme-clinic/cln-web"
REPOS = {API, BFF, WEB}
PRD = f"## Business rules\n- BR-CLN-FEAT-1-1: {ONE} (AC-1)\n"


def hld(*lines, adr=""):
    return (f"## ADRs\n- ADR-CLN-FEAT-1-1: Keep it in one table\n{adr}## Rule owners\n" + "\n".join(lines)
            + f"\n## Affected repos\n- {API} (provider)\n- {WEB} (consumer)\n")


def file(owner="", repos=(), i="BR-CLN-1", **applies):
    return yaml.safe_dump({"id": i, "statement": ONE, "status": "in_force",
                           "applies_to": {**({"owner": owner} if owner else {}), "repos": list(repos), **applies}})


def released(eng, svc, monkeypatch, owner=API, *more):
    """One feature through release; its architect names `owner` for its rule, or nobody, and `more` after it."""
    from valxel_sdlc.agents import templates
    from valxel_sdlc.evaluators import checks

    monkeypatch.setattr(templates, "_owner_lines", lambda ctx, provider:
                        [f"- BR-{ctx['feature_id']}-1: {o}" for o in (owner, *more) if o])
    if owner != API or more:  # as a person's own edit at G4 would: nothing checks that one
        monkeypatch.setitem(checks.CHECKS, "architecture", lambda text, ctx: [])
    fid = start(eng)
    g4 = at(eng, fid, "g4")
    return fid, g4, eng.auto_drive(fid, approver="maria")


def test_the_release_records_the_owner_g4_approved_not_every_repo_touched(made, monkeypatch):  # noqa: F811
    eng, svc, _ = made
    fid, g4, view = released(eng, svc, monkeypatch)
    rows = {r["id"]: r for r in g4["design_review"]["owners"]}
    assert rows[f"BR-{fid}-1"] | {"title": ""} == {
        "id": f"BR-{fid}-1", "title": "", "owner": API, "also": [], "problem": "", "gap": "",
        "evidence": "changed by this design"}
    assert view["status"] == "done" and rules_pr(svc)[0]["state"] == "merged"
    got = yaml.safe_load(svc.github.files[(GOV, "main", f"rules/BR-{fid}-1.yaml")])["applies_to"]
    assert got["owner"] == API and "repos" not in got
    adr = next(v for (_, _, p), v in svc.github.files.items() if p.endswith(f"decisions/ADR-{fid}-1.md"))
    assert (parse_adr(adr)["owner"], parse_adr(adr)["repos"]) == (API, [API])


def test_other_features_see_the_owner_while_it_is_in_flight(made, monkeypatch):  # noqa: F811
    eng, svc, _ = made
    fid = start(eng)
    g4 = at(eng, fid, "g4")
    assert svc.catalog.rules("CLN")[0]["rules"][0]["repos"] == []  # nobody knows the components at G2
    eng.decide(fid, g4["interrupt_id"], {"decision": "approve", "approver": "maria"})
    [r] = svc.catalog.rules("CLN")[0]["rules"]
    assert (r["owner"], r["repos"]) == (API, [API])


def test_without_an_owner_a_rule_binds_what_it_always_did(made, monkeypatch):  # noqa: F811
    eng, svc, _ = made
    fid, g4, view = released(eng, svc, monkeypatch, owner="")
    [row] = [r for r in g4["design_review"]["owners"] if r["id"].startswith("BR-")]
    assert "no owner" in row["gap"] and view["status"] == "done"
    got = yaml.safe_load(svc.github.files[(GOV, "main", f"rules/BR-{fid}-1.yaml")])["applies_to"]
    assert "owner" not in got and API in got["repos"] and len(got["repos"]) > 1


@pytest.mark.parametrize("lines, said", [
    (["acme-pay/pay-api"], "isn't one of this product's repos"),
    ([f"{API}/fake"], "isn't a component in the product's catalog.yaml"),
    ([f"{API}; also {API}/fake"], "isn't a component in the product's catalog.yaml"),
    (["product", API], "more than one owner line"), ([API, "product"], "more than one owner line"),
    ([f"{API}\n## Rule owners", "product"], "more than one owner line"),
    (["product\n## 9. Rule owners", API], "more than one owner line")])
def test_an_owner_that_doesnt_hold_is_never_merged_without_a_person(made, monkeypatch, lines, said):  # noqa: F811
    eng, svc, _ = made
    fid, g4, view = released(eng, svc, monkeypatch, *lines)
    [row] = [r for r in g4["design_review"]["owners"] if r["id"].startswith("BR-")]
    assert said in row["problem"]
    [flying] = [r for e in svc.catalog.rules("CLN") for r in e["rules"] if r["id"] == f"BR-{fid}-1"]
    assert flying["owner"] == "" and API in flying["repos"]  # the binding it had before owners
    [pr] = rules_pr(svc)
    assert pr["state"] == "open" and "owner can't be recorded" in pr["body"] and said in pr["body"]
    assert view["status"] == "done"  # the release itself isn't held


@pytest.mark.parametrize("line, said", [
    (f"- BR-CLN-FEAT-1-1: {API}", ""),
    (f"- BR-CLN-FEAT-1-1: `{API}`; also {BFF} (it checks first)", ""),
    ("- BR-CLN-FEAT-1-1: product", ""),
    (f"- BR\u2011CLN\u2011FEAT\u20111\u20111: {API}", ""),
    (f"- BR-CLN-FEAT-1-1: {API}/refunds", ""),
    (f"- BR-CLN-FEAT-1-1: {API}/unheard-of", "isn't a component in the product's catalog.yaml"),
    ("- BR-CLN-FEAT-1-1: cln-intake-api", "isn't 'product' or a component"),
    ("- BR-CLN-FEAT-1-1:", "isn't 'product' or a component"),
    ("- BR-CLN-FEAT-1-1: acme-pay/pay-api", "isn't one of this product's repos"),
    (f"- BR-CLN-FEAT-1-1: {API}; also acme-pay/pay-api", "acme-pay/pay-api isn't one of this product's repos"),
    (f"- BR-CLN-FEAT-1-1: product; also {API}", "name nothing else beside 'product'"),
    (f"- BR-CLN-FEAT-1-1: product\n- BR-CLN-FEAT-1-1: {API}", "more than one owner line"),
    (f"- BR-CLN-FEAT-1-1: {API}\n- BR-CLN-FEAT-1-1: product", "more than one owner line"),
    (f"- BR-CLN-FEAT-1-1: {API}\n- BR-CLN-FEAT-1-1: {API} (the same)", ""),
    ("- BR-CLN-FEAT-1-1: domain:billing", "no domains yet"),
    ("- None", "say who keeps BR-CLN-FEAT-1-1"),
    (f"- BR-CLN-FEAT-1-1: {API}\n- BR-CLN-FEAT-9-1: {API}", "no new rule with this id")])
def test_what_an_owner_may_be(line, said):
    p = pack()
    p["architecture"]["components"] = [f"{API}/refunds"]
    found = owners.problems(hld(line), PRD, p, REPOS)
    assert (len(found) == 1 and said in found[0]) if said else found == []


@pytest.mark.parametrize("first, second", [("product", API), (API, "product")])
@pytest.mark.parametrize("heading", ["## ADRs", "## 7. **ADRs**"])
def test_a_repeated_section_is_read_too(first, second, heading):
    adr = "- ADR-CLN-FEAT-1-1: Keep it in one table\n    owner: "
    text = f"## ADRs\n{adr}{first}\n## Rule owners\n- None\n{heading}\n{adr}{second}\n"
    got = owners.decide(text, REPOS, set())
    assert got["owners"] == {} and "more than one owner line" in got["refused"]["ADR-CLN-FEAT-1-1"]


def test_other_repeated_sections_are_still_read_once():
    """A second one can't replace what the first one was found wrong for."""
    prd = ("## Goals\n- G1: x\n## Acceptance criteria\n- AC-1 (G9): invalid\n"
           "## Acceptance criteria\n- AC-1 (G1): Given a form when submitted then save consent\n")
    found = run_checks("spec", prd, {"feature_id": "CLN-FEAT-1"})
    assert any("AC-1 is not testable" in f for f in found) and any("AC-1 serves G9" in f for f in found)


def test_a_decision_only_in_a_repeated_section_is_pointed_out():
    text = hld(f"- BR-CLN-FEAT-1-1: {API}") + f"## ADRs\n- ADR-CLN-FEAT-1-2: Another\n    owner: {API}\n"
    [found] = owners.problems(text, PRD, pack(), REPOS)
    assert "ADR-CLN-FEAT-1-2" in found and "first ADRs section" in found


def test_the_architect_is_told_and_only_when_the_rules_could_be_read():
    ctx = {"feature_id": "CLN-FEAT-1", "repos": [{"name": API, "role": "provider"}], "parent_texts": {"PRD": PRD},
           "knowledge": pack()}
    said = "Rule owners: say who keeps BR-CLN-FEAT-1-1"
    assert any(f.startswith(said) for f in run_checks("architecture", hld("- None"), ctx))
    del ctx["knowledge"]["architecture"]["rules"]
    assert not any(f.startswith("Rule owners") for f in run_checks("architecture", hld("- None"), ctx))


def test_g4_shows_what_a_person_should_weigh():
    p = pack(file("acme-clinic/cln-bff", i="BR-CLN-1"), file(repos=[API, WEB], i="BR-CLN-2"))
    prd = f"## Business rules\n- BR-CLN-FEAT-1-1: {ONE} (AC-1). Supersedes BR-CLN-1\n- Relies on BR-CLN-2\n"
    rows = {r["id"]: r for r in owners.review(hld(f"- BR-CLN-FEAT-1-1: {BFF}"), prd, p, REPOS)}
    assert rows["BR-CLN-FEAT-1-1"]["evidence"] == "not changed by this design"
    assert rows["BR-CLN-2"]["gap"] == "in the record without an owner: it binds cln-intake-api, cln-web"
    assert "no owner" in rows["ADR-CLN-FEAT-1-1"]["gap"]
    moved = owners.review(hld(f"- BR-CLN-FEAT-1-1: {API}"), prd, p, REPOS)[0]["evidence"]
    assert moved == f"changed by this design; the rule it replaces was {BFF}'s"


@pytest.mark.parametrize("owner, repos, binds", [
    ("", [], []), ("", [API, WEB], [API, WEB]), (API, [], [API]), (API, [WEB, API], [API, WEB]),
    (f"{API}/refunds", [], [API]), ("product", [API], []), ("domain:billing", [], [])])
def test_what_a_record_binds(owner, repos, binds):
    assert rules.parse_rule(file(owner, repos), "rules/BR-CLN-1.yaml")["repos"] == binds
    adr = {"id": "ADR-CLN-1", "title": "t", "status": "accepted", "owner": owner, "repos": repos}
    assert parse_adr(render_adr(adr))["repos"] == binds


def test_an_owner_nobody_can_place_makes_the_file_unreadable_not_product_wide():
    with pytest.raises(ValueError, match="owner"):
        rules.parse_rule(file("whoever"), "rules/BR-CLN-1.yaml")


def test_only_the_owners_work_is_bound():
    p, task = pack(file(API, i="BR-CLN-1"), file("product", i="BR-CLN-2")), {"title": "", "description": ""}

    def bound(repo):
        return {r.id for r in records(p, {**task, "repos": [repo]}) if r.always}

    assert (bound(API), bound(WEB)) == ({"BR-CLN-1", "BR-CLN-2"}, {"BR-CLN-2"})


@pytest.mark.parametrize("first, second", [("product", API), (API, "product")])
def test_a_decision_named_for_two_owners_keeps_neither(first, second):
    text = hld(f"- BR-CLN-FEAT-1-1: {API}", adr=f"    owner: {first}\n    owner: {second}\n")
    assert "more than one owner line" in owners.problems(text, PRD, pack(), REPOS)[0]
    got = owners.decide(text, REPOS, set())
    assert list(got["owners"]) == ["BR-CLN-FEAT-1-1"] and list(got["refused"]) == ["ADR-CLN-FEAT-1-1"]


def test_a_part_is_refused_when_the_catalog_cant_be_read():
    got = owners.decide(hld(f"- BR-CLN-FEAT-1-1: {API}/refunds"), REPOS, None)
    assert got["owners"] == {} and "couldn't be read" in got["refused"]["BR-CLN-FEAT-1-1"]


def test_a_decision_g4_refused_an_owner_for_says_so_in_its_pull_request(made, monkeypatch):  # noqa: F811
    from valxel_sdlc.knowledge.writeback import propose_record_update

    eng, svc, _ = made
    released(eng, svc, monkeypatch)
    state = {"feature_id": "CLN-FEAT-9", "title": "t", "product_id": "CLN",
             "rules": owners.decide(hld("- None", adr=f"    owner: {API}/fake\n"), REPOS, set())}
    text = hld("- None", adr=f"    owner: {API}/fake\n").replace("ADR-CLN-FEAT-1-1", "ADR-CLN-FEAT-9-1")
    state["rules"]["refused"] = {"ADR-CLN-FEAT-9-1": state["rules"]["refused"]["ADR-CLN-FEAT-1-1"]}
    pr = propose_record_update(svc, state, text, {"adrs": [{"id": "ADR-CLN-FEAT-9-1", "title": "t"}], "contracts": []})
    body = next(p["body"] for p in svc.github.prs.values() if p["url"] == pr["url"])
    assert "ADR-CLN-FEAT-9-1's owner can't be recorded" in body


@pytest.mark.parametrize("owner, gap", [("org/typo", "isn't one of this product's repos"), (API, ""),
                                        (f"{API}/gone", "isn't a component"), ("product", "")])
def test_a_recorded_owner_nobody_can_place_is_a_named_gap(made, owner, gap):  # noqa: F811
    _, svc, gov = made
    (gov / "rules").mkdir(exist_ok=True)
    (gov / "rules" / "BR-CLN-7.yaml").write_text(file(owner, i="BR-CLN-7"))
    got = svc.knowledge.collect(svc.snapshot("CLN"), only=("architecture",))["architecture"]
    assert [u["path"] for u in got["unreadable"]] == (["rules/BR-CLN-7.yaml"] if gap else [])
    assert not gap or gap in got["unreadable"][0]["error"]
    assert "BR-CLN-7" in {r["id"] for r in got["rules"]}  # and it is still shown
