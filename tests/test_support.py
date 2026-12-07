"""The Support page and the tool as Grafana's and MLflow's sign-in (valxel_sdlc.support,
web/oidc_provider.py): who may open what, and the authorization-code flow end to end."""

import base64
import hashlib
import json
import secrets
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from valxel_sdlc import support
from valxel_sdlc.api.app import create_app
from valxel_sdlc.web.auth import AuthConfig, User
from valxel_sdlc.web.oidc_provider import Keys, MemoryCodes, OIDCError, Provider, clients_from_env
from valxel_sdlc.workspaces import WorkspaceError

WS = "wrkspc-shared"  # FARM and SHOP
ISSUER = "http://testserver/api/oidc"
GRAFANA_CB = "https://grafana.example.com/login/generic_oauth"
# FARM shares the workspace's clusters (and so their MLflow); SHOP (payments) has its own.
SHARED_PROD = "wrkspc-shared-prod"
MLFLOW_CB = f"https://mlflow.{SHARED_PROD}.example.com/oauth2/callback"
SHOP_CB = "https://mlflow.shop-prod.example.com/oauth2/callback"
RUNTIMES = {
    "FARM": {"cloud": {"placement": "shared", "workspace": WS},
             "data_planes": {"non_production": "wrkspc-shared-nonprod", "production": SHARED_PROD},
             "namespace": "acme", "openchoreo_project": "farm", "components": {"farm-api": "farm-api"},
             "pipeline": ["staging", "production"]},
    "SHOP": {"cloud": {"placement": "dedicated"},
             "data_planes": {"non_production": "shop-nonprod", "production": "shop-prod"},
             "namespace": "acme", "openchoreo_project": "shop", "components": {"shop-api": "shop-api"},
             "pipeline": ["staging", "production"]},
}


def pem() -> str:
    key = ec.generate_private_key(ec.SECP256R1())
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption()).decode()


def sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


CLIENTS = [
    {"id": "grafana", "secret_sha256": sha("g-secret"), "redirect_uri": GRAFANA_CB, "kind": "grafana"},
    {"id": "mlflow-shared-prod", "secret_sha256": sha("m-secret"), "redirect_uri": MLFLOW_CB, "kind": "mlflow",
     "cluster": SHARED_PROD},
    {"id": "mlflow-shop-prod", "secret_sha256": sha("s-secret"), "redirect_uri": SHOP_CB, "kind": "mlflow",
     "cluster": "shop-prod"},
]


def pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    return verifier, base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")


# ---------------------------------------------------------------------- who may open what

def test_members_and_the_support_group_view_admins_edit_and_mlflow_needs_a_grant():
    member = User(login="ben", roles={WS: "member"})
    admin = User(login="asha", roles={WS: "admin"})
    helper = User(login="sam", groups=[f"{WS}/support"], roles={WS: "viewer"})
    outsider = User(login="eve")
    assert support.access(member, "FARM", WS, ["FARM"], []) == support.Access("Viewer", False)
    assert support.access(admin, "FARM", WS, ["FARM"], []) == support.Access("Editor", False)
    # The Support group reaches a product even when their own profile doesn't list it.
    assert support.access(helper, "FARM", WS, [], []).grafana == "Viewer"
    assert support.access(outsider, "FARM", WS, [], ["support"]) == support.Access()
    # MLflow only through a granted group; being an admin isn't enough.
    assert not support.access(admin, "FARM", WS, ["FARM"], ["support"]).mlflow
    assert support.access(helper, "FARM", WS, [], ["support"]).mlflow


def test_mlflow_access_is_granted_per_product_by_existing_groups(engine):
    w = engine.services.workspaces
    w.bootstrap_owner(WS, {"github_login": "asha"})
    assert "support" in {g["slug"] for g in w.groups(WS)}
    assert w.support("FARM") == {"scope": "FARM", "mlflow_groups": [], "version": 0}
    with pytest.raises(WorkspaceError, match="No such groups"):
        w.set_support("FARM", mlflow_groups=["nobody"], actor="asha")
    assert w.set_support("FARM", mlflow_groups=["support"], actor="asha")["version"] == 1
    assert w.support("SHOP")["mlflow_groups"] == []
    # A workspace's own grant, for the MLflow its sharing products share.
    assert w.set_support(WS, mlflow_groups=["support"], actor="asha")["scope"] == WS
    with pytest.raises(WorkspaceError):
        w.delete_group(WS, "support", actor="asha")  # in use
    assert "support.set" in [a["action"] for a in w.store.audit_log(WS)]


def test_clients_are_registered_exactly():
    with pytest.raises(ValueError, match="https"):
        clients_from_env(json.dumps([{**CLIENTS[0], "redirect_uri": "http://grafana.example.com/cb"}]))
    with pytest.raises(ValueError, match="names its cluster"):
        clients_from_env(json.dumps([{**CLIENTS[1], "cluster": ""}]))
    p = Provider(issuer=ISSUER, keys=Keys(pem()), clients=clients_from_env(json.dumps(CLIENTS)), codes=MemoryCodes())
    _, challenge = pkce()
    ok = {"client_id": "grafana", "redirect_uri": GRAFANA_CB, "response_type": "code", "scope": "openid email",
          "code_challenge": challenge, "code_challenge_method": "S256"}
    assert p.check_authorize(ok).kind == "grafana"
    for bad in ({"redirect_uri": GRAFANA_CB + "/x"}, {"code_challenge_method": "plain"}, {"scope": "email"},
                {"response_type": "token"}, {"client_id": "other"}):
        with pytest.raises(OIDCError):
            p.check_authorize({**ok, **bad})


# ---------------------------------------------------------------------- the flow, end to end

@pytest.fixture
def client(engine, monkeypatch):
    monkeypatch.setenv("VALXEL_OIDC_ISSUER", ISSUER)
    monkeypatch.setenv("VALXEL_OIDC_SIGNING_KEY", pem())
    monkeypatch.setenv("VALXEL_OIDC_CLIENTS", json.dumps(CLIENTS))
    monkeypatch.setenv("VALXEL_GRAFANA_URL", "https://grafana.example.com")
    monkeypatch.setenv("VALXEL_MLFLOW_URL", "https://mlflow.{cluster}.example.com")
    from types import SimpleNamespace

    monkeypatch.setattr(engine.services, "snapshot",
                        lambda pid: SimpleNamespace(product=SimpleNamespace(runtime=RUNTIMES.get(pid))))
    w = engine.services.workspaces
    w.bootstrap_owner(WS, {"github_login": "asha"})
    for login, role in (("ben", "member"), ("sam", "viewer")):
        _, token = w.invite(WS, {"github_login": login}, role=role, actor="asha",
                            products=["SHOP"] if login == "sam" else ["FARM"])
        w.accept(WS, token, login=login)
    sam = next(m for m in w.members(WS) if m.get("github_login") == "sam")
    owner = next(m for m in w.members(WS) if m.get("github_login") == "asha")
    w.set_group(WS, "support", members=[owner["id"], sam["id"]], actor="asha")
    with TestClient(create_app(engine, auth=AuthConfig(mode="dev", secret="x" * 40), web_dist=None)) as c:
        yield c


def login(client, name):
    assert client.post("/api/auth/dev-login", json={"login": name, "orgs": ["someone-else"]}).status_code == 200


def sign_in(client, product, to, client_id, redirect, plane=""):
    """Open from the Support page, then come back to authorize as Grafana or oauth2-proxy would."""
    q = f"/api/support/open?product={product}&to={to}" + (f"&plane={plane}" if plane else "")
    opened = client.get(q, follow_redirects=False)
    if opened.status_code != 303:
        return opened, None
    verifier, challenge = pkce()
    r = client.get("/api/oidc/authorize", params={
        "client_id": client_id, "redirect_uri": redirect, "response_type": "code", "scope": "openid profile email",
        "state": "st", "nonce": "nn", "code_challenge": challenge, "code_challenge_method": "S256"},
        follow_redirects=False)
    return r, verifier


def exchange(client, code, verifier, client_id, secret, redirect):
    return client.post("/api/oidc/token", data={"grant_type": "authorization_code", "code": code,
                                               "redirect_uri": redirect, "code_verifier": verifier},
                       auth=(client_id, secret))


def test_a_member_signs_in_to_grafana_as_viewer_for_that_product_only(client):
    disc = client.get("/api/oidc/.well-known/openid-configuration").json()
    assert disc["issuer"] == ISSUER and disc["code_challenge_methods_supported"] == ["S256"]
    login(client, "ben")
    page = client.get("/api/support").json()
    assert [p["product"] for p in page["products"]] == ["FARM"]
    assert [link["to"] for link in page["products"][0]["links"]] == ["grafana"]  # no MLflow grant yet

    r, verifier = sign_in(client, "FARM", "grafana", "grafana", GRAFANA_CB)
    assert r.status_code == 303, r.text
    back = urlparse(r.headers["location"])
    code = parse_qs(back.query)["code"][0]
    assert back.geturl().startswith(GRAFANA_CB) and parse_qs(back.query)["state"] == ["st"]

    assert exchange(client, code, "wrong" * 10, "grafana", "g-secret", GRAFANA_CB).json()["error"] == "invalid_grant"
    # A code is single use: the bad verifier above already spent it.
    r, verifier = sign_in(client, "FARM", "grafana", "grafana", GRAFANA_CB)
    code = parse_qs(urlparse(r.headers["location"]).query)["code"][0]
    assert exchange(client, code, verifier, "grafana", "wrong", GRAFANA_CB).status_code == 401
    tokens = exchange(client, code, verifier, "grafana", "g-secret", GRAFANA_CB).json()
    jwks = client.get("/api/oidc/jwks").json()["keys"][0]
    key = jwt.PyJWK(jwks).key
    claims = jwt.decode(tokens["id_token"], key, algorithms=["ES256"], audience="grafana", issuer=ISSUER)
    assert claims["sub"] == "ben" and claims["groups"] == ["FARM/Viewer"] and claims["nonce"] == "nn"
    assert exchange(client, code, verifier, "grafana", "g-secret", GRAFANA_CB).json()["error"] == "invalid_grant"
    info = client.get("/api/oidc/userinfo", headers={"Authorization": f"Bearer {tokens['access_token']}"}).json()
    assert info["groups"] == ["FARM/Viewer"] and "nonce" not in info

    # SHOP isn't his.
    assert sign_in(client, "SHOP", "grafana", "grafana", GRAFANA_CB)[0].status_code == 403


def test_opening_grafana_directly_is_refused(client):
    login(client, "ben")
    _, challenge = pkce()
    r = client.get("/api/oidc/authorize", params={
        "client_id": "grafana", "redirect_uri": GRAFANA_CB, "response_type": "code", "scope": "openid",
        "code_challenge": challenge, "code_challenge_method": "S256"}, follow_redirects=False)
    assert r.status_code == 403 and "Support page" in r.text
    # An unregistered redirect never gets a code, signed in or not.
    r = client.get("/api/oidc/authorize", params={
        "client_id": "grafana", "redirect_uri": "https://evil.example/cb", "response_type": "code",
        "scope": "openid", "code_challenge": challenge, "code_challenge_method": "S256"}, follow_redirects=False)
    assert r.status_code == 400 and "location" not in r.headers


def test_admins_edit_support_opens_any_product_and_mlflow_follows_the_grant(client, engine):
    login(client, "asha")
    r, verifier = sign_in(client, "SHOP", "grafana", "grafana", GRAFANA_CB)
    code = parse_qs(urlparse(r.headers["location"]).query)["code"][0]
    tokens = exchange(client, code, verifier, "grafana", "g-secret", GRAFANA_CB).json()
    assert jwt.decode(tokens["id_token"], options={"verify_signature": False})["groups"] == ["SHOP/Editor"]

    # Sam is a viewer of SHOP only, but in the Support group: FARM too, as Viewer; no MLflow yet.
    login(client, "sam")
    assert [p["product"] for p in client.get("/api/support").json()["products"]] == ["FARM", "SHOP"]
    assert sign_in(client, "FARM", "mlflow", "mlflow-shared-prod", MLFLOW_CB, plane="prod")[0].status_code == 403
    assert client.put("/api/support/FARM/settings", json={"mlflow_groups": ["support"]}).status_code == 403

    # FARM shares the workspace's MLflow, so its grant is the workspace's; SHOP's is its own.
    login(client, "asha")
    settings = client.get("/api/support/FARM").json()["settings"]
    assert settings["scope"] == WS and settings["shared_by"] == ["FARM"] and settings["mlflow_groups"] == []
    assert client.get("/api/support/SHOP").json()["settings"]["scope"] == "SHOP"
    assert client.put("/api/support/FARM/settings", json={"mlflow_groups": ["support"]}).status_code == 200
    assert engine.services.workspaces.support(WS)["mlflow_groups"] == ["support"]
    assert engine.services.workspaces.support("SHOP")["mlflow_groups"] == []

    login(client, "sam")
    links = client.get("/api/support/FARM").json()["links"]
    assert {(link["to"], link.get("cluster", "")) for link in links} == {
        ("grafana", ""), ("mlflow", SHARED_PROD), ("mlflow", "wrkspc-shared-nonprod")}
    assert "filter by FARM" in next(link for link in links if link["to"] == "mlflow")["detail"]
    # It opens on the agents experiment's traces, every plane's first experiment.
    opened = client.get("/api/support/open?product=FARM&to=mlflow&plane=prod", follow_redirects=False)
    assert opened.status_code == 303
    assert parse_qs(urlparse(opened.headers["location"]).query)["rd"] == ["/#/experiments/1/traces"]
    r, verifier = sign_in(client, "FARM", "mlflow", "mlflow-shared-prod", MLFLOW_CB, plane="prod")
    assert r.status_code == 303 and r.headers["location"].startswith(MLFLOW_CB)
    code = parse_qs(urlparse(r.headers["location"]).query)["code"][0]
    tokens = exchange(client, code, verifier, "mlflow-shared-prod", "m-secret", MLFLOW_CB).json()
    claims = jwt.decode(tokens["id_token"], options={"verify_signature": False})
    assert claims["groups"] == [f"mlflow:{SHARED_PROD}"] and claims["aud"] == "mlflow-shared-prod"
    # The note is for the shared prod cluster: nonprod's note can't open it.
    assert sign_in(client, "FARM", "mlflow", "mlflow-shared-prod", MLFLOW_CB, plane="nonprod")[0].status_code == 403
    # SHOP's own MLflow: not granted. And granted, a SHOP note still can't open the shared one.
    assert sign_in(client, "SHOP", "mlflow", "mlflow-shop-prod", SHOP_CB, plane="prod")[0].status_code == 403
    engine.services.workspaces.set_support("SHOP", mlflow_groups=["support"], actor="asha")
    assert sign_in(client, "SHOP", "mlflow", "mlflow-shared-prod", MLFLOW_CB, plane="prod")[0].status_code == 403
    assert sign_in(client, "SHOP", "mlflow", "mlflow-shop-prod", SHOP_CB, plane="prod")[0].status_code == 303

    signins = [a for a in engine.services.workspaces.store.audit_log(WS) if a["action"] == "support.signin"]
    assert signins and all("client" in a["detail"] for a in signins)


# ---------------------------------------------------------------------- refresh: each one asks again

GRAFANA_SECRET = "g-secret"  # a test client's


def refresh(client, token, client_id="grafana", secret=None):
    return client.post("/api/oidc/token", data={"grant_type": "refresh_token", "refresh_token": token},
                       auth=(client_id, secret or GRAFANA_SECRET))


def signed_in_tokens(client, product="FARM"):
    r, verifier = sign_in(client, product, "grafana", "grafana", GRAFANA_CB)
    code = parse_qs(urlparse(r.headers["location"]).query)["code"][0]
    return exchange(client, code, verifier, "grafana", "g-secret", GRAFANA_CB).json()


def test_a_refresh_rotates_and_a_reused_one_ends_the_line(client):
    assert "refresh_token" in client.get("/api/oidc/.well-known/openid-configuration").json()["grant_types_supported"]
    login(client, "ben")
    first = signed_in_tokens(client)["refresh_token"]
    second = refresh(client, first).json()
    assert second["refresh_token"] != first
    claims = jwt.decode(second["id_token"], options={"verify_signature": False})
    assert claims["groups"] == ["FARM/Viewer"] and "nonce" not in claims
    # The first again, as a stolen copy would be: refused, and the line it belongs to is over.
    assert refresh(client, first).json()["error"] == "invalid_grant"
    assert refresh(client, second["refresh_token"]).json()["error"] == "invalid_grant"
    # Only the client it was issued to may use it.
    third = signed_in_tokens(client)["refresh_token"]
    assert refresh(client, third, "mlflow-shared-prod", "m-secret").json()["error"] == "invalid_grant"


def test_removed_from_the_workspace_ends_it_at_the_next_refresh(client, engine):
    login(client, "ben")
    token = signed_in_tokens(client)["refresh_token"]
    w = engine.services.workspaces
    ben = next(m for m in w.members(WS) if m.get("github_login") == "ben")
    w.update_member(WS, ben["id"], actor="asha", actor_role="owner", status="suspended")
    r = refresh(client, token)
    assert r.status_code == 400 and "no longer have access" in r.json()["error_description"]
    assert "support.refresh" in [a["action"] for a in w.store.audit_log(WS)]


def test_signing_out_of_the_tool_ends_it_and_a_role_change_follows(client, engine):
    login(client, "sam")  # Support group: Viewer of FARM
    token = signed_in_tokens(client)["refresh_token"]
    w = engine.services.workspaces
    sam = next(m for m in w.members(WS) if m.get("github_login") == "sam")
    w.update_member(WS, sam["id"], actor="asha", actor_role="owner", role="admin")
    fresh = refresh(client, token).json()
    assert jwt.decode(fresh["id_token"], options={"verify_signature": False})["groups"] == ["FARM/Editor"]
    assert client.post("/api/auth/logout").status_code in (200, 204)
    assert refresh(client, fresh["refresh_token"]).json()["error"] == "invalid_grant"


class Observer:
    """The OpenChoreo integration's observer reads, as the Support page uses them."""

    def __init__(self):
        self.calls = []

    def observe(self, **kw):
        self.calls.append(("observe", kw))
        return {"available": True, "logs": [f"line {i}" for i in range(400)], "metrics": {}}

    def trace_spans(self, **kw):
        self.calls.append(("trace_spans", kw))
        return {"available": True, "spans": [
            {"span_id": "a", "parent": None, "name": "POST /orders", "duration_ms": 900, "status": "error"},
            {"span_id": "b", "parent": "a", "name": "INSERT orders", "duration_ms": 850, "status": "error",
             "message": "duplicate key: card 4111..."}]}

    def span_details(self, **kw):
        self.calls.append(("span_details", kw))
        return {"attributes": {"http.route": "/orders", "db.statement": "INSERT ... 4111"}, "resource": {}}


TID = "4bf92f3577b34da6a3ce929d0e0e4736"


def test_support_reads_a_products_logs_and_traces_through_the_observer_and_only_its_own(client, engine,
                                                                                         monkeypatch):
    oc = Observer()
    monkeypatch.setattr(engine.services, "openchoreo", oc)
    login(client, "ben")  # FARM's member; FARM is general
    seen = client.get("/api/support/FARM").json()["observe"]
    assert seen == {"components": ["farm-api"], "environments": ["staging", "production"], "logs": True,
                    "traces": True}
    got = client.get("/api/support/FARM/logs", params={"component": "farm-api", "minutes": 5000}).json()
    assert got["available"] and len(got["lines"]) == support.MAX_LOG_LINES and got["minutes"] == 24 * 60
    # Every read is pinned to the product's own namespace and project, whatever is asked.
    assert oc.calls[-1] == ("observe", {"component": "farm-api", "env": "production", "project": "farm",
                                        "namespace": "acme", "minutes": 1440, "search": "", "until": None})
    # A dashboard panel's link reads the window it shows: Grafana gives its end in epoch milliseconds.
    got = client.get("/api/support/FARM/logs", params={"component": "farm-api", "minutes": 30,
                                                       "until": "1764500000000"}).json()
    assert got["until"] == "2025-11-30T10:53:20+00:00"
    assert oc.calls[-1][1]["until"].isoformat() == "2025-11-30T10:53:20+00:00"
    assert client.get("/api/support/FARM/logs", params={"component": "shop-api"}).status_code == 400
    assert client.get("/api/support/FARM/logs", params={"component": "farm-api", "env": "qa"}).status_code == 400
    assert client.get("/api/support/SHOP/logs", params={"component": "shop-api"}).status_code == 403
    trace = client.get(f"/api/support/FARM/traces/{TID}", params={"env": "staging"}).json()
    assert [s["name"] for s in trace["spans"]] == ["POST /orders", "INSERT orders"]
    assert trace["summary"]["failed_at"]["message"].startswith("duplicate key")  # general: kept
    assert trace["summary"]["failed_at"]["attributes"] == {"http.route": "/orders"}  # never db.statement
    assert all(kw["project"] == "farm" for name, kw in oc.calls if name == "trace_spans")

    login(client, "sam")  # the workspace's Support group; SHOP is payments
    seen = client.get("/api/support/SHOP").json()["observe"]
    assert seen["traces"] and not seen["logs"]
    r = client.get("/api/support/SHOP/logs", params={"component": "shop-api"})
    assert r.status_code == 403 and "workspace admin" in r.json()["detail"]
    trace = client.get(f"/api/support/SHOP/traces/{TID}").json()
    assert "message" not in trace["summary"]["failed_at"]  # payments: an error's text can quote the request
    assert client.get("/api/support/SHOP/traces/not-a-trace").status_code == 400

    login(client, "asha")
    assert client.put("/api/support/SHOP/settings", json={"mlflow_groups": ["support"]}).status_code == 200
    login(client, "sam")
    assert client.get("/api/support/SHOP/logs", params={"component": "shop-api"}).status_code == 200


def test_a_logs_window_ends_now_unless_a_past_time_is_given():
    assert support.window_end("") is None
    assert support.window_end("2999-01-01T00:00:00Z") is None  # the future reads up to now
    assert support.window_end("yesterday") is None
    assert support.window_end("2026-11-30T10:00:00Z").isoformat() == "2026-11-30T10:00:00+00:00"
    assert support.window_end("2026-11-30T10:00:00").tzinfo is not None


def test_each_built_planes_mlflow_is_a_client_without_registering_it(monkeypatch):
    from valxel_sdlc import dataplanes
    from valxel_sdlc.web.oidc_provider import Clients

    key = pem()
    clients = Clients(clients_from_env(json.dumps(CLIENTS)), plane_domain="planes.acme.example", signing_key=key)
    c = clients.get("mlflow-cln-prod")
    assert c.kind == "mlflow" and c.cluster == "cln-prod"
    assert c.redirect_uri == "https://mlflow.cln-prod.planes.acme.example/oauth2/callback"
    assert c.check_secret(dataplanes.mlflow_signin_secret("cln-prod", key))
    assert not c.check_secret(dataplanes.mlflow_signin_secret("cln-nonprod", key))
    # Registered clients still come first; anything that isn't a plane's MLflow is unknown.
    assert clients.get(CLIENTS[0]["id"]).kind == CLIENTS[0]["kind"]
    for unknown in ("mlflow-", "grafana-cln-prod", "mlflow-cln-staging", "mlflow-a/b-prod", "cln-prod"):
        assert clients.get(unknown) is None
    # Without the plane domain, no plane clients.
    assert Clients({}, plane_domain="", signing_key=key).get("mlflow-cln-prod") is None


def test_a_built_planes_mlflow_answers_under_the_plane_domain(monkeypatch):
    monkeypatch.setenv("VALXEL_MLFLOW_URL", "https://mlflow.{cluster}.aws.example.com")
    monkeypatch.setenv("VALXEL_PLANE_DOMAIN", "planes.acme.example")
    gcp = {"cloud": {"provider": "gcp"}}
    assert support.mlflow_url("cln-prod", gcp) == "https://mlflow.cln-prod.planes.acme.example"
    assert support.mlflow_url("shop-prod", {"cloud": {"provider": "aws"}}) == "https://mlflow.shop-prod.planes.acme.example"
    assert support.mlflow_url("shop-prod") == "https://mlflow.shop-prod.aws.example.com"
