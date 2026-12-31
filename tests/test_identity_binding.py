"""A membership belongs to an account, not to whoever holds its address (security tracker S35)."""

from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient

from valxel_sdlc.api.app import create_app
from valxel_sdlc.api.mcp import PersonVerifier
from valxel_sdlc.web.auth import (
    LINK_COOKIE,
    SESSION_COOKIE,
    AuthConfig,
    GitHubOAuth,
    SessionSigner,
    User,
    session_payload,
)
from valxel_sdlc.web.identity import subject_of
from valxel_sdlc.workspaces import GITHUB, IdentityRefused, InMemoryWorkspaceStore, WorkspaceError, Workspaces

POOL, OKTA, OTHER = "https://cognito.example/pool", "https://acme.okta.example", "https://evil.example"
ANA = "ana@acme.example"
WS = "wrkspc-new"


@pytest.fixture
def ws():
    w = Workspaces(InMemoryWorkspaceStore(), {})
    w.create(WS, name="New", actor="t", owner={"name": "Ana", "email": ANA})  # from before accounts were kept
    return w


def log(ws, action):
    return [e for e in ws.store.audit_log(WS) if e["action"] == action]


def me(subject, issuer=POOL, address=ANA):
    return {"login": address, "email": address, "issuer": issuer, "subject": subject}


def refused(ws, **who):
    with pytest.raises(IdentityRefused) as e:
        ws.memberships(**who)
    return str(e.value)


def test_a_member_from_before_is_nobodys_until_an_operator_confirms_the_account(ws):
    # The stranger who now has the owner's mailbox comes first; then the owner. Neither is taken.
    for who in ("stranger", "ana-1"):
        assert f"issuer {POOL} subject {who}" in refused(ws, **me(who))
    assert [m["email"] for m in ws.unconfirmed(WS)] == [ANA]
    ws.confirm(WS, ANA.upper(), POOL + "/", "ana-1", actor="valxel-cli")
    assert ws.memberships(**me("ana-1"))[0]["role"] == "owner" and ws.unconfirmed(WS) == []
    for issuer, subject in ((POOL, "stranger"), (OTHER, "ana-1"), (GITHUB, "7"), ("", "")):
        assert "another account" in refused(ws, **me(subject, issuer))
    # Their address changing at the provider changes nothing.
    assert ws.memberships(**me("ana-1", address="ana@new.example"))


def test_a_lost_account_is_replaced_only_by_the_one_an_operator_names(ws):
    ws.confirm(WS, ANA, POOL, "gone", actor="valxel-cli")
    ws.confirm(WS, ANA, POOL, "new", actor="valxel-cli")
    refused(ws, **me("gone"))
    refused(ws, **me("stranger"))
    assert ws.memberships(**me("new"))
    assert log(ws, "member.identity_confirmed")[0]["detail"]["was"] == [{"issuer": POOL, "subject": "gone"}]
    _, token = ws.invite(WS, {"email": "c@acme.example"}, role="member", actor="t")
    with pytest.raises(WorkspaceError, match="hasn't accepted"):
        ws.confirm(WS, "c@acme.example", POOL, "c", actor="valxel-cli")
    ws.accept(WS, token, login="c@acme.example", email="c@acme.example", issuer=POOL, subject="c")
    with pytest.raises(WorkspaceError, match="another member's"):
        ws.confirm(WS, "c@acme.example", POOL, "new", actor="valxel-cli")


def test_a_github_login_someone_else_took_is_refused(ws):
    _, token = ws.invite(WS, {"github_login": "bo"}, role="admin", actor="t")
    ws.accept(WS, token, login="bo", issuer=GITHUB, subject="42")
    assert ws.memberships("Bo", "", GITHUB, "42") and ws.memberships("bo-renamed", "", GITHUB, "42")
    with pytest.raises(IdentityRefused):
        ws.memberships("bo", "", GITHUB, "43")


def test_someone_who_linked_github_before_this_signs_in_with_it(ws):
    [m] = ws.store.list("member", WS)
    ws.store.put("member", WS, m["id"], {**m, "github_login": "ana", "github_id": 9})
    assert ws.memberships("ana", "", GITHUB, "9") and ws.unconfirmed(WS) == []
    refused(ws, **me("ana-1"))  # GitHub proved one account; the address proves no other
    ws.link_sign_in({**me("9", GITHUB), "login": "ana"}, me("ana-1"))
    assert ws.memberships(**me("ana-1")) and ws.memberships("ana", "", GITHUB, "9")
    with pytest.raises(IdentityRefused):
        ws.memberships("ana", "", GITHUB, "10")


def test_replacing_a_lost_github_account_ends_it(ws):
    """The account linked before accounts were kept is lost, and the operator names a new one."""
    [m] = ws.store.list("member", WS)
    ws.store.put("member", WS, m["id"], {**m, "github_login": "ana", "github_id": 9})
    assert ws.memberships("ana", "", GITHUB, "9")
    ws.confirm(WS, ANA, POOL, "new", actor="valxel-cli")
    assert ws.memberships(**me("new"))
    for login in ("ana", "ana-renamed"):
        try:
            assert ws.memberships(login, "", GITHUB, "9") == []
        except IdentityRefused:
            assert login == "ana"  # her login still names her, so it is refused outright
    assert log(ws, "member.identity_confirmed")[0]["detail"]["was"] == [{"issuer": GITHUB, "subject": "9"}]
    # Naming the same GitHub account keeps it linked; another member's can't be named.
    ws.confirm(WS, ANA, GITHUB, "9", actor="valxel-cli")
    [m] = ws.store.list("member", WS)
    ws.store.put("member", WS, m["id"], {**m, "github_id": 9})
    ws.confirm(WS, ANA, GITHUB, "9", actor="valxel-cli")
    assert ws.store.list("member", WS)[0]["github_id"] == 9
    _, token = ws.invite(WS, {"email": "b@acme.example"}, role="member", actor="t")
    ws.accept(WS, token, login="b@acme.example", email="b@acme.example", issuer=POOL, subject="b")
    with pytest.raises(WorkspaceError, match="another member's"):
        ws.confirm(WS, "b@acme.example", GITHUB, "9", actor="valxel-cli")


def test_one_companys_provider_cant_assert_anothers_address(ws):
    ws.confined = {OTHER: frozenset({"wrkspc-evil"})}
    assert "another account" in refused(ws, **me("x", OTHER))  # before Ana was confirmed
    ws.confirm(WS, ANA, POOL, "ana-1", actor="t")
    # Nor lock her out by having her address in its own workspace.
    ws.create("wrkspc-evil", name="Evil", actor="t", owner={"name": "Ana", **me("x", OTHER)})
    assert [m["workspace"] for m in ws.memberships(**me("ana-1"))] == [WS]
    _, token = ws.invite(WS, {"email": "c@acme.example"}, role="member", actor="t")
    with pytest.raises(PermissionError):
        ws.accept(WS, token, login="c@acme.example", email="c@acme.example", issuer=OTHER, subject="c")


def test_a_second_account_is_linked_everywhere_or_nowhere(ws):
    ws.confirm(WS, ANA, POOL, "google", actor="t")
    ws.create("wrkspc-b", name="B", actor="t", owner={"name": "Ana", **me("zed")})  # her address, another account
    with pytest.raises(IdentityRefused, match="Nothing was changed"):
        ws.link_sign_in(me("google"), me("passkey"))
    [m] = ws.store.list("member", WS)
    assert m["identities"] == [{"issuer": POOL, "subject": "google"}] and not log(ws, "member.identity_linked")
    ws.confirm("wrkspc-b", ANA, POOL, "google", actor="t")
    for old, new in ((me("stranger"), me("passkey")), (me("google"), me("passkey", address="x@y.example")),
                     (me("google"), me("google"))):
        with pytest.raises(IdentityRefused):
            ws.link_sign_in(old, new)
    ws.link_sign_in(me("google"), me("passkey"))
    assert len(ws.memberships(**me("passkey"))) == len(ws.memberships(**me("google"))) == 2


def raced(ws, change, then):
    """`then` runs on what it read before `change` happened."""
    seen, real = ws.store.list("member"), ws.store.list
    change()
    ws.store.list = lambda kind, workspace=None: [m for m in seen if workspace in (None, m["workspace"])]
    try:
        with pytest.raises(WorkspaceError, match="at the same time"):
            then()
    finally:
        ws.store.list = real


def test_a_suspension_or_removal_at_the_same_time_stands(ws):
    m, token = ws.invite(WS, {"email": "d@acme.example"}, role="admin", actor="t")
    ws.accept(WS, token, login="d@acme.example", email="d@acme.example", issuer=POOL, subject="d")
    d = {"address": "d@acme.example"}
    raced(ws, lambda: ws.update_member(WS, m["id"], actor="t", actor_role="owner", status="suspended"),
          lambda: ws.link_sign_in(me("d", **d), me("d2", **d)))
    assert ws.member(WS, m["id"])["status"] == "suspended" and ws.memberships(**me("d", **d)) == []
    raced(ws, lambda: ws.remove_member(WS, m["id"], actor="t", actor_role="owner"),
          lambda: ws.confirm(WS, "d@acme.example", POOL, "d3", actor="t"))
    assert ws.member(WS, m["id"]) is None


def test_two_accounts_cant_take_one_invitation(ws):
    _, token = ws.invite(WS, {"email": "e@acme.example"}, role="member", actor="t")
    who = {"login": "e@acme.example", "email": "e@acme.example", "issuer": POOL}
    raced(ws, lambda: ws.accept(WS, token, **who, subject="one"), lambda: ws.accept(WS, token, **who, subject="two"))
    assert ws.memberships(**who, subject="one")
    refused(ws, **who, subject="two")


def test_a_suspended_members_address_is_still_theirs(ws):
    m, token = ws.invite(WS, {"email": "d@acme.example"}, role="member", actor="t")
    ws.accept(WS, token, login="d@acme.example", email="d@acme.example", issuer=POOL, subject="d")
    ws.update_member(WS, m["id"], actor="t", actor_role="owner", status="suspended")
    assert ws.memberships("d@acme.example", "d@acme.example", POOL, "d") == []
    with pytest.raises(IdentityRefused):
        ws.memberships("d@acme.example", "d@acme.example", POOL, "d2")


ACCOUNT = {"issuer": POOL, "subject": "ana-1"}


def test_every_request_checks_the_account_web_and_assistant(engine):
    ws = engine.services.workspaces
    ws.create(WS, name="New", actor="t", owner={"name": "Ana", "email": ANA, **ACCOUNT})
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
        assert r.headers["cache-control"] == "no-store"  # a refusal can show the person their account
    assert as_("ana-1", "mcp").status_code == 200


def test_a_session_from_before_accounts_were_kept_signs_in_again(engine):
    auth = AuthConfig(mode="github", secret="x" * 40, client_id="c", client_secret="s")
    client = TestClient(create_app(engine, auth=auth, web_dist=None))
    client.cookies.set(SESSION_COOKIE, SessionSigner(auth.ring()).dumps(session_payload(User(login=ANA, email=ANA))))
    assert client.get("/api/workspaces").status_code == 401


def test_adding_a_sign_in_is_asked_for_recent_and_for_this_browser(engine):
    ws = engine.services.workspaces
    ws.create(WS, name="New", actor="t", owner={"name": "Ana", "email": ANA, "issuer": GITHUB, "subject": "1"})
    auth = AuthConfig(mode="github", secret="x" * 40, client_id="c", client_secret="s")
    oauth = GitHubOAuth(auth)
    oauth.exchange = lambda code: "t"  # type: ignore[method-assign]
    who = {"id": 1}
    oauth.identity = lambda t: User(  # type: ignore[method-assign]
        login="ana", email=ANA, issuer=GITHUB, subject=str(who["id"]))
    app = create_app(engine, auth=auth, oauth=oauth, web_dist=None)

    def browser():
        return TestClient(app, base_url="https://testserver")

    def sign_in(client, account):
        who["id"] = account
        st = client.get("/api/auth/login", follow_redirects=False).headers["location"].split("state=")[1].split("&")[0]
        return client.get(f"/api/auth/callback?code=c&state={st}", follow_redirects=False)

    ana, stranger = browser(), browser()
    assert sign_in(ana, 1).status_code == 302 and WS in [w["id"] for w in ana.get("/api/workspaces").json()]
    # Another account, in her browser or not, isn't added by signing in; hers still works.
    assert sign_in(ana, 2).status_code == 401 and sign_in(stranger, 2).status_code == 401
    assert SESSION_COOKIE not in stranger.cookies and ana.get("/api/workspaces").status_code == 200
    # An operator finds which account was refused in the audit trail too.
    refusals = [e for e in engine.services.audit.outbox.events() if '"denied"' in json.dumps(e)]
    assert refusals and all('"subject": "2"' in json.dumps(e) for e in refusals)
    # Her session's own cookie isn't a request to add one.
    ana.cookies.set(LINK_COOKIE, ana.cookies.get(SESSION_COOKIE), path="/api/auth")
    assert sign_in(ana, 2).status_code == 401
    # An old session can't ask; a recent one can, once.
    signer = SessionSigner(auth.ring())
    old = browser()
    old.cookies.set(SESSION_COOKIE, signer.dumps(session_payload(
        User(login="ana", email=ANA, issuer=GITHUB, subject="1", signed_in_at=int(time.time()) - 1000))))
    assert old.post("/api/auth/link", json={}).status_code == 403
    ana = browser()
    assert sign_in(ana, 1).status_code == 302 and ana.post("/api/auth/link", json={}).status_code == 200
    assert sign_in(ana, 2).status_code == 302 and sign_in(stranger, 2).status_code == 302
    assert sign_in(ana, 3).status_code == 401  # the request was used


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
