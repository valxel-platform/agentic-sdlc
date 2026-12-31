"""A membership belongs to an account, not to whoever holds its address (security tracker S35)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from valxel_sdlc.api.app import create_app
from valxel_sdlc.api.mcp import PersonVerifier
from valxel_sdlc.web.auth import SESSION_COOKIE, AuthConfig, GitHubOAuth, SessionSigner, User, session_payload
from valxel_sdlc.web.identity import subject_of
from valxel_sdlc.workspaces import GITHUB, IdentityRefused, InMemoryWorkspaceStore, Workspaces

POOL, OKTA, OTHER = "https://cognito.example/pool", "https://acme.okta.example", "https://evil.example"
ANA = "ana@acme.example"
WS = "wrkspc-new"


@pytest.fixture
def ws():
    w = Workspaces(InMemoryWorkspaceStore(), {})
    w.create(WS, name="New", actor="t", owner={"name": "Ana", "email": ANA})
    return w


def log(ws, action):
    return [e for e in ws.store.audit_log(WS) if e["action"] == action]


def test_the_first_account_is_bound_and_another_with_the_address_is_refused(ws):
    assert ws.memberships(ANA, ANA, POOL, "ana-1")[0]["role"] == "owner"
    assert ws.memberships(ANA, ANA, POOL, "ana-1") and len(log(ws, "member.identity_bound")) == 1
    for issuer, subject in ((POOL, "someone-else"), (OTHER, "ana-1"), (GITHUB, "7"), ("", "")):
        with pytest.raises(IdentityRefused):
            ws.memberships(ANA, ANA, issuer, subject)
    # Their address changing at the provider changes nothing.
    assert ws.memberships("ana@new.example", "ana@new.example", POOL, "ana-1")


def test_a_github_login_someone_else_took_is_refused(ws):
    _, token = ws.invite(WS, {"github_login": "bo"}, role="admin", actor="t")
    ws.accept(WS, token, login="bo", issuer=GITHUB, subject="42")
    assert ws.memberships("Bo", "", GITHUB, "42") and ws.memberships("bo-renamed", "", GITHUB, "42")
    with pytest.raises(IdentityRefused):
        ws.memberships("bo", "", GITHUB, "43")


def test_someone_who_linked_github_before_this_still_signs_in_both_ways(ws):
    [m] = ws.store.list("member", WS)
    ws.store.put("member", WS, m["id"], {**m, "github_login": "ana", "github_id": 9})
    assert ws.memberships("ana", "", GITHUB, "9") and ws.memberships(ANA, ANA, POOL, "ana-1")
    assert ws.memberships("ana", "", GITHUB, "9")
    with pytest.raises(IdentityRefused):
        ws.memberships("ana", "", GITHUB, "10")


def test_one_companys_provider_cant_assert_anothers_address(ws):
    ws.confined = {OTHER: frozenset({"wrkspc-evil"})}
    with pytest.raises(IdentityRefused):  # before Ana has ever signed in
        ws.memberships(ANA, ANA, OTHER, "x")
    # Nor lock her out by binding her address in its own workspace.
    ws.create("wrkspc-evil", name="Evil", actor="t", owner={"name": "Ana", "email": ANA})
    [evil] = ws.store.list("member", "wrkspc-evil")
    ws._bind(evil, OTHER, "x", "t", "test")
    assert [m["workspace"] for m in ws.memberships(ANA, ANA, POOL, "ana-1")] == [WS]
    _, token = ws.invite(WS, {"email": "c@acme.example"}, role="member", actor="t")
    with pytest.raises(PermissionError):
        ws.accept(WS, token, login="c@acme.example", email="c@acme.example", issuer=OTHER, subject="c")


def test_a_second_account_is_linked_only_by_someone_signed_in_with_the_first(ws):
    ws.memberships(ANA, ANA, POOL, "google")
    passkey = {"login": ANA, "email": ANA, "issuer": POOL, "subject": "passkey"}
    ws.link_sign_in({**passkey, "subject": "stranger"}, passkey)
    with pytest.raises(IdentityRefused):
        ws.memberships(ANA, ANA, POOL, "passkey")
    ws.link_sign_in({**passkey, "subject": "google"}, {**passkey, "login": "x@y.example", "email": "x@y.example"})
    assert not log(ws, "member.identity_linked")  # another address: another person
    ws.link_sign_in({**passkey, "subject": "google"}, passkey)
    assert ws.memberships(ANA, ANA, POOL, "passkey") and ws.memberships(ANA, ANA, POOL, "google")
    assert len(log(ws, "member.identity_linked")) == 1


def test_an_operator_lets_a_lost_account_be_replaced(ws):
    ws.memberships(ANA, ANA, POOL, "gone")
    ws.unbind(WS, ANA, actor="valxel-cli")
    assert ws.memberships(ANA, ANA, POOL, "new") and log(ws, "member.identity_unbound")


def test_a_suspended_members_address_is_still_theirs(ws):
    m, token = ws.invite(WS, {"email": "d@acme.example"}, role="member", actor="t")
    ws.accept(WS, token, login="d@acme.example", email="d@acme.example", issuer=POOL, subject="d")
    ws.update_member(WS, m["id"], actor="t", actor_role="owner", status="suspended")
    assert ws.memberships("d@acme.example", "d@acme.example", POOL, "d") == []
    with pytest.raises(IdentityRefused):
        ws.memberships("d@acme.example", "d@acme.example", POOL, "d2")


def test_every_request_checks_the_account_web_and_assistant(engine):
    ws = engine.services.workspaces
    ws.create(WS, name="New", actor="t", owner={"name": "Ana", "email": ANA})
    auth = AuthConfig(mode="github", secret="x" * 40, client_id="c", client_secret="s")
    client = TestClient(create_app(engine, auth=auth, web_dist=None))

    def as_(subject, idp="cognito"):
        user = User(login=ANA, email=ANA, idp=idp, issuer=POOL, subject=subject)
        client.cookies.set(SESSION_COOKIE, SessionSigner(auth.ring()).dumps(session_payload(user)))
        return client.get("/api/workspaces")

    assert WS in [w["id"] for w in as_("ana-1").json()]
    for idp in ("cognito", "mcp"):
        r = as_("ana-2", idp)
        assert r.status_code == 401 and "another account" in r.json()["detail"]
    assert as_("ana-1", "mcp").status_code == 200


def test_signing_in_with_github_binds_links_and_refuses(engine):
    ws = engine.services.workspaces
    ws.create(WS, name="New", actor="t", owner={"name": "Ana", "email": ANA})
    auth = AuthConfig(mode="github", secret="x" * 40, client_id="c", client_secret="s")
    oauth = GitHubOAuth(auth)
    oauth.exchange = lambda code: "t"  # type: ignore[method-assign]
    who = {"id": 1}
    oauth.identity = lambda token: User(login="ana", email=ANA, issuer=GITHUB, subject=str(who["id"]))  # type: ignore[method-assign]

    def sign_in(client):
        st = client.get("/api/auth/login", follow_redirects=False).headers["location"].split("state=")[1].split("&")[0]
        return client.get(f"/api/auth/callback?code=c&state={st}", follow_redirects=False)

    app = create_app(engine, auth=auth, oauth=oauth, web_dist=None)
    first = TestClient(app, base_url="https://testserver")
    assert sign_in(first).status_code == 302 and first.get("/api/workspaces").json()
    who["id"] = 2
    stranger = TestClient(app, base_url="https://testserver")
    assert sign_in(stranger).status_code == 401 and SESSION_COOKIE not in stranger.cookies
    assert sign_in(first).status_code == 302 and first.get("/api/workspaces").json()  # still signed in as the first
    assert sign_in(stranger).status_code == 302


def test_entra_is_one_person_in_the_web_app_and_an_assistant():
    entra = {"iss": "https://login.microsoftonline.com/t/v2.0", "oid": "o"}
    assert subject_of({**entra, "sub": "web"}) == subject_of({**entra, "sub": "assistant"}) == "o"
    assert subject_of({"iss": OKTA, "sub": "s", "oid": "claimed"}) == "s"  # only Entra's own means that


def test_an_assistants_person_carries_the_account(monkeypatch):
    v = PersonVerifier(POOL, "auth.example", frozenset({"c"}))
    monkeypatch.setattr(v, "claims", lambda t: {"iss": POOL, "sub": "ana-1", "iat": 1, "exp": 9e9})
    monkeypatch.setattr(v, "_get", lambda *a: {"sub": "ana-1", "email": ANA, "email_verified": True})
    p = v.person("t")
    assert (p["issuer"], p["subject"]) == (POOL, "ana-1")


def test_beside_the_shared_sign_in_a_companys_provider_starts_with_no_workspace():
    oidc = dict(mode="oidc", secret="x" * 40, oidc_issuer=OKTA + "/", oidc_client_id="c", oidc_client_secret="s")
    shared = dict(cognito_domain="d", cognito_client_id="c", cognito_client_secret="s", cognito_issuer=POOL)
    assert AuthConfig(**oidc).confined == {}
    assert AuthConfig(**oidc, **shared).confined == {OKTA: frozenset()}
    assert AuthConfig(**oidc, **shared, oidc_workspaces=("a",)).confined == {OKTA: frozenset({"a"})}
