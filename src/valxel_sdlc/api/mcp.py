"""Valxel over MCP: a person's assistant reads their inbox, features, documents and traces, starts
intents, and decides gates, as that person.

Served at /mcp (streamable HTTP) when VALXEL_MCP_CLIENT_IDS is set. Every call carries an access
token from the platform's Cognito user pool (deploy/cognito.yaml's MCP client: authorization code
with PKCE). The token has to be a person's: issued to one of the listed clients, with a `username`
and the openid scope. A client-credentials token (an agent or a service, no person behind it) is
refused outright, for reading as much as for deciding.

Each tool calls the HTTP API in-process as that person, so the API's rules apply unchanged: which
products they see, who may decide a gate, the four-hour sign-in limit for approvers. A decision
records the person as its approver and `via: mcp` (the call's session says idp mcp). An access token says nothing of a passkey, so
approving through a workspace group, which needs one, is refused here with the API's own message:
decide those in the web app. Approving many gates at once is not offered.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.request import Request, build_opener

from ..web.auth import SESSION_COOKIE, AuthConfig, SessionSigner
from ..web.identity import subject_of

USERINFO_TTL = 300  # seconds a token's verified email is reused for


def default_opener() -> Any:
    return build_opener()


class NotAPerson(Exception):
    pass


# Token profiles (ADR 0008, fix 2): how each kind of provider marks an access token apart from an ID
# token. Each issuer is checked by its own profile's rule only.
PROFILES = ("generic", "okta", "entra", "keycloak", "cognito")
AT_JWT = ("at+jwt", "application/at+jwt")  # RFC 9068's typ
ID_TOKEN_CLAIMS = ("nonce", "at_hash", "c_hash")  # OpenID Connect puts these in ID tokens, never access tokens
ALGORITHMS = ["RS256", "PS256", "ES256"]


def token_scopes(claims: dict) -> list[str]:
    """The scopes a token carries: `scope` (a string: RFC 9068, Cognito, Keycloak, Auth0) or `scp`
    (Okta: a list; Entra: a string)."""
    got = claims.get("scope") if claims.get("scope") is not None else claims.get("scp")
    if isinstance(got, (list, tuple)):
        return [str(s) for s in got]
    return str(got or "").split()


@dataclass
class PersonVerifier:
    """Checks an access token and finds the person it was issued to.

    kind cognito: the platform's Cognito user pool (its JWKS at the issuer, userInfo at its domain).
    kind oidc: any OpenID provider whose access tokens are JWTs (RFC 9068: Okta, Entra ID, Keycloak,
    Auth0...), found from its discovery document; the token names its client in `client_id` (or
    `azp`), and a client acting for itself (sub = client_id) is no person. Google's access tokens
    are opaque, so a Google-only installation serves no MCP (settings_from_env says so).

    `profile` says how this provider marks an access token (PROFILES): generic and okta by RFC
    9068's `typ: at+jwt`, entra by a v2 token with delegated scopes (`scp`), keycloak by its `typ:
    Bearer` claim, cognito by `token_use`. Every profile refuses a token addressed to one of the
    clients (an ID token) or carrying an ID token's claims. `audience`, when set, must be in `aud`
    (RFC 8707): a token minted for another API is refused."""

    issuer: str  # https://cognito-idp.<region>.amazonaws.com/<pool id>, or the OIDC issuer
    domain: str  # cognito: the pool's managed login domain, for /oauth2/userInfo; oidc: unused
    client_ids: frozenset[str]
    opener: Any = None
    kind: str = "cognito"
    profile: str = ""  # PROFILES; "" = cognito for kind cognito, generic for kind oidc
    audience: str = ""  # what `aud` must contain; "" = not checked (Cognito can't set one)
    _keys: dict = field(default_factory=dict)
    _keys_at: float = 0.0
    _people: dict = field(default_factory=dict)  # sha256(token) -> (until, person)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _discovery: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.issuer = self.issuer.rstrip("/")
        self.domain = self.domain.removeprefix("https://").rstrip("/")
        self.opener = self.opener or default_opener()
        self.profile = (self.profile or ("cognito" if self.kind == "cognito" else "generic")).lower()
        if self.profile not in PROFILES or (self.profile == "cognito") != (self.kind == "cognito"):
            raise ValueError(f"token profile {self.profile!r} doesn't fit a {self.kind} provider")

    def _get(self, url: str, token: str = "") -> dict:
        headers = {"Accept": "application/json"} | ({"Authorization": f"Bearer {token}"} if token else {})
        with self.opener.open(Request(url, headers=headers), timeout=15) as resp:
            return json.loads(resp.read())

    def _endpoint(self, which: str) -> str:
        """cognito: its fixed URLs; oidc: from the discovery document, whose issuer must match."""
        if self.kind == "cognito":
            return {"jwks_uri": f"{self.issuer}/.well-known/jwks.json",
                    "userinfo_endpoint": f"https://{self.domain}/oauth2/userInfo"}[which]
        if not self._discovery:
            got = self._get(f"{self.issuer}/.well-known/openid-configuration")
            if str(got.get("issuer", "")).rstrip("/") != self.issuer:
                raise NotAPerson("the identity provider's discovery document names another issuer")
            self._discovery = got
        url = str(self._discovery.get(which) or "")
        if not url.startswith("https://"):
            raise NotAPerson(f"the identity provider publishes no https {which}")
        return url

    def _key(self, kid: str) -> Any:
        import jwt

        with self._lock:
            if kid not in self._keys and time.time() - self._keys_at > 60:
                self._keys = {k["kid"]: k for k in self._get(self._endpoint("jwks_uri")).get("keys", [])}
                self._keys_at = time.time()
            if kid not in self._keys:
                raise NotAPerson("signed with a key the user pool doesn't publish")
            return jwt.PyJWK(self._keys[kid]).key

    def claims(self, token: str) -> dict:
        """The token's claims, once it is a person's access token for one of the MCP clients."""
        import jwt

        try:
            header = jwt.get_unverified_header(token)
            claims = jwt.decode(token, key=self._key(str(header.get("kid", ""))), algorithms=ALGORITHMS,
                                issuer=self.issuer, audience=self.audience or None, leeway=30,
                                options={"require": ["exp", "iat", "iss", "sub"], "verify_aud": bool(self.audience)})
        except NotAPerson:
            raise
        except jwt.InvalidAudienceError as exc:
            raise NotAPerson("issued for another API: its audience isn't this one") from exc
        except Exception as exc:  # a bad signature, the wrong issuer, expired, not a JWT
            raise NotAPerson(f"the token didn't check out: {type(exc).__name__}") from exc
        if self.kind == "oidc":
            self._an_access_token(header, claims)
            client = claims.get("client_id") or claims.get("azp")
            if client not in self.client_ids:
                raise NotAPerson("issued to a client that isn't one of Valxel's MCP clients")
            if str(claims["sub"]) == str(client):
                raise NotAPerson("not issued to a person")
            return claims
        if claims.get("token_use") != "access":
            raise NotAPerson("not an access token")
        if claims.get("client_id") not in self.client_ids:
            raise NotAPerson("issued to a client that isn't one of Valxel's MCP clients")
        # A person signed in: client-credentials tokens carry no username and can't hold openid.
        if not claims.get("username") or "openid" not in token_scopes(claims):
            raise NotAPerson("not issued to a person")
        return claims

    def _an_access_token(self, header: dict, claims: dict) -> None:
        """Refuse an ID token, by this provider's own rule (the class docstring)."""
        aud = claims.get("aud")
        audiences = {aud} if isinstance(aud, str) else {str(a) for a in (aud or [])}
        if audiences & self.client_ids:
            raise NotAPerson("an ID token (addressed to the client itself), not an access token")
        if any(k in claims for k in ID_TOKEN_CLAIMS):
            raise NotAPerson("an ID token, not an access token")
        if self.profile == "entra":
            if str(claims.get("ver")) != "2.0":
                raise NotAPerson("not an Entra v2 access token: set accessTokenAcceptedVersion to 2 on the API's "
                                 "app registration")
            if not claims.get("scp"):  # an app-only token carries roles and no scp: no person behind it
                raise NotAPerson("not issued to a person: no delegated scopes (scp)")
        elif self.profile == "keycloak":
            if claims.get("typ") != "Bearer":
                raise NotAPerson("not an access token: Keycloak marks those typ Bearer")
        elif str(header.get("typ", "")).lower() not in AT_JWT and "typ" in header and \
                str(header["typ"]).upper() != "JWT":
            raise NotAPerson(f"not an access token: typ is {header['typ']!r}")

    def person(self, token: str) -> dict:
        """{login, name, email, signed_in_at, strong} for the person the token was issued to."""
        digest = hashlib.sha256(token.encode()).hexdigest()
        now = time.time()
        with self._lock:
            hit = self._people.get(digest)
            if hit and hit[0] > now:
                return hit[1]
        claims = self.claims(token)
        info = self._get(self._endpoint("userinfo_endpoint"), token)
        email = str(info.get("email") or "").strip().lower()
        if not email or str(info.get("email_verified")).lower() != "true":
            raise NotAPerson("the person's email address isn't verified")
        if str(info.get("sub") or "") != str(claims["sub"]):
            raise NotAPerson("the user pool answered for someone else")
        person = {"login": email, "email": email, "issuer": self.issuer, "subject": subject_of(claims),
                  "name": str(info.get("name") or email.split("@", 1)[0]),
                  # Approvers sign in again every four hours: counted from this token's sign-in.
                  "signed_in_at": int(claims.get("auth_time") or claims["iat"]),
                  # An access token carries no proof of a passkey: never two factors here.
                  "strong": False}
        with self._lock:
            self._people = {k: v for k, v in self._people.items() if v[0] > now}
            self._people[digest] = (min(now + USERINFO_TTL, float(claims["exp"])), person)
        return person


def settings_from_env(auth: AuthConfig, var: str = "VALXEL_MCP_CLIENT_IDS", path: str = "/mcp") -> dict | None:
    """What /mcp (or /a2a, with its own clients) needs, or None when it is off.

    On an OIDC provider the audience (VALXEL_MCP_AUDIENCE, VALXEL_A2A_AUDIENCE) is what the
    provider puts in `aud` for this resource: by default the resource URL (Okta, Auth0 and other
    RFC 8707 providers); Entra and Keycloak put the API's client ID there, so for them it must be
    set. The profile is VALXEL_MCP_TOKEN_PROFILE, or entra for the entra sign-in profile, else generic."""
    ids = frozenset(c.strip() for c in os.environ.get(var, "").split(",") if c.strip())
    if not ids:
        return None
    resource = f"{auth.public_url}{path}"
    audience_var = var.replace("CLIENT_IDS", "AUDIENCE")
    audience = os.environ.get(audience_var, "").strip()
    if auth.mode == "oidc" and auth.oidc_issuer:
        if auth.oidc_profile == "google":
            raise RuntimeError(f"{var} is set, but Google's access tokens are opaque and can't be checked here: "
                               "serve MCP through an identity provider that issues JWT access tokens")
        profile = (os.environ.get("VALXEL_MCP_TOKEN_PROFILE") or
                   ("entra" if auth.oidc_profile == "entra" else "generic")).strip().lower()
        if profile not in PROFILES or profile == "cognito":
            raise RuntimeError(f"VALXEL_MCP_TOKEN_PROFILE is one of generic, okta, entra or keycloak, not {profile!r}")
        if not audience and profile in ("entra", "keycloak"):
            raise RuntimeError(f"{var} is set on {profile}: set {audience_var} to the API's client ID, which the "
                               "provider puts in the access token's aud")
        return {"issuer": auth.oidc_issuer.rstrip("/"), "domain": "", "client_ids": ids, "kind": "oidc",
                "profile": profile, "audience": audience or resource, "resource": resource}
    if not (auth.cognito_issuer and auth.cognito_domain):
        raise RuntimeError(f"{var} needs the Cognito user pool (VALXEL_COGNITO_ISSUER and VALXEL_COGNITO_DOMAIN) "
                           "or OIDC sign-in (VALXEL_AUTH=oidc)")
    # Cognito access tokens carry no aud: the client they were issued to stands in for one.
    return {"issuer": auth.cognito_issuer, "domain": auth.cognito_domain, "client_ids": ids, "kind": "cognito",
            "profile": "cognito", "audience": "", "resource": resource}


def strict_problems(env, auth_mode: str) -> list[str]:
    """Strict mode: on an OIDC provider, /mcp and /a2a name their audience explicitly; and no
    assistant gets every scope by default."""
    out = (["VALXEL_MCP_LEGACY_SCOPES is on: a token without Valxel's scopes would be treated as read, intent and "
            "decide. Turn it off; clients ask for valxel.read, valxel.intent or valxel.decide"]
           if legacy_scopes(env) else [])
    if auth_mode != "oidc":
        return out
    return out + [f"{var} is set but {var.replace('CLIENT_IDS', 'AUDIENCE')} isn't: name the audience the identity "
            "provider puts in access tokens for this resource, so a token for another API is refused"
            for var in ("VALXEL_MCP_CLIENT_IDS", "VALXEL_A2A_CLIENT_IDS")
            if env.get(var, "").strip() and not env.get(var.replace("CLIENT_IDS", "AUDIENCE"), "").strip()]


class ApiError(Exception):
    def __init__(self, status: int, detail: Any) -> None:
        super().__init__(f"{status}: {detail}")
        self.status, self.detail = status, detail


class ScopeRefused(ApiError):
    """The assistant's token lacks the scope the route needs (fix 4): a 403 the API never saw."""


# Fix 4 (ADR 0008): what the person let this assistant do. Each route an assistant reaches needs
# one scope; a route not listed is refused. intent and decide include read. A scope only narrows:
# the API still checks the person's own rights on every call.
SCOPES = ("read", "intent", "decide")
_ROUTES = [(m, re.compile(f"^{p}$"), scope) for m, p, scope in [
    ("GET", r"/me", "read"), ("GET", r"/inbox", "read"), ("GET", r"/features", "read"),
    ("GET", r"/features/[^/]+", "read"), ("GET", r"/features/[^/]+/artifacts/[^/]+", "read"),
    ("GET", r"/features/[^/]+/decisions/[^/]+/brief", "read"), ("GET", r"/features/[^/]+/trace", "read"),
    ("GET", r"/intake", "read"), ("GET", r"/intake/[^/]+", "read"),
    ("POST", r"/intake", "intent"), ("POST", r"/intake/[^/]+/messages", "intent"),
    ("POST", r"/intake/[^/]+/submit", "intent"), ("POST", r"/incidents", "intent"),
    ("POST", r"/features/[^/]+/decisions/[^/]+", "decide"),
    ("POST", r"/workspaces/[^/]+/pause", "decide"),  # the kill switch (fix 8): an admin's, with decide
]]


def required_scope(method: str, path: str) -> str | None:
    """The scope a route needs, or None: not a route assistants may reach."""
    return next((scope for m, rx, scope in _ROUTES if m == method.upper() and rx.match(path)), None)


def scope_names(kind: str, env=None) -> dict[str, str]:
    """The token scope that grants each of SCOPES: VALXEL_MCP_SCOPE_READ and so on, else valxel.read
    (Cognito: valxel/read, its resource server's prefix)."""
    env = env if env is not None else os.environ
    sep = "/" if kind == "cognito" else "."
    return {s: env.get(f"VALXEL_MCP_SCOPE_{s.upper()}", "").strip() or f"valxel{sep}{s}" for s in SCOPES}


def granted(token_scope_list: list[str], names: dict[str, str], legacy: bool = False) -> frozenset[str]:
    """Which of SCOPES a token grants. legacy (VALXEL_MCP_LEGACY_SCOPES=on, for one release): a token
    with none of Valxel's scopes gets all three, as before scopes existed."""
    have = {s for s, name in names.items() if name in token_scope_list}
    if not have and legacy:
        return frozenset(SCOPES)
    if have & {"intent", "decide"}:
        have.add("read")
    return frozenset(have)


def legacy_scopes(env=None) -> bool:
    env = env if env is not None else os.environ
    return env.get("VALXEL_MCP_LEGACY_SCOPES", "").strip().lower() == "on"


async def call_api(app: Any, signer: SessionSigner, person: dict, method: str, path: str, body: dict | None = None,
                   params: dict | None = None, *, via: str = "mcp", via_client: str = "",
                   scopes: frozenset[str] | None = None) -> Any:
    """`app`'s API as `person`, in-process: its own rules decide what they may see and do. `via` and
    `client` (the OAuth client the token was issued to) ride in the signed session, so the audit
    trail records which assistant or agent acted for the person (valxel_sdlc.audit_events).
    `scopes` (granted()) is what the token lets the assistant do: the route's scope must be in it
    (fix 4), checked here, before the API, on every call."""
    import httpx

    need = required_scope(method, path)
    if scopes is not None:
        from .. import authz

        authz.shadow("assistant.call", authz.Subject(login=str(person.get("login", "")), kind="assistant",
                                                     scopes=frozenset(scopes)),
                     authz.Resource("route", f"{method.upper()} {path}"), {"needs": need},
                     need is not None and need in scopes)
        if need is None:
            raise ScopeRefused(403, f"assistants can't reach {method.upper()} {path}")
        if need not in scopes:
            raise ScopeRefused(403, f"this assistant wasn't granted the {need} scope; the person can grant it "
                                    "when they connect it")
    # A session for this one call, never sent anywhere. idp mcp marks what it decides (api/routers/features.py).
    cookie = signer.dumps({**person, "orgs": [], "teams": [], "avatar_url": "", "idp": "mcp",
                           "via": via, "client": via_client[:300], "scope": need or "",
                           "exp": int(time.time()) + 60})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://valxel.internal",
                                 cookies={SESSION_COOKIE: cookie}, timeout=60) as client:
        r = await client.request(method, "/api" + path, json=body, params=params)
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail")
        except ValueError:
            detail = r.text[:300]
        raise ApiError(r.status_code, detail)
    return r.json() if r.headers.get("content-type", "").startswith("application/json") else r.text


def build(app: Any, signer: SessionSigner, verifier: PersonVerifier, resource: str, refused=None, grants=None) -> Any:
    """The MCP server, its tools calling `app` (the API) as the token's person, within the token's
    scopes (fix 4). `refused(why)` records a token or a call turned away (valxel_sdlc.audit_events).
    `grants()` is the assistant grants store (web/assistant_grants.py, fix 5): a client the person or
    an admin revoked is refused, whatever its token."""
    names, legacy = scope_names(verifier.kind), legacy_scopes()
    from mcp.server.auth.middleware.auth_context import get_access_token
    from mcp.server.auth.provider import AccessToken
    from mcp.server.auth.settings import AuthSettings
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError

    class Verifier:
        async def verify_token(self, token: str) -> AccessToken | None:
            import anyio

            try:
                person = await anyio.to_thread.run_sync(verifier.person, token)
                claims = verifier.claims(token)
                client = str(claims.get("client_id") or claims.get("azp"))
                if grants is not None and not await anyio.to_thread.run_sync(
                        grants().use, person["login"], client, token_scopes(claims)):
                    raise NotAPerson("this assistant was revoked for the person")
            except NotAPerson as exc:
                if refused is not None:
                    why = str(exc) if "revoked" in str(exc) else "not a person's token"
                    await anyio.to_thread.run_sync(refused, why)
                return None
            except Exception:  # noqa: BLE001 - the user pool unreachable: no access, never an error page
                return None
            return AccessToken(token=token, client_id=client,
                               scopes=token_scopes(claims),
                               expires_at=int(claims["exp"]), subject=str(claims["sub"]),
                               claims={"person": person})

    server = MCPServer(
        name="valxel",
        instructions="Valxel's software delivery: your inbox of gates to decide, features and their documents, "
                     "traces, and new intents. You act as the person who signed in; Valxel's own rules decide "
                     "what they may see and decide.",
        token_verifier=Verifier(),
        # The verifier checks the audience (or, on Cognito, the client the token was issued to). Only
        # Cognito puts openid in an access token; Entra and others don't.
        auth=AuthSettings(issuer_url=verifier.issuer, resource_server_url=resource,
                          required_scopes=["openid"] if verifier.kind == "cognito" else None,
                          validate_token_resource=False),
    )

    async def call(method: str, path: str, body: dict | None = None, params: dict | None = None) -> Any:
        token = get_access_token()
        person = ((token.claims or {}).get("person") if token else None)
        if not person:
            raise ToolError("Sign in first")
        try:
            return await call_api(app, signer, person, method, path, body, params, via="mcp",
                                  via_client=str(getattr(token, "client_id", "") or ""),
                                  scopes=granted(list(getattr(token, "scopes", None) or []), names, legacy))
        except ScopeRefused as exc:
            if refused is not None:
                import anyio

                await anyio.to_thread.run_sync(refused, str(exc.detail))
            raise ToolError(str(exc)) from exc
        except ApiError as exc:
            raise ToolError(str(exc)) from exc

    @server.tool()
    async def whoami() -> dict:
        """Who you are to Valxel, and the products you can see."""
        return await call("GET", "/me")

    @server.tool()
    async def inbox(mine: bool = True, product_id: str = "") -> list[dict]:
        """Gates and escalations waiting for a decision. mine=true: only those you may decide."""
        return await call("GET", "/inbox", params={"mine": str(mine).lower(), **({"product_id": product_id} if product_id else {})})

    @server.tool()
    async def features(product_id: str = "") -> list[dict]:
        """The features you can see, with where each one is."""
        return await call("GET", "/features", params={"product_id": product_id} if product_id else None)

    @server.tool()
    async def feature(feature_id: str) -> dict:
        """One feature: its phases, gates, decisions so far and what it is waiting for."""
        return await call("GET", f"/features/{feature_id}")

    @server.tool()
    async def artifact(feature_id: str, kind: str) -> Any:
        """A feature's document, e.g. prd, spec, hld, plan or release_notes."""
        return await call("GET", f"/features/{feature_id}/artifacts/{kind}")

    @server.tool()
    async def decision_brief(feature_id: str, interrupt_id: str) -> dict:
        """What a waiting gate asks you to decide, and what's known to decide it."""
        return await call("GET", f"/features/{feature_id}/decisions/{interrupt_id}/brief")

    @server.tool()
    async def decide(feature_id: str, interrupt_id: str, decision: str, feedback: str = "",
                     rule_answers: list[dict] | None = None) -> dict:
        """Decide a gate you are an approver of, as yourself: approve, revise (with feedback) or abort.

        Ask the person first and pass their words as feedback: the decision is recorded as theirs. Where the gate has
        rule_proposals, ask about each, at most three at a time, and pass what they said in rule_answers:
        [{id, answer: keep|change|drop|unsure, statement (change), who (unsure), checked (true only if they say they
        read the source and it says this)}]. Never answer one for them."""
        return await call("POST", f"/features/{feature_id}/decisions/{interrupt_id}",
                          {"decision": decision, "feedback": feedback,
                           **({"rule_answers": rule_answers} if rule_answers else {})})

    @server.tool()
    async def trace(feature_id: str) -> dict:
        """From the feature's goals and criteria to its PRs, tests, deployments and incidents."""
        return await call("GET", f"/features/{feature_id}/trace")

    @server.tool()
    async def start_intent(text: str) -> dict:
        """Start describing something you want built; the intake agent answers and asks what it needs."""
        session = await call("POST", "/intake", {})
        return await call("POST", f"/intake/{session['id']}/messages", {"text": text})

    @server.tool()
    async def continue_intent(intent_id: str, text: str) -> dict:
        """Answer the intake agent on an intent you started."""
        return await call("POST", f"/intake/{intent_id}/messages", {"text": text})

    @server.tool()
    async def submit_intent(intent_id: str) -> dict:
        """Submit a finished intent: it becomes a feature in its product's pipeline."""
        return await call("POST", f"/intake/{intent_id}/submit", {})

    @server.tool()
    async def pause_workspace(workspace: str, reason: str) -> dict:
        """Stop Valxel's agents in a workspace you're an admin of, at once: for prompt injection or a
        runaway. Ask the person first. Resuming is in the web app, after a recent sign-in."""
        return await call("POST", f"/workspaces/{workspace}/pause", {"reason": reason})

    @server.tool()
    async def intents() -> list[dict]:
        """The intents you've started, submitted or not."""
        return await call("GET", "/intake")

    return server
