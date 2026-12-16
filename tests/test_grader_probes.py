"""ADR 0018 (T-206): critic probes and the sampled judge, on a budget, and the floor's effect in the tool."""

from __future__ import annotations

from types import SimpleNamespace

from fastapi.testclient import TestClient
from test_api import SECRET

from valxel_sdlc import safe_mode
from valxel_sdlc.api.app import create_app
from valxel_sdlc.eval_case import EvalCase
from valxel_sdlc.grader import feed, probes, production
from valxel_sdlc.web.auth import AuthConfig

KEY = "ab" * 32
DOC = "# Spec\n## Goals\nFarmers see yields.\n## Errors\nIf the sensor is down, say so.\n## Assumptions\nNone.\n"


def _critic(catches: bool):
    def critic(services, case, content):
        missing = "## Errors" not in content
        met = not (missing and catches)
        item = {"id": "errors", "met": met, "located": "" if met else "missing"}
        return SimpleNamespace(passed=met, items=[item])
    return critic


def _case(i: int, decision: str = "approve") -> EvalCase:
    return EvalCase(id=f"c{i}", product_id="FARM", feature_id=f"F{i}", phase="spec", data_class="general",
                    at="2026-12-01T00:00:00", config_version="", ctx={}, output=DOC, status="passed",
                    label={"decision": decision})


def test_a_planted_defect_removes_the_section_and_the_critic_is_scored_on_it():
    d = next(x for x in probes.defects("spec") if x["item"] == "errors")
    assert "## Errors" not in probes.plant(DOC, d) and "## Goals" in probes.plant(DOC, d)
    assert probes.plant("# Spec\n## Goals\nx\n", d) is None  # no such section: skipped
    caught = probes.probe(None, _case(1), d, critic=_critic(True))
    assert caught["caught"] and caught["located"] and not caught["invented_location"]
    missed = probes.probe(None, _case(1), d, critic=_critic(False))
    assert not missed["caught"] and not missed["located"]
    assert probes.probe(None, _case(1), None, critic=_critic(True)) == {
        "kind": "critic", "phase": "spec", "case_id": "c1", "product_id": "FARM", "defect": None, "rejected": False}
    assert probes.judge(None, _case(1, "revise"), critic=_critic(True))["critic_agrees"] is False


def test_the_grader_probes_a_sample_within_its_daily_budget_and_flags_a_critic_below_floor(tmp_path):
    from valxel_sdlc import evals

    store = evals.InMemoryEvalStore()
    for i in range(40):
        store.capture(_case(i))
        store.label(f"F{i}", "spec", {"decision": "approve"})
    k = bytes.fromhex(KEY)
    floors: list[dict] = []
    calls = {"n": 0}

    def counted(fn):
        def wrapped(*a, **kw):
            calls["n"] += 1
            return fn(*a, **kw)
        return wrapped

    critic = _critic(False)  # it misses every planted defect
    kw = dict(fetch=lambda b, a, key: feed.page(store, a), send=lambda *a: [], send_floors=lambda b, below, key:
              floors.append(below), services=object(), percent=100.0, calls_per_day=30, floor=0.8, today="2026-12-16",
              probe=counted(lambda s, c, d: probes.probe(s, c, d, critic=critic)),
              judge=counted(lambda s, c: probes.judge(s, c, critic=critic)))
    out = production.run_once("http://tool", k, production.DirStore(tmp_path), **kw)
    assert calls["n"] <= 30  # the day's budget
    spec = out["critic"]["FARM/spec"]
    assert spec["planted"] >= 8 and spec["recall"] == 0.0 and spec["agreement"] == 1.0
    assert floors[-1] == {"FARM/spec": 0.0} and out["below_floor"] == {"FARM/spec": 0.0}
    production.run_once("http://tool", k, production.DirStore(tmp_path), **kw)
    assert calls["n"] <= 30  # nothing new, and today's budget is spent

    missed = out["causes"]["grader"]  # every probe miss is a proposed case, guessed as the critic's (grader)
    assert missed["cases"] == spec["planted"] and missed["settled"] == 0
    assert missed["where"] == {"FARM/spec": spec["planted"]}


def test_a_persons_ruling_settles_the_cause_and_a_rejected_case_isnt_a_failure():
    state: dict = {}
    base = {**_case(0, "revise").as_dict(), "status": "passed"}
    for i in (1, 2, 3):
        production.take(state, {**base, "id": f"c{i}"})  # the critic passed what people sent back
    assert production.causes(state) == {"grader": {"cases": 3, "settled": 0, "where": {"FARM/spec": 3}}}
    production.take(state, {**base, "id": "c1", "curation": {"decision": "accept", "cause": "prompt"}})
    production.take(state, {**base, "id": "c2", "curation": {"decision": "reject", "reason": "stub"}})
    assert production.causes(state) == {"grader": {"cases": 1, "settled": 0, "where": {"FARM/spec": 1}},
                                        "prompt": {"cases": 1, "settled": 1, "where": {"FARM/spec": 1}}}


def test_a_critic_below_floor_adds_scrutiny_in_the_tool(engine, monkeypatch):
    monkeypatch.setenv("VALXEL_GRADER_KEY", KEY)
    auth = {"Authorization": "Bearer " + feed.token(bytes.fromhex(KEY))}
    assert not safe_mode.phase_on(engine.services, "FARM", "spec")
    with TestClient(create_app(engine, auth=AuthConfig(mode="dev", secret=SECRET), web_dist=None)) as c:
        assert c.post("/internal/grader/floors", json={"below": {"FARM/spec": 0.4}}).status_code == 401
        got = c.post("/internal/grader/floors", json={"below": {"FARM/spec": 0.4, "NOPE/spec": 0.1}}, headers=auth)
        assert got.json()["below"] == {"FARM/spec": 0.4}  # unknown products dropped
    assert safe_mode.phase_on(engine.services, "FARM", "spec")  # a second critic for that phase
    assert not safe_mode.phase_on(engine.services, "FARM", "design")
    assert safe_mode.below_floor(engine.services, "FARM", "spec") == 0.4
    from conftest import approve
    from test_confidence import KIND

    from valxel_sdlc.config import config_version

    for i in range(60):  # a clean history: without the floor, G2 would be a quick read
        engine.services.gate_outcomes.add({"product_id": "FARM", "feature_id": f"OLD-{i}", "gate": "g2", "kind": KIND,
                                           "config": config_version(engine.services.settings), "decision": "approve"})
    fid = engine.start(product_id="FARM", title="Soil sensor import")["feature_id"]
    approve(engine, fid, "g1")
    [g2] = [p for p in engine.pending(fid) if p.get("gate") == "g2"]
    assert g2["confidence"]["quick_read"] is False and "caught 40% of planted defects" in g2["confidence"]["says"]


def test_the_governance_canary_share_is_counted_apart_and_its_floor_is_the_products():
    state: dict = {}
    canary = {**_case(1).as_dict(), "ctx": {"governance_variant": "canary"}}
    production.take(state, canary)
    production.take(state, _case(2).as_dict())
    assert set(state["metrics"]) == {"FARM/spec", "FARM/spec@canary"}
    state["probes"] = {"FARM/spec@canary": {"planted": 20, "caught": 2}, "FARM/spec": {"planted": 20, "caught": 19}}
    assert production.below_floor(state, 0.8) == {"FARM/spec": 0.1}


def _triage(n: int, output: str, label: dict | None = None, **ctx) -> dict:
    return {"id": f"SHOP-INC-{n}:triage:1", "product_id": "SHOP", "feature_id": f"SHOP-INC-{n}", "phase": "triage",
            "data_class": "general", "status": "passed", "output": output, "label": label or {},
            "ctx": {"component": "acme-shop/shop-checkout-api", **ctx}}


FLAG = "## Proposed actions\n- flag_off: SHOP-FEAT-7\n"
ROLL = "## Proposed actions\n- rollback: acme-shop/shop-checkout-api\n"
WAIT = "## Proposed actions\n- monitor: the payments provider is down; nothing of ours changed\n"
FIXED_BY_FLAG = {"decision": "recovered", "recovered": True,
                 "mitigations": [{"type": "flag_off", "target": "SHOP-FEAT-7"}]}
RECOVERED = {"decision": "recovered", "recovered": True, "mitigations": []}


def test_a_triage_is_graded_against_what_fixed_its_incident():
    assert production.rules(_triage(1, FLAG, FIXED_BY_FLAG)) == []
    assert production.rules(_triage(2, ROLL, FIXED_BY_FLAG)) == ["wrong_first_action"]
    assert production.rules(_triage(3, ROLL, RECOVERED)) == ["needless_action"]
    assert production.rules(_triage(4, WAIT, FIXED_BY_FLAG)) == ["missed_action"]
    assert production.rules(_triage(5, WAIT, {"decision": "unresolved", "recovered": False})) == []  # no truth
    assert production.rules(_triage(6, FLAG, unverified=["flag_off SHOP-FEAT-99"])) == ["unverified_target"]


def test_triage_failures_are_proposed_counted_and_never_probed():
    state: dict = {}
    for case in (_triage(1, FLAG, FIXED_BY_FLAG), _triage(2, ROLL, FIXED_BY_FLAG),
                 _triage(4, WAIT, FIXED_BY_FLAG, incident={"analysis": {"status": "failed"}, "traced": []}),
                 _triage(7, WAIT, FIXED_BY_FLAG, incident={"analysis": {"status": "completed"}})):
        production.take(state, case)
    got = production.report(state)["metrics"]["SHOP/triage"]
    assert got["right_first_rate"] == 0.25 and got["wrong_first_action"] == 1 and got["missed_action"] == 2
    assert {p["case_id"]: p["cause"] for p in state["proposals"]} == {
        "SHOP-INC-2:triage:1": "", "SHOP-INC-4:triage:1": "context", "SHOP-INC-7:triage:1": ""}
    calls = {"n": 0}
    production.probe_case(state, _triage(1, FLAG, FIXED_BY_FLAG), object(), {}, 100.0,
                          probe=lambda *a: calls.update(n=calls["n"] + 1), judge=lambda *a: calls.update(n=1))
    assert calls["n"] == 0  # no critic in triage to probe


def test_triage_is_reported_per_kind_of_failure():
    state: dict = {}
    production.take(state, _triage(1, FLAG, {**FIXED_BY_FLAG, "kind": "feature_flag"}))
    production.take(state, _triage(2, ROLL, {**FIXED_BY_FLAG, "kind": "feature_flag"}))
    production.take(state, _triage(3, WAIT, {**RECOVERED, "kind": "dependency"}))
    assert production.report(state)["metrics"]["SHOP/triage"]["by_kind"] == {
        "dependency": {"cases": 1, "right_first_rate": 1.0}, "feature_flag": {"cases": 2, "right_first_rate": 0.5}}
