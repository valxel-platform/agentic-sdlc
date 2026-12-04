"""Fix 5 (ADR 0008): revoke one assistant at a time. A revoked client is refused, unexpired tokens
and later refreshes included; the person's other assistants and sessions keep working; allowing it
again is deliberate."""

import pytest
import test_mcp_server as _mcp

from valxel_sdlc import cli
from valxel_sdlc.web import assistant_grants
from valxel_sdlc.web.assistant_grants import MemoryGrants

client, pool = _mcp.client, _mcp.pool  # the fake user pool and the app, as fixtures
token, tool = _mcp.token, _mcp.tool

ANA = "ana@example.com"


def test_first_use_records_a_grant_and_revoking_refuses_it():
    g = MemoryGrants()
    assert g.use(ANA, "claude-desktop", ["valxel.read"])
    assert g.use(ANA, "other-client", ["valxel.decide"])
    [row] = [r for r in g.list(ANA) if r["client"] == "claude-desktop"]
    assert row["scopes"] == ["valxel.read"] and row["revoked_at"] is None
    assert g.revoke(ANA, "claude-desktop", by=ANA, reason="lost laptop")
    assert not g.use(ANA, "claude-desktop")  # at once on this replica
    assert g.use(ANA, "other-client")  # the person's other assistant keeps working
    assert not g.use(ANA, "claude-desktop")  # still revoked: a new sign-in doesn't undo it


def test_allowing_again_is_deliberate():
    g = MemoryGrants()
    g.use(ANA, "c")
    assert not g.allow(ANA, "c", by=ANA)  # not revoked: nothing to allow
    g.revoke(ANA, "c", by="admin")
    assert g.allow(ANA, "c", by=ANA) and g.use(ANA, "c")


def test_another_replica_sees_a_revocation_within_the_cache(monkeypatch):
    """Two replicas share the grants table; each trusts its own answer for CACHE_S seconds."""
    shared = MemoryGrants()
    other = MemoryGrants()
    other.rows = shared.rows  # same table, own cache
    assert other.use(ANA, "c")
    shared.revoke(ANA, "c", by=ANA)
    assert other.use(ANA, "c")  # cached
    now = [1e10]
    monkeypatch.setattr(assistant_grants.time, "time", lambda: now[0])
    assert not other.use(ANA, "c")  # past the cache: refused


def test_a_revoked_assistant_is_refused_at_mcp_while_another_works(client):
    assert not tool(client, "whoami", token(jti="first"))[0]
    r = client.post("https://testserver/api/auth/dev-login", json={"login": "ana", "email": ANA})
    assert r.status_code == 200, r.text
    mine = client.get("https://testserver/api/me/assistants").json()
    assert [g["client"] for g in mine] == ["mcp-client"]
    assert client.post("https://testserver/api/me/assistants/revoke", json={"client": "mcp-client"}).status_code == 200
    err, _ = tool_401(client, token(jti="after-revoke"))
    assert err
    assert client.post("https://testserver/api/me/assistants/allow", json={"client": "mcp-client"}).status_code == 200
    assert not tool(client, "whoami", token(jti="allowed-again"))[0]


def tool_401(client, tok):
    from test_mcp_server import rpc

    r = rpc(client, "tools/call", {"name": "whoami", "arguments": {}}, tok)
    return r.status_code == 401, r


def test_revoking_an_unknown_assistant_is_a_404(client):
    client.post("https://testserver/api/auth/dev-login", json={"login": "ana", "email": ANA})
    assert client.post("https://testserver/api/me/assistants/revoke", json={"client": "never-used"}).status_code == 404


def test_the_operator_command(capsys):
    g = MemoryGrants()
    g.use(ANA, "c")
    assert cli._revoke_assistant(ANA, "c", grants=g) == 0 and not g.use(ANA, "c")
    assert cli._revoke_assistant(ANA, "nope", grants=g) == 1


@pytest.mark.parametrize("login", ["Ana@Example.com", " ana@example.com "])
def test_logins_match_whatever_their_case(login):
    g = MemoryGrants()
    g.use(ANA, "c")
    assert g.revoke(login, "c", by="x") and not g.use(ANA, "c")


def test_a_workspace_admin_revokes_a_members_assistant_and_no_one_else_can(engine, monkeypatch):
    from fastapi.testclient import TestClient

    from valxel_sdlc.api.app import create_app
    from valxel_sdlc.web.auth import AuthConfig

    grants = MemoryGrants()
    monkeypatch.setattr(assistant_grants, "MemoryGrants", lambda: grants)  # the app's store, to seed it
    with TestClient(create_app(engine, auth=AuthConfig(mode="dev", secret="x" * 40), web_dist=None)) as c:
        c.post("/api/auth/dev-login", json={"login": "founder", "email": "f@ws5.example", "orgs": ["x"]})
        assert c.post("/api/workspaces", json={"id": "ws5", "name": "WS5"}).status_code == 201
        m = c.post("/api/workspaces/ws5/members", json={"name": "Ana", "email": ANA, "role": "member"}).json()
        grants.use(ANA, "claude-desktop", ["valxel.read"])
        assert [g["client"] for g in c.get(f"/api/workspaces/ws5/members/{m['id']}/assistants").json()] == [
            "claude-desktop"]
        # Someone who isn't an admin of ws5 can't see or revoke it.
        c.post("/api/auth/dev-login", json={"login": "stranger", "email": "s@else.example", "orgs": ["x"]})
        assert c.get(f"/api/workspaces/ws5/members/{m['id']}/assistants").status_code == 403
        assert c.post(f"/api/workspaces/ws5/members/{m['id']}/assistants/revoke",
                      json={"client": "claude-desktop"}).status_code == 403
        assert grants.use(ANA, "claude-desktop")
        c.post("/api/auth/dev-login", json={"login": "founder", "email": "f@ws5.example", "orgs": ["x"]})
        assert c.post(f"/api/workspaces/ws5/members/{m['id']}/assistants/revoke",
                      json={"client": "claude-desktop"}).status_code == 200
        assert not grants.use(ANA, "claude-desktop")
    revokes = [e["data"] for e in engine.services.audit.outbox.events() if e["data"]["action"] == "assistant.revoke"]
    assert revokes and revokes[-1]["actor"]["id"] == "founder" and revokes[-1]["actor"]["client"] == "claude-desktop"

