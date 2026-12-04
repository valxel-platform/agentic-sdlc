"""Fix 8 (ADR 0008): the workspace kill switch. While paused, no agent session starts, a running one
ends at its next step or keep-alive, gate decisions wait, and people keep reading; resuming takes
an admin with a recent sign-in. Another workspace is untouched."""

import json
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from valxel_sdlc import agent_steps, pause
from valxel_sdlc import workspaces as wsmod
from valxel_sdlc.api.app import create_app
from valxel_sdlc.web.auth import AuthConfig
from valxel_sdlc.workspaces import InMemoryWorkspaceStore, WorkspaceError, Workspaces


@pytest.fixture(autouse=True)
def fresh_cache():
    wsmod._paused_cache.clear()
    yield
    wsmod._paused_cache.clear()


def ws_with(*names):
    w = Workspaces(InMemoryWorkspaceStore(), {})
    for n in names:
        w.create(n, name=n, actor="founder")
    return w


def test_pause_and_resume_are_recorded_and_need_a_reason():
    w = ws_with("acme", "other")
    with pytest.raises(WorkspaceError, match="Say why"):
        w.pause("acme", actor="asha", reason=" ")
    w.pause("acme", actor="asha", reason="prompt injection in issues")
    assert w.paused("acme")["reason"] == "prompt injection in issues" and w.paused("other") is None
    w.resume("acme", actor="asha", reason="cleaned up")
    assert w.paused("acme") is None
    assert {"workspace.pause", "workspace.resume"} <= {e["action"] for e in w.store.audit_log("acme")}


class Inner:
    name, capabilities = "fake", None

    def __init__(self):
        self.ran = []

    def run(self, task):
        self.ran.append(task)
        return "done"


def task(ws):
    return SimpleNamespace(tags=SimpleNamespace(workspace=ws))


def test_no_session_starts_in_a_paused_workspace_and_others_run():
    w = ws_with("acme", "other")
    inner = Inner()
    rt = pause.PausableRuntime(inner, w.paused)
    w.pause("acme", actor="asha", reason="runaway loop")
    with pytest.raises(pause.WorkspacePaused, match="runaway loop"):
        rt.run(task("acme"))
    assert rt.run(task("other")) == "done" and len(inner.ran) == 1
    # Transient on purpose: the feature waits and runs once resumed.
    from valxel_sdlc.gateway import ProviderUnavailable

    assert issubclass(pause.WorkspacePaused, ProviderUnavailable)


def test_a_running_session_ends_at_its_next_line_once_paused():
    w = ws_with("acme")

    class Streaming(Inner):
        def run(self, task):
            def lines():
                yield json.dumps({"step": {"text": "working"}})
                w.pause("acme", actor="asha", reason="suspected leak")
                yield ""  # a keep-alive: enough to notice
                yield json.dumps({"step": {"text": "pushing"}})
                yield json.dumps({"outcome": {"ok": True}})

            return agent_steps.read(lines(), lambda s: self.ran.append(s))

    inner = Streaming()
    with pytest.raises(pause.WorkspacePaused, match="suspected leak"):
        pause.PausableRuntime(inner, w.paused).run(task("acme"))
    assert inner.ran == [{"text": "working"}]  # nothing after the pause was taken


def test_the_answer_is_cached_briefly_per_process(monkeypatch):
    w = ws_with("acme")
    assert w.paused("acme") is None
    w.store.put("workspace", "acme", "", {**w.get("acme"), "paused": {"reason": "from another replica"}})
    assert w.paused("acme") is None  # cached
    now = [time.monotonic() + wsmod.PAUSE_CACHE_S + 1]
    monkeypatch.setattr(wsmod.time, "monotonic", lambda: now[0])
    assert w.paused("acme")["reason"] == "from another replica"


def test_admins_pause_over_the_api_and_strangers_cannot(engine):
    with TestClient(create_app(engine, auth=AuthConfig(mode="dev", secret="x" * 40), web_dist=None)) as c:
        c.post("/api/auth/dev-login", json={"login": "founder", "email": "f@acme.example", "orgs": ["x"]})
        assert c.post("/api/workspaces", json={"id": "pz-acme", "name": "Acme"}).status_code == 201
        c.post("/api/auth/dev-login", json={"login": "stranger", "email": "s@else.example", "orgs": ["x"]})
        assert c.post("/api/workspaces/pz-acme/pause", json={"reason": "not mine"}).status_code == 403
        c.post("/api/auth/dev-login", json={"login": "founder", "email": "f@acme.example", "orgs": ["x"]})
        r = c.post("/api/workspaces/pz-acme/pause", json={"reason": "prompt injection"})
        assert r.status_code == 200 and r.json()["paused"]["reason"] == "prompt injection"
        assert engine.services.workspaces.paused("pz-acme")
        assert c.get("/api/me").status_code == 200  # people keep reading
        assert c.post("/api/workspaces/pz-acme/resume", json={"reason": "fixed"}).status_code == 200
        assert engine.services.workspaces.paused("pz-acme") is None
    acts = [e["data"]["action"] for e in engine.services.audit.outbox.events()]
    assert "workspace.pause" in acts and "workspace.resume" in acts


def test_resuming_needs_a_recent_sign_in(engine, monkeypatch):
    with TestClient(create_app(engine, auth=AuthConfig(mode="dev", secret="x" * 40), web_dist=None)) as c:
        c.post("/api/auth/dev-login", json={"login": "founder", "email": "f@acme.example", "orgs": ["x"]})
        assert c.post("/api/workspaces", json={"id": "pz-old", "name": "Old"}).status_code == 201
        c.post("/api/workspaces/pz-old/pause", json={"reason": "stop"})
        later = time.time() + 2 * 3600
        monkeypatch.setattr(time, "time", lambda: later)
        r = c.post("/api/workspaces/pz-old/resume", json={"reason": "go on"})
        assert r.status_code in (401, 403)
    assert engine.services.workspaces.paused("pz-old")


def test_the_operator_command(engine):
    from valxel_sdlc.cli import _workspaces

    engine.services.workspaces.create("pz-op", name="Op", actor="founder")
    args = SimpleNamespace(action="pause", workspace="pz-op", reason="", github="", email="", name="")
    assert _workspaces(args, engine=engine) == 2
    args.reason = "incident 42"
    assert _workspaces(args, engine=engine) == 0 and engine.services.workspaces.paused("pz-op")


def test_gate_decisions_wait_while_paused(engine):
    from test_mcp_server import wait_pending

    fid = engine.start(product_id="CLN", title="Consent check")["feature_id"]
    wait_pending(engine, fid)
    [item] = engine.pending(fid)
    iid = item["interrupt_id"]
    w = engine.services.workspaces
    ws = w.workspace_of("CLN")
    if not ws:
        pytest.skip("CLN has no workspace in this registry")
    if not w.get(ws):
        w.create(ws, name=ws, actor="founder")
    w.pause(ws, actor="asha", reason="incident")
    with pytest.raises(pause.WorkspacePaused, match="decisions wait"):
        engine.decide(fid, iid, {"decision": "approve", "approver": "asha"})
    w.resume(ws, actor="asha", reason="clear")
    engine.decide(fid, iid, {"decision": "approve", "approver": "asha"})  # resumed: decided as usual
    assert wait_pending(engine, fid)["gate_decisions"][-1]["approver"] == "asha"
