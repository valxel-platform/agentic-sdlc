"""Who decides an open question is read again when it's decided: today's approvers, not the ones it opened with."""

import dataclasses

import pytest
from fastapi.testclient import TestClient
from test_api import sign_in, wait_idle

from valxel_sdlc.api.app import create_app
from valxel_sdlc.governance import GovernanceError
from valxel_sdlc.web.auth import AuthConfig


@pytest.fixture
def governed(engine, monkeypatch):
    """product.yaml's approvers, changed as a merged governance pull request would."""
    real, now = engine.services.snapshot, {}

    def snapshot(pid, pins=None):
        if now.get("down"):
            raise GovernanceError("GitHub 502")
        snap = real(pid, pins)
        product = dataclasses.replace(snap.product, approvers={**snap.product.approvers, **now.get("approvers", {})})
        return dataclasses.replace(snap, product=product)

    monkeypatch.setattr(engine.services, "snapshot", snapshot)
    return now


@pytest.fixture
def client(engine):
    with TestClient(create_app(engine, auth=AuthConfig(mode="dev", secret="x" * 40), web_dist=None)) as c:
        yield c


def decide(client, fid, item, who, decision="approve"):
    sign_in(client, who, orgs=["acme-farm"])
    return client.post(f"/api/features/{fid}/decisions/{item['interrupt_id']}", json={"decision": decision})


def test_someone_removed_while_a_gate_is_open_cant_decide_it_and_their_replacement_can(engine, client, governed):
    governed["approvers"] = {"g1": ["ravi"]}
    fid = engine.start(product_id="FARM", title="Pest report", created_by="ann")["feature_id"]
    [g1] = engine.pending(fid)
    assert g1["approvers"] == ["ravi"]
    governed["approvers"] = {"g1": ["maria"]}
    assert engine.pending(fid)[0]["approvers"] == ["ravi"]  # a page may be minutes old
    assert decide(client, fid, g1, "ravi").status_code == 403  # a decision never is
    assert engine.pending(fid)[0]["approvers"] == ["maria"]  # and what it read shows from then on
    assert decide(client, fid, g1, "maria").status_code == 202
    wait_idle(engine, fid)


def test_a_batch_approval_and_an_escalation_go_by_todays_approvers_too(engine, client, governed):
    governed["approvers"] = {"g1": ["ravi"]}
    fid = engine.start(product_id="FARM", title="Pest report", created_by="ann")["feature_id"]
    [g1] = engine.pending(fid)
    governed["approvers"] = {"g1": ["maria"]}
    sign_in(client, "ravi", orgs=["acme-farm"])
    r = client.post("/api/inbox/approve", json={"items": [{"feature_id": fid, "interrupt_id": g1["interrupt_id"]}]})
    assert r.json()["approved"] == []
    state = engine._state(fid)
    stuck = {"type": "escalation", "phase": "spec", "product_id": "FARM", "interrupt_id": "x"}
    governed["approvers"] = {"g2": ["lena"], "g3": ["dee"], "g4": ["arch"]}
    assert engine.with_approvers(fid, [stuck], state, fresh=True)[0]["approvers"] == ["lena"]
    fit = {**stuck, "phase": "fit", "approvers": ["ravi"]}
    assert engine.with_approvers(fid, [fit], state, fresh=True)[0]["approvers"] == ["arch", "dee"]


def test_who_may_release_with_gaps_is_read_again(engine, governed):
    fid = engine.start(product_id="FARM", title="Pest report", created_by="ann")["feature_id"]
    governed["approvers"] = {"traceability": ["qa-lead"]}
    g6 = {"type": "gate", "gate": "g6", "lane": "FARM", "product_id": "FARM", "approvers": ["ravi"],
          "traceability": {"blocks": True, "override_approvers": ["ravi"]}}
    [now] = engine.with_approvers(fid, [g6], engine._state(fid), fresh=True)
    assert now["traceability"] == {"blocks": True, "override_approvers": ["qa-lead"]}
    assert g6["traceability"]["override_approvers"] == ["ravi"]  # the checkpoint's own packet isn't touched


def test_when_governance_cant_be_read_pages_still_show_and_decisions_wait(engine, client, governed):
    governed["approvers"] = {"g1": ["ravi"]}
    fid = engine.start(product_id="FARM", title="Pest report", created_by="ann")["feature_id"]
    [g1] = engine.pending(fid)
    governed["down"] = True
    engine._governance_now.clear()
    assert engine.pending(fid)[0]["approvers"] == ["ravi"]
    assert decide(client, fid, g1, "ravi").status_code == 503
    governed["down"] = False
    assert decide(client, fid, g1, "ravi").status_code == 202  # at once, not after the page's five minutes
    wait_idle(engine, fid)
