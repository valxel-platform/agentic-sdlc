"""Fix 2 (ADR 0008): /mcp and /a2a take only a person's access token for this resource. Each
provider profile refuses an ID token and a token minted for another API by its own rule."""

import json
import time
from io import BytesIO

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from valxel_sdlc.api import mcp as mcp_api
from valxel_sdlc.web.auth import AuthConfig

ISSUER = "https://login.acme.example/oauth2/default"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
JWK = {**json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key())), "kid": "k1", "alg": "RS256", "use": "sig"}
RESOURCE = "https://valxel.example/mcp"
API = "api-client-id"  # Entra's and Keycloak's aud: the API's client ID


class FakeOidc:
    def open(self, req, timeout=None):
        if req.full_url == f"{ISSUER}/.well-known/openid-configuration":
            return BytesIO(json.dumps({"issuer": ISSUER, "jwks_uri": f"{ISSUER}/v1/keys",
                                       "userinfo_endpoint": f"{ISSUER}/v1/userinfo"}).encode())
        if req.full_url == f"{ISSUER}/v1/keys":
            return BytesIO(json.dumps({"keys": [JWK]}).encode())
        raise AssertionError(req.full_url)


def tok(typ="at+jwt", **over):
    now = int(time.time())
    claims = {"iss": ISSUER, "sub": "sub-ana", "client_id": "mcp-client", "aud": RESOURCE, "iat": now,
              "exp": now + 600, "scope": "valxel.read", **over}
    headers = {"kid": "k1"} | ({"typ": typ} if typ else {})
    return jwt.encode({k: v for k, v in claims.items() if v is not None}, KEY, algorithm="RS256", headers=headers)


def verifier(profile="generic", audience=RESOURCE):
    return mcp_api.PersonVerifier(ISSUER, "", frozenset({"mcp-client"}), opener=FakeOidc(), kind="oidc",
                                  profile=profile, audience=audience)


def refused(v, token, says):
    with pytest.raises(mcp_api.NotAPerson, match=says):
        v.claims(token)


@pytest.mark.parametrize("profile", ["generic", "okta"])
def test_generic_takes_an_access_token_for_this_resource(profile):
    v = verifier(profile)
    assert v.claims(tok())["sub"] == "sub-ana"
    assert v.claims(tok(typ="application/at+jwt"))["sub"] == "sub-ana"
    # A provider that doesn't set typ: accepted only when the token isn't addressed to the client.
    assert v.claims(tok(typ=None))["sub"] == "sub-ana"
    assert v.claims(tok(typ="JWT", aud=[RESOURCE, "https://other"]))["sub"] == "sub-ana"


@pytest.mark.parametrize("profile", ["generic", "okta", "entra", "keycloak"])
def test_every_profile_refuses_an_id_token(profile):
    v = verifier(profile, audience=RESOURCE if profile in ("generic", "okta") else API)
    # An ID token: addressed to the client, often with a nonce.
    refused(v, tok(typ="JWT", aud="mcp-client", client_id=None, azp="mcp-client"), "ID token|another API")
    v_no_aud = verifier(profile, audience="")
    refused(v_no_aud, tok(typ="JWT", aud="mcp-client", azp="mcp-client"), "ID token")
    refused(v_no_aud, tok(typ="JWT", aud=API, nonce="n-1", ver="2.0", scp="valxel.read"), "ID token")


@pytest.mark.parametrize("profile", ["generic", "okta", "entra", "keycloak"])
def test_every_profile_refuses_a_token_for_another_api(profile):
    v = verifier(profile, audience=RESOURCE if profile in ("generic", "okta") else API)
    refused(v, tok(aud="https://other-api", ver="2.0", scp="x"), "another API")


def test_generic_refuses_another_token_type():
    refused(verifier(), tok(typ="logout+jwt"), "not an access token")


def test_entra_takes_only_a_v2_delegated_token():
    v = verifier("entra", audience=API)
    good = dict(typ="JWT", aud=API, client_id=None, azp="mcp-client", ver="2.0", scp="valxel.read")
    assert v.claims(tok(**good))["sub"] == "sub-ana"
    refused(v, tok(**(good | {"ver": "1.0"})), "v2")
    # App-only (client credentials): roles, no scp, no person.
    refused(v, tok(**(good | {"scp": None, "roles": ["valxel.read"]})), "no delegated scopes")


def test_keycloak_takes_only_bearer_tokens():
    v = verifier("keycloak", audience=API)
    assert v.claims(keycloak("Bearer"))["sub"] == "sub-ana"
    refused(v, keycloak("ID"), "typ Bearer")


def keycloak(typ_claim):
    now = int(time.time())
    claims = {"iss": ISSUER, "sub": "sub-ana", "azp": "mcp-client", "aud": API, "typ": typ_claim, "iat": now,
              "exp": now + 600}
    return jwt.encode(claims, KEY, algorithm="RS256", headers={"kid": "k1", "typ": "JWT"})


def test_scopes_read_from_scope_or_scp():
    assert mcp_api.token_scopes({"scope": "a b"}) == ["a", "b"]
    assert mcp_api.token_scopes({"scp": ["a", "b"]}) == ["a", "b"]
    assert mcp_api.token_scopes({"scp": "a"}) == ["a"]
    assert mcp_api.token_scopes({}) == []


def test_profile_must_fit_the_provider():
    with pytest.raises(ValueError):
        mcp_api.PersonVerifier(ISSUER, "", frozenset({"c"}), opener=FakeOidc(), kind="oidc", profile="cognito")
    with pytest.raises(ValueError):
        mcp_api.PersonVerifier(ISSUER, "", frozenset({"c"}), opener=FakeOidc(), kind="oidc", profile="auth0ish")


def auth(**kw):
    return AuthConfig(mode="oidc", secret="x" * 40, public_url="https://valxel.example", oidc_issuer=ISSUER, **kw)


def test_settings_default_the_audience_to_the_resource(monkeypatch):
    monkeypatch.setenv("VALXEL_MCP_CLIENT_IDS", "mcp-client")
    s = mcp_api.settings_from_env(auth())
    assert (s["profile"], s["audience"]) == ("generic", RESOURCE)
    monkeypatch.setenv("VALXEL_MCP_AUDIENCE", "urn:valxel:mcp")
    assert mcp_api.settings_from_env(auth())["audience"] == "urn:valxel:mcp"


def test_entra_and_keycloak_need_the_audience_named(monkeypatch):
    monkeypatch.setenv("VALXEL_MCP_CLIENT_IDS", "mcp-client")
    with pytest.raises(RuntimeError, match="VALXEL_MCP_AUDIENCE"):
        mcp_api.settings_from_env(auth(oidc_profile="entra"))
    monkeypatch.setenv("VALXEL_MCP_TOKEN_PROFILE", "keycloak")
    with pytest.raises(RuntimeError, match="VALXEL_MCP_AUDIENCE"):
        mcp_api.settings_from_env(auth())
    monkeypatch.setenv("VALXEL_MCP_AUDIENCE", API)
    assert mcp_api.settings_from_env(auth())["profile"] == "keycloak"
    monkeypatch.setenv("VALXEL_MCP_TOKEN_PROFILE", "cognito")
    with pytest.raises(RuntimeError, match="TOKEN_PROFILE"):
        mcp_api.settings_from_env(auth())


def test_a2a_has_its_own_audience(monkeypatch):
    monkeypatch.setenv("VALXEL_A2A_CLIENT_IDS", "a2a-client")
    monkeypatch.setenv("VALXEL_A2A_AUDIENCE", "urn:valxel:a2a")
    assert mcp_api.settings_from_env(auth(), "VALXEL_A2A_CLIENT_IDS", "/a2a")["audience"] == "urn:valxel:a2a"


def test_strict_mode_needs_the_audience_named_on_oidc():
    env = {"VALXEL_MCP_CLIENT_IDS": "c", "VALXEL_A2A_CLIENT_IDS": "d"}
    got = mcp_api.strict_problems(env, "oidc")
    assert len(got) == 2 and "VALXEL_MCP_AUDIENCE" in got[0] and "VALXEL_A2A_AUDIENCE" in got[1]
    assert mcp_api.strict_problems(env | {"VALXEL_MCP_AUDIENCE": "a", "VALXEL_A2A_AUDIENCE": "b"}, "oidc") == []
    assert mcp_api.strict_problems(env, "cognito") == []  # Cognito can't carry an audience
