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
