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


def released(eng, svc, monkeypatch, owner=API):
    """One feature through release; its architect names `owner` for its rule, or nobody."""
    from valxel_sdlc.agents import templates
    from valxel_sdlc.evaluators import checks

    monkeypatch.setattr(templates, "_owner_lines", lambda ctx, provider:
                        [f"- BR-{ctx['feature_id']}-1: {owner}"] if owner else [])
    if owner != API:  # as a person's own edit at G4 would: nothing checks that one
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


def test_an_owner_that_isnt_the_products_is_never_merged_without_a_person(made, monkeypatch):  # noqa: F811
    eng, svc, _ = made
    _, g4, view = released(eng, svc, monkeypatch, owner="acme-pay/pay-api")
    [row] = [r for r in g4["design_review"]["owners"] if r["id"].startswith("BR-")]
    assert "isn't one of this product's repos" in row["problem"]
    [pr] = rules_pr(svc)
    assert pr["state"] == "open" and "owner can't be recorded" in pr["body"]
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
    ("- BR-CLN-FEAT-1-1: domain:billing", "no domains yet"),
    ("- None", "say who keeps BR-CLN-FEAT-1-1"),
    (f"- BR-CLN-FEAT-1-1: {API}\n- BR-CLN-FEAT-9-1: {API}", "no new rule with this id")])
def test_what_an_owner_may_be(line, said):
    p = pack()
    p["architecture"]["components"] = [f"{API}/refunds"]
    found = owners.problems(hld(line), PRD, p, REPOS)
    assert (len(found) == 1 and said in found[0]) if said else found == []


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
