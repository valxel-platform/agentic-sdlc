"""Fix 4 (ADR 0008): an assistant does only what the person let it, by scope, on every call: read,
intent (start work) or decide (gates). A route without a scope is refused; the API's own checks of
the person's rights still apply on top."""

import re
from pathlib import Path

import pytest
import test_mcp_server as _mcp

from valxel_sdlc.api import mcp as mcp_api

client, pool = _mcp.client, _mcp.pool  # the fake user pool and the app, as fixtures
token, tool = _mcp.token, _mcp.tool


def scoped(scopes: str, jti: str):
    return token(scope=f"openid email profile {scopes}".strip(), jti=jti)


def test_a_read_only_assistant_reads_but_cannot_decide(client, engine):
    tok = scoped("valxel/read", "read-only")
    err, me = tool(client, "whoami", tok)
    assert not err and me["login"] == "ana@example.com"
    err, why = tool(client, "decide", tok, feature_id="f-1", interrupt_id="i-1", decision="approve")
    assert err and "403" in why and "decide scope" in why
    refusals = [e["data"] for e in engine.services.audit.outbox.events() if e["data"]["action"] == "mcp.refused"]
    assert refusals and "decide scope" in str(refusals[-1])


def test_a_read_only_assistant_cannot_start_work(client):
    err, why = tool(client, "start_intent", scoped("valxel/read", "no-intent"), text="build me a thing")
    assert err and "intent scope" in why


def test_intent_includes_read_but_not_decide(client):
    tok = scoped("valxel/intent", "intent-only")
    assert not tool(client, "intents", tok)[0]
    err, why = tool(client, "decide", tok, feature_id="f-1", interrupt_id="i-1", decision="approve")
    assert err and "decide scope" in why


def test_no_valxel_scope_grants_nothing(client):
    err, why = tool(client, "whoami", scoped("", "no-scopes"))
    assert err and "read scope" in why


def test_the_legacy_switch_grants_all_three_to_an_unscoped_token():
    names = mcp_api.scope_names("oidc", {})
    assert mcp_api.granted(["openid"], names, legacy=False) == frozenset()
    assert mcp_api.granted(["openid"], names, legacy=True) == frozenset(mcp_api.SCOPES)
    # A token with any of Valxel's scopes gets just those, legacy or not.
    assert mcp_api.granted(["valxel.read"], names, legacy=True) == {"read"}
    assert mcp_api.granted(["valxel.decide"], names) == {"read", "decide"}


def test_scope_names_follow_the_provider_or_settings():
    assert mcp_api.scope_names("cognito", {})["decide"] == "valxel/decide"
    assert mcp_api.scope_names("oidc", {})["read"] == "valxel.read"
    assert mcp_api.scope_names("oidc", {"VALXEL_MCP_SCOPE_READ": "api://valxel/Read"})["read"] == "api://valxel/Read"


def test_strict_mode_refuses_the_legacy_switch():
    assert any("LEGACY_SCOPES" in p for p in mcp_api.strict_problems({"VALXEL_MCP_LEGACY_SCOPES": "on"}, "cognito"))
    assert mcp_api.strict_problems({}, "cognito") == []


def test_unlisted_routes_are_refused():
    assert mcp_api.required_scope("DELETE", "/features/f-1") is None
    assert mcp_api.required_scope("POST", "/workspaces/w/resume") is None  # resuming: the web app only
    assert mcp_api.required_scope("POST", "/workspaces/w/pause") == "decide"
    assert mcp_api.required_scope("GET", "/features/f-1/decisions/i-1/brief") == "read"
    assert mcp_api.required_scope("POST", "/features/f-1/decisions/i-1") == "decide"


@pytest.mark.parametrize("module", ["mcp.py", "a2a.py"])
def test_every_route_an_assistant_calls_has_a_scope(module):
    """A new tool calling an unmapped route fails here, before it can be refused in production."""
    src = (Path(mcp_api.__file__).parent / module).read_text()
    calls = re.findall(r'(?:call|api)\("(GET|POST|PUT|PATCH|DELETE)", f?"([^"]+)"', src)
    assert calls, module
    for method, path in calls:
        concrete = re.sub(r"\{[^}]+\}", "x-1", path)
        assert mcp_api.required_scope(method, concrete), f"{module}: {method} {path} has no scope"
