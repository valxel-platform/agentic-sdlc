"""Step 10. Real program gates with local records and stubbed delivery."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from test_programs import gov_root  # noqa: F401
from test_roadmap import make

from valxel_sdlc.knowledge import links
from valxel_sdlc.roadmap import programs, sequence

API = "acme-shop/shop-checkout-api"
SPEC = (API, "main", "api/openapi.yaml")
CHANGE = {"contract": "checkout", "provider": "shop", "consumers": ["farm"], "breaking": True}
APPROVE = {"decision": "approve", "approver": "arch"}
RELEASE = {"decision": "approve", "approver": "rm"}
READY = {"status": "success", "releases": {"child": "release"}}


def spec(field="string", title="checkout"):
    return (
        f"openapi: 3.0.0\ninfo: {{title: {title}, version: 1.0.0}}\n"
        f"components: {{schemas: {{PrivateType: {{type: {field}}}}}}}\n"
    )


@pytest.fixture
def setup(tmp_path, gov_root, monkeypatch):  # noqa: F811
    _, svc = make(tmp_path, gov_root)
    svc.github.files[SPEC] = spec()
    svc.program_ask = Mock(return_value="child")
    monkeypatch.setenv("VALXEL_PROGRAM_ASSESSMENTS", "1")
    monkeypatch.setattr(programs, "_record", lambda *_: ({}, []))
    monkeypatch.setattr(programs, "lane_approvers", lambda *_: ["rm"])
    steps = sequence.steps_from([], [CHANGE])
    initial = {
        "workspace": "wrkspc-shared",
        "title": "Change",
        "program_id": "ESTATE-PRG-1",
        "product_id": "ESTATE",
        "steps": steps,
    }
    return svc, initial


def test_omitted_caller_from_domain_catalog_without_mapper(setup, gov_root, monkeypatch):  # noqa: F811
    svc, initial = setup
    (gov_root / "acme-farm/farm-governance/catalog.yaml").write_text(
        "domain: farm\ncomponents:\n- id: acme-farm/farm-field-api/app\n  consumes:\n"
        f"  - {{kind: http, name: private-route, provider: {API}/app}}\n"
    )
    links.rebuild(svc)
    initial["steps"] = sequence.steps_from([], [dict(CHANGE, consumers=[])])
    result = programs.plan(svc, initial)
    assert any("missing consumer farm" in f for f in result["findings"])
    assert "private-route" not in str(result) and "PrivateType" not in str(result)
    assert not programs.plan(svc, dict(initial, steps=sequence.steps_from([], [CHANGE])))["findings"]
    monkeypatch.delenv("VALXEL_PROGRAM_ASSESSMENTS")
    off = programs.plan(svc, initial)
    assert not off["commitments"] and "missing consumer farm" not in str(off)


def test_drift_during_release_reopens_only_unshipped_steps_and_invalidates_votes(setup, monkeypatch):
    svc, initial = setup
    graph = programs.build_program_graph(svc, InMemorySaver())
    cfg = {"configurable": {"thread_id": "ESTATE-PRG-1"}}

    def run(value):
        return graph.invoke(Command(resume=value), cfg)["__interrupt__"][0].value

    packet = graph.invoke(initial, cfg)["__interrupt__"][0].value
    assert "matched scope" in packet["preview"] and not packet["findings"]
    monkeypatch.delenv("VALXEL_PROGRAM_ASSESSMENTS")
    assert run(APPROVE)["wait"] == "program_children"
    assert run({"declined": []})["wait"] == "program_ready"
    assert run(READY)["gate"] == "program_release"
    assert run(RELEASE)["wait"] == "program_launched"
    assert run({"status": "success"})["wait"] == "program_children"
    assert run({"declined": []})["wait"] == "program_ready"
    assert run(READY)["gate"] == "program_release"
    svc.github.files[SPEC] = spec("integer")
    changed = run(RELEASE)
    assert changed["gate"] == "g1p"
    assert set(changed["reopened"]) == {s["id"] for s in initial["steps"][1:]}
    assert "PrivateType" not in str(changed)
    assert graph.get_state(cfg).values["status"] == "releasing"
    svc.github.files[SPEC] = spec("boolean")
    assert run(APPROVE)["preview"] != changed["preview"]
    assert run(APPROVE)["gate"] == "program_release"
    assert svc.program_ask.call_count == 2
    assert run(RELEASE)["wait"] == "program_launched"


def test_changed_while_planning_and_unavailable_source(setup):
    svc, initial = setup
    graph = programs.build_program_graph(svc, InMemorySaver())
    cfg = {"configurable": {"thread_id": "ESTATE-PRG-1"}}
    graph.invoke(initial, cfg)
    del svc.github.files[SPEC]
    packet = graph.invoke(Command(resume=APPROVE), cfg)["__interrupt__"][0].value
    assert packet["allowed"] == ["retry", "abort"] and "disappeared" in str(packet)
    svc.github.files[SPEC] = "invalid"
    retry = Command(resume=dict(APPROVE, decision="retry"))
    assert graph.invoke(retry, cfg)["__interrupt__"][0].value["allowed"] == ["retry", "abort"]
    svc.program_ask.assert_not_called()
    svc.github.files[SPEC] = spec()
    assert graph.invoke(retry, cfg)["__interrupt__"][0].value["wait"] == "program_children"
    svc.program_ask.assert_called_once()


def test_only_matching_contract_reopens(setup, monkeypatch):
    svc, initial = setup
    second = "acme-shop/other"
    svc.github.files[second, "main", SPEC[2]] = spec(title="other")
    repos = [SimpleNamespace(role="provider", name=name) for name in [API, second]]
    monkeypatch.setattr(svc, "snapshot", lambda _: SimpleNamespace(product=SimpleNamespace(repos=repos)))
    initial["steps"] = sequence.steps_from(
        [], [dict(CHANGE, breaking=False), dict(CHANGE, contract="other", breaking=False)]
    )
    state = {**initial, **programs.plan(svc, initial)}
    svc.github.files[SPEC] = spec("number")
    change = programs.asks(svc, state)
    assert change.goto == "reassess"
    assert set(change.update["pending_contracts"]["changes"]) == {s["id"] for s in state["steps"][:2]}


def test_unreadable_contract_blocks_without_recording_error(setup, monkeypatch):
    svc, initial = setup
    monkeypatch.setattr(svc.github, "get_file", Mock(side_effect=OSError("private-detail")))
    result = programs.plan(svc, initial)
    assert any("Cannot assess" in f for f in result["findings"])
    assert "private-detail" not in str(result)


def test_cross_workspace_provider_is_rejected_before_read(setup, monkeypatch):
    svc, initial = setup
    est = programs.read_estate(svc, initial["workspace"])
    next(d for d in est["domains"] if d["id"] == "shop")["product"] = "CLN"
    monkeypatch.setattr(programs, "read_estate", lambda *_: est)
    monkeypatch.setattr(svc, "snapshot", Mock())
    assert programs.plan(svc, initial)["findings"]
    svc.snapshot.assert_not_called()


def test_missing_spec_cannot_be_masked_by_another_repo(setup, monkeypatch):
    svc, initial = setup
    state = {**initial, **programs.plan(svc, initial)}
    svc.github.files["acme-shop/replacement", "main", SPEC[2]] = spec()
    repo = SimpleNamespace(role="provider", name="acme-shop/replacement")
    monkeypatch.setattr(svc, "snapshot", lambda _: SimpleNamespace(product=SimpleNamespace(repos=[repo])))
    hold = programs.asks(svc, state)
    assert hold.goto == "reassess" and hold.update["pending_contracts"]["issues"]
    svc.program_ask.assert_not_called()


def test_guard_before_voting_and_abort_leave_releases_dark(setup):
    svc, initial = setup
    graph = programs.build_program_graph(svc, InMemorySaver())
    cfg = {"configurable": {"thread_id": "ESTATE-PRG-1"}}
    graph.invoke(initial, cfg)
    graph.invoke(Command(resume=APPROVE), cfg)
    graph.invoke(Command(resume={"declined": []}), cfg)
    svc.github.files[SPEC] = spec("integer")
    held = graph.invoke(Command(resume=READY), cfg)
    assert held["__interrupt__"][0].value["gate"] == "g1p"
    assert held["releases"] == READY["releases"] and not held["approved_by"]
    stopped = graph.invoke(Command(resume=dict(APPROVE, decision="abort")), cfg)
    assert stopped["status"] == "dropped" and not stopped["approved_by"]
