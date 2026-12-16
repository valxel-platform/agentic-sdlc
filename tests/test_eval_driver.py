"""ADR 0018 (T-203): seeding and the test approver exist only in a throwaway eval install."""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from valxel_sdlc import eval_install as isolation
from valxel_sdlc import strict
from valxel_sdlc.api.app import create_app
from valxel_sdlc.grader import driver, feed
from valxel_sdlc.web.auth import AuthConfig

KEY = "ab" * 32
EVAL = {"VALXEL_EVAL_INSTALL": "staging", "VALXEL_DELIVERY": "stub"}


def test_all_three_conditions_or_no_seeding():
    assert isolation.allowed(EVAL)
    assert "isn't an eval install" in isolation.why_not({**EVAL, "VALXEL_EVAL_INSTALL": "production"})
    assert "VALXEL_DELIVERY must be stub" in isolation.why_not({**EVAL, "VALXEL_DELIVERY": "live"})
    for sink in ("VALXEL_AUDIT_SINK", "VALXEL_AUDIT_KAFKA_BOOTSTRAP", "VALXEL_AUDIT_ANCHOR_BUCKET"):
        assert sink in isolation.why_not({**EVAL, sink: "x"})


def test_strict_mode_refuses_an_install_that_says_it_is_an_eval_one(services):
    assert any("VALXEL_EVAL_INSTALL is set" in p
               for p in strict.stand_ins(services, auth_mode="github", env={"VALXEL_EVAL_INSTALL": "staging"}))


def test_the_engine_and_the_seed_node_refuse_a_seed_outside_an_eval_install(engine, monkeypatch):
    monkeypatch.delenv("VALXEL_EVAL_INSTALL", raising=False)
    with pytest.raises(PermissionError, match="can't be seeded here"):
        engine.create(product_id="FARM", title="x", eval_seed={"phase": "spec"})


def _client(engine):
    return TestClient(create_app(engine, auth=AuthConfig(mode="dev", secret="s" * 32), web_dist=None))


def test_the_drivers_routes_arent_there_outside_an_eval_install_or_for_anyone_else(engine, monkeypatch):
    monkeypatch.setenv("VALXEL_GRADER_KEY", KEY)
    auth = {"Authorization": "Bearer " + feed.token(bytes.fromhex(KEY))}
    with _client(engine) as c:
        monkeypatch.delenv("VALXEL_EVAL_INSTALL", raising=False)
        assert c.post("/internal/evals/features", json={"product_id": "FARM"}, headers=auth).status_code == 404
        for k, v in EVAL.items():
            monkeypatch.setenv(k, v)
        assert c.post("/internal/evals/features", json={"product_id": "FARM"}).status_code == 401
        assert c.post("/internal/evals/features/FARM-FEAT-1/drive", json={}).status_code == 401


def test_a_seeded_case_runs_from_its_phase_and_the_test_approver_decides_as_people_did(engine, monkeypatch):
    for k, v in {**EVAL, "VALXEL_GRADER_KEY": KEY}.items():
        monkeypatch.setenv(k, v)
    case = {"id": "case-1", "product_id": "FARM", "phase": "spec",
            "ctx": {"description": "Farmers see yields", "parent_texts": {"OPP": "# Brief\n\nFarmers see yields."}},
            "label": {"decision": "approve"}}
    seed = driver.seed_for(case)
    assert seed["gates"] == ["g1"] and seed["before"] == ["discovery"] and "OPP" in seed["artifacts"]
    assert driver.decisions_for(case) == {"g2": [{"decision": "approve"}]}
    auth = {"Authorization": "Bearer " + feed.token(bytes.fromhex(KEY))}
    with _client(engine) as c:
        r = c.post("/internal/evals/features", json={"product_id": "FARM", "title": "eval", "seed": seed}, headers=auth)
        assert r.status_code == 201
        fid = r.json()["feature_id"]
        for _ in range(300):  # a background run; under a loaded test machine it can take a while
            c.post(f"/internal/evals/features/{fid}/drive", json={"decisions": driver.decisions_for(case),
                                                                         "max_steps": 1}, headers=auth).json()
            try:
                decided = [d for d in engine.view(fid).get("gate_decisions") or [] if d.get("gate") == "g2"]
            except KeyError:  # its first state isn't saved yet
                decided = []
            if decided and not engine.is_running(fid):  # settled: nothing runs on after the test's settings go
                break
            time.sleep(0.1)
    view = engine.view(fid)
    g1 = [d for d in view["gate_decisions"] if d["gate"] == "g1"]
    assert g1 and g1[0]["approver"] == isolation.DRIVER  # seeded: discovery never ran
    assert decided and decided[0]["approver"] == isolation.TEST_APPROVER
    assert driver.seed_for({"phase": "discovery"}) is None and driver.seed_for({"phase": "build"}) is None



def test_a_feature_still_running_is_polled_again_not_decided(engine, monkeypatch):
    """A drive call that lands while the last decision's run is still going waits, as a person would."""
    for k, v in {**EVAL, "VALXEL_GRADER_KEY": KEY}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(engine, "is_running", lambda fid: True)
    monkeypatch.setattr(engine, "auto_drive", lambda *a, **kw: pytest.fail("decided while running"))
    auth = {"Authorization": "Bearer " + feed.token(bytes.fromhex(KEY))}
    with _client(engine) as c:
        got = c.post("/internal/evals/features/FARM-FEAT-1/drive", json={}, headers=auth).json()
    assert got["status"] == "running" and got["pending"]  # the driver sleeps and asks again
