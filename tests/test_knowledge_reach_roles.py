"""What each role is given for its task (ADR 0021, sections 2 to 4): evals/knowledge/reach.py holds the cases agreed
with their author; these are the ones around them."""

import json
import sys
from pathlib import Path

import pytest
import yaml
from test_knowledge import API, gov_root, make, until_gate  # noqa: F401 - gov_root is a fixture
from test_knowledge_selector import turn_on

from valxel_sdlc.evaluators.checks import run_checks
from valxel_sdlc.knowledge import links, owners
from valxel_sdlc.knowledge.selector import missed, select, task_of

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from evals.knowledge import reach as cases

TASK = {"title": "Refund a card", "repos": [cases.BILL]}


def ids(sel):
    return {x["id"] for x in sel.shown}


def test_every_agreed_case_passes():
    assert {n: r for n, r in cases.report().items() if not r["pass"]} == {}


def test_what_is_outside_is_counted_for_the_agent_and_listed_for_people():
    p = cases.clinic()
    sel = select(p, TASK, "coder", 12000)
    out = {x["id"] for x in sel.outside}
    assert "BR-CLN-5" in out and not out & ids(sel) and not sel.left_out
    assert f"{len(sel.outside)} of this product's records" in sel.text and "BR-CLN-5" not in sel.text


def test_an_operation_nobody_recorded_is_said_and_so_is_no_call_at_all():
    p = cases.clinic()
    p["links"][1]["note"] = "http POST /entries; http GET /gone"  # one of the two isn't in the API as it is now
    sel = select(p, TASK, "coder", 12000)
    assert {cases.POST, cases.GET} <= ids(sel) and f"Which operations of {cases.LEDGER}" in sel.text
    p["links"][1]["note"] = "http POST /entries"
    sel = select(p, TASK, "coder", 12000)
    assert cases.GET not in ids(sel) and "Which operations" not in sel.text
    p["links"] = []
    sel = select(p, TASK, "coder", 12000)
    assert cases.LEDGER not in ids(sel) and f"No record says what {cases.BILL} calls" in sel.text


def test_the_feature_s_own_design_adds_the_calls_it_introduces():
    hld = f"## Affected repos\n- {cases.BILL} (provider)\n## Endpoints\n- {cases.BILL}: project; calls stock\n"
    task = task_of({"title": "Refund", "parent_texts": {"HLD": hld}})
    sel = select(cases.clinic(), task, "coder", 12000)
    assert {cases.STOCK, f"{cases.STOCK} GET /boxes", cases.POST} <= ids(sel)


def test_another_products_caller_is_never_named():
    p = cases.clinic()
    p["links"].append(cases.edge("other/secret", cases.BILL, "POST /refunds"))
    for role in ("coder", "reviewer", "planner"):
        assert "other/secret" not in select(p, TASK, role, 12000).text


@pytest.mark.parametrize("broken", [{"errors": {"architecture": "TimeoutError"}},
                                    {"architecture": {"unreadable": [{"path": "rules/BR-1.yaml", "error": "bad"}]}},
                                    {"contracts": {"apis": {cases.LEDGER: {"error": "bad"}}}}])
def test_what_must_be_read_and_cant_be_stops_the_coder(broken):
    sel = select({**cases.clinic(), **broken}, TASK, "coder", 12000)
    assert sel.unresolved and "retry" in sel.why.lower()


def test_a_term_is_given_when_the_work_uses_it():
    p = cases.clinic()
    p["architecture"]["terms"] = [{"term": t, "meaning": "m"}
                                  for t in ("Refund", "Settlement reference", "Warehouse bay")]
    got = ids(select(p, TASK, "coder", 12000))
    assert {"Refund", "Settlement reference"} <= got and "Warehouse bay" not in got  # the second is in a rule


# --------------------------------------------------------------------------- a repo with several components

REPO, BILLING, MEMBERS = "clinic/core", "clinic/core/billing", "clinic/core/membership"


def split():
    return {"selector": True, "architecture": {"components": [BILLING, MEMBERS], "rules": [
        cases.rule("BR-1", BILLING, "Refunds"), cases.rule("BR-2", MEMBERS, "Renewals"),
        cases.rule("BR-3", REPO, "Everywhere in it"), cases.rule("BR-4", MEMBERS, "Shared", (BILLING,))]}}


def test_a_task_is_given_its_own_component_s_rules():
    got = ids(select(split(), {"title": "x", "components": [BILLING]}, "coder", 12000))
    assert got == {"BR-1", "BR-3", "BR-4"}
    # Whoever plans for the whole repo isn't asked which part, and is given every part's.
    got = ids(select(split(), {"title": "x", "repos": [REPO]}, "planner", 12000))
    assert got == {"BR-1", "BR-2", "BR-3", "BR-4"}
    assert task_of({"knowledge_task": {"repo": REPO, "component": BILLING}})["components"] == [BILLING]


@pytest.mark.parametrize("component, said", [(None, "names its `component`"), (BILLING, ""),
                                             (f"{REPO}/gone", "catalog.yaml"), ("clinic/web/app", "isn't in its repo")])
def test_the_planner_is_told_when_a_task_must_say_which(component, said):
    task = {"id": "TASK-1", "repo": REPO, **({"component": component} if component else {})}
    plan = f"```json\n{json.dumps({'tasks': [task]})}\n```"
    found = [f for f in run_checks("plan", plan, {"knowledge": split()}) if "omponent" in f]
    assert (len(found) == 1 and said in found[0]) if said else not found
    assert not [f for f in run_checks("plan", plan, {"knowledge": {**split(), "selector": False}}) if "omponent" in f]


def test_a_part_and_its_whole_repo_cant_both_keep_a_rule():
    said = {"owner": BILLING, "also": [REPO]}
    assert "the owner is the whole repo" in owners.wrong(said, {REPO}, {BILLING})


# --------------------------------------------------------------------------- from the running system


def test_every_operation_a_repo_calls_is_in_its_link(tmp_path, gov_root):  # noqa: F811
    _, svc = make(tmp_path, gov_root)
    gov = gov_root / "acme-clinic/cln-governance"
    bff = "acme-clinic/cln-bff"
    calls = [("a", "GET /fhir/Patient"), ("a", "POST /fhir/Patient"), ("b", "GET /fhir/Consent")]
    (gov / "catalog.yaml").write_text(yaml.safe_dump({"domain": "clinic", "components": [
        {"id": f"{bff}/{part}", "commit": "c", "consumes": [
            {"kind": "http", "name": op, "provider": f"{API}/app"} for at, op in calls if at == part]}
        for part in "ab"]}))
    links.rebuild(svc)
    turn_on(svc)
    [got] = [x for x in svc.knowledge.collect(svc.snapshot("CLN"))["links"] if x["type"] == "calls"]
    assert (got["from_id"], got["to_id"]) == (bff, API)
    assert got["note"] == "http GET /fhir/Patient; http POST /fhir/Patient; http GET /fhir/Consent"


def test_links_that_cant_be_read_are_named(tmp_path, gov_root):  # noqa: F811
    _, svc = make(tmp_path, gov_root)
    turn_on(svc)
    svc.knowledge_links.links = lambda products: 1 / 0
    p = svc.knowledge.collect(svc.snapshot("CLN"))
    assert "links" in p["errors"] and "links" in select(p, TASK, "coder", 12000).text


def test_a_record_outside_the_reach_can_still_be_what_was_missing(tmp_path, gov_root):  # noqa: F811
    """A `context` correction may be about one, or a wrong owner would never be found this way (section 5)."""
    eng, svc = make(tmp_path, gov_root)
    turn_on(svc)
    fid = eng.start(product_id="CLN", title="Consent capture at intake")["feature_id"]
    g4 = until_gate(eng, fid, "g4")
    eng.decide(fid, g4["interrupt_id"], {"decision": "approve", "approver": "maria"})
    state = eng._state(fid)
    outside = {x["id"] for r in svc.knowledge_selections.rows(fid) if r["phase"] == "plan" for x in r["outside"]}
    assert outside and outside <= {r.id for r in missed(svc, state, "plan", "planner")} | {
        x["id"] for r in svc.knowledge_selections.rows(fid) for x in r["shown"]}


# --------------------------------------------------------------------------- what may not be guessed (review of #456)


def test_an_unknown_operation_needs_the_whole_contract_or_the_work_stops():
    p = cases.clinic()
    p["links"][1]["note"] = ""
    p["contracts"]["apis"][cases.LEDGER]["operations"] = [f"GET /entries/{i}" for i in range(900)]
    held, roomy = (select(p, TASK, "coder", n) for n in (12000, 40000))
    assert held.unresolved and not roomy.unresolved
    assert len([x for x in roomy.shown if x["id"].startswith(f"{cases.LEDGER} ")]) == 900
    p["links"][1]["note"] = "GET /entries/7"
    assert not select(p, TASK, "coder", 12000).unresolved  # one known operation needs only itself


@pytest.mark.parametrize("links, changing, holds", [(True, [], True), (False, [cases.BILL], True), (False, [], False)])
def test_no_contract_at_all_stops_only_work_that_uses_one(links, changing, holds):
    p = {**cases.clinic(), "contracts": {}, "errors": {"contracts": "TimeoutError"}}
    if not links:
        p["links"] = []
    assert select(p, {**TASK, "changing": changing}, "coder", 12000).unresolved is holds


@pytest.mark.parametrize("component", ["clinic", "clinic/cor", "clinic/other", f"{REPO}/gone", [BILLING], {"a": 1}])
def test_a_component_that_isnt_one_of_the_repo_s_opens_nothing(component):
    p = split()
    p["architecture"]["rules"].append(cases.rule("BR-9", "clinic/other", "Not ours"))
    task = {"id": "TASK-1", "repo": REPO, "component": component, "why": "setup"}
    found = run_checks("plan", f"```json\n{json.dumps({'tasks': [task]})}\n```", {"knowledge": p})
    assert [f for f in found if "TASK-1: The task's component" in f]
    sel = select(p, task_of({"title": "x", "knowledge_task": task}), "coder", 12000)
    assert sel.unresolved and "The task's component" in sel.why and "BR-9" not in ids(sel)


def test_a_part_cant_be_trusted_without_the_catalog():
    p = split()
    p["architecture"]["components"] = None
    assert "can't be checked" in select(p, {"title": "x", "components": [BILLING]}, "coder", 12000).why


@pytest.mark.parametrize("role, kind", [("architect", "rules"), ("architect", "adrs"), ("spec", "rules"),
                                        ("spec", "terms")])
def test_what_the_whole_product_must_keep_is_required_before_a_component_is_known(role, kind):
    long, p = "detail " * 2500, cases.clinic()
    p["architecture"][kind] = {
        "rules": [{**cases.rule("BR-1", "product", "Audit every change"), "why": long}],
        "adrs": [{"id": "ADR-1", "title": "Audit", "decision": long, "status": "accepted", "owner": "product",
                  "repos": []}],
        "terms": [{"term": "KYC", "meaning": long}]}[kind]
    task = task_of({"title": "Refund"})
    assert select(p, task, role, 12000).unresolved and not select(p, task, role, 60000).unresolved
    assert not select(p, task, "discovery", 12000).unresolved


def test_no_model_is_called_while_a_caller_s_contract_cant_be_read(tmp_path, gov_root):  # noqa: F811
    from test_knowledge_selector import spy

    eng, svc = make(tmp_path, gov_root)
    turn_on(svc)
    fid = eng.start(product_id="CLN", title="Consent capture at intake")["feature_id"]
    g4 = until_gate(eng, fid, "g4")
    inner, prompts = svc.knowledge.collect, spy(svc)
    svc.knowledge.collect = lambda snap, **kw: {**inner(snap, **kw), "contracts": {},
                                                "errors": {"contracts": "Timeout"}}
    eng.decide(fid, g4["interrupt_id"], {"decision": "approve", "approver": "maria"})
    [stopped] = [p for p in eng.pending(fid) if p["type"] == "escalation"]
    assert stopped["phase"] == "plan" and "API contracts couldn't be read" in stopped["reason"]
    assert not [r for _, r, _ in prompts if r in ("planner", "coder", "reviewer")]
    svc.knowledge.collect = inner
    eng.decide(fid, stopped["interrupt_id"], {"decision": "retry", "approver": "maria"})
    assert [r for _, r, _ in prompts if r == "planner"]
