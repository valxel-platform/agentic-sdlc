"""Git for agent sessions without GitHub tokens in the sandbox (the engineering review's egress
recommendation; ADR 0008).

A coder session used to get a token for its one repository, and an architect a read token for the
repos it reads. Narrow as they were, both sat in the sandbox, where code the session runs (a
dependency's script, a prompt-injected command) could read them, and the sandbox could reach all of
github.com: a branch pushed to someone else's repository was a way out.

With the broker on (VALXEL_GIT_BROKER_URL and VALXEL_GIT_BROKER_KEY), the session gets a *pass*
instead of tokens:

    tool  ── seal({session, write repo, read repos, their tokens, expiry}) ──▶ pass (AES-GCM)
    sandbox  git remote = <broker>/git/<owner>/<repo>.git, password = pass
    egress proxy  opens the pass with the same key, checks the repository and the operation,
                  puts the real token on the request and sends it to github.com

- The tokens are encrypted in the pass: useless without the key, which only the tool and the
  proxy hold. The pass is useless outside the cluster: only the proxy accepts it.
- Push (git-receive-pack) only to the session's own repository; fetch only from the repositories
  the session was given. Nothing else on github.com is reachable through the broker, and the
  proxy no longer tunnels to github.com directly (egress_proxy.allow_list).
- A pass expires with the session (its timeout plus a margin), and the tokens in it within the hour
  anyway. When a session ends sooner (finished, failed, killed), its pass stops working at once
  (fix 6, ADR 0008): the tool revokes its installation tokens at GitHub (they're minted per
  session, never shared) and records the session as ended; every proxy replica polls the tool for
  ended sessions (`ended_since`) and refuses their passes. A proxy that can't reach the tool for
  STALE_S seconds refuses every pass: a revocation that silently stops working is worse than a
  short git outage (decision D3).
- Every brokered request is logged by the proxy with the session, repository, operation and bytes.

Without the broker, sessions clone from github.com with the token as before: laptops without the
key, and tests.
"""

from __future__ import annotations

import base64
import json
import os
import re
import secrets
import time
from dataclasses import dataclass, field

PREFIX = "vxg1."  # a pass, version 1
_REPO = re.compile(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9_.-]{1,100}")
_URL = re.compile(r"https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?")
MARGIN_S = 900  # a pass outlives its session's timeout by this much
POLL_S = 10  # how often a proxy asks the tool for ended sessions
STALE_S = 120  # a proxy that hasn't heard from the tool for this long refuses every pass
ENDED_PATH = "/internal/sessions/ended"


@dataclass
class Grant:
    """What one session may do through the broker."""

    session: str
    tokens: dict[str, str] = field(default_factory=dict)  # repo (lower-case) -> its GitHub token
    write: str = ""  # the one repository it may push to, or none
    exp: int = 0

    def may_read(self, repo: str) -> bool:
        return repo.lower() in self.tokens

    def may_write(self, repo: str) -> bool:
        return bool(self.write) and repo.lower() == self.write

    def token(self, repo: str) -> str:
        return self.tokens.get(repo.lower(), "")


def url(env=None) -> str:
    """The broker as sessions reach it (the egress proxy), or '' when it's off."""
    e = env if env is not None else os.environ
    u = (e.get("VALXEL_GIT_BROKER_URL") or "").strip().rstrip("/")
    if u and not _URL.fullmatch(u):
        raise RuntimeError(f"VALXEL_GIT_BROKER_URL must be http(s)://host[:port], not {u!r}")
    return u


def key(env=None) -> bytes:
    """The 32-byte key passes are sealed with: the secret VALXEL_GIT_BROKER_KEY (64 hex characters)
    from the tool's secret store (valxel_sdlc.secret_ring), or the file VALXEL_GIT_BROKER_KEY_FILE
    names (the egress proxy's mount). b'' when unset."""
    e = env if env is not None else os.environ
    f = e.get("VALXEL_GIT_BROKER_KEY_FILE", "")
    if f:
        with open(f, encoding="utf-8") as fh:
            raw = fh.read().strip()
    else:
        from .secret_ring import current

        raw = (current("VALXEL_GIT_BROKER_KEY", e) or "").strip()
    if not raw:
        return b""
    try:
        k = bytes.fromhex(raw)
    except ValueError:
        k = b""
    if len(k) != 32:
        raise RuntimeError("VALXEL_GIT_BROKER_KEY must be 64 hex characters (openssl rand -hex 32)")
    return k


def enabled(env=None) -> bool:
    return bool(url(env) and key(env))


def _aead(k: bytes):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    return AESGCM(k)


def seal(grant: Grant, k: bytes) -> str:
    body = json.dumps({"s": grant.session, "t": grant.tokens, "w": grant.write, "e": grant.exp},
                      separators=(",", ":")).encode()
    nonce = secrets.token_bytes(12)
    ct = _aead(k).encrypt(nonce, body, PREFIX.encode())
    return PREFIX + base64.urlsafe_b64encode(nonce + ct).decode().rstrip("=")


def open_pass(token: str, k: bytes, now: float | None = None) -> Grant | None:
    """The grant a pass carries, or None: not a pass, sealed with another key, altered, or expired."""
    if not token.startswith(PREFIX) or not k:
        return None
    raw = token[len(PREFIX):]
    try:
        blob = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
        body = json.loads(_aead(k).decrypt(blob[:12], blob[12:], PREFIX.encode()))
    except Exception:  # noqa: BLE001 - any failure means no grant
        return None
    g = Grant(session=str(body.get("s", "")), tokens={str(a): str(b) for a, b in (body.get("t") or {}).items()},
              write=str(body.get("w", "")), exp=int(body.get("e", 0)))
    return g if g.exp > (time.time() if now is None else now) else None


def broker_spec(spec: dict, env=None, now: float | None = None) -> dict:
    """The session spec with its tokens swapped for one pass and its clones pointed at the broker.
    The spec unchanged when the broker is off or the session clones nothing."""
    u, k = url(env), key(env)
    co, reads = spec.get("checkout") or None, list(spec.get("read_checkouts") or [])
    if not (u and k) or not (co or reads):
        return spec
    tokens: dict[str, str] = {}
    for item in ([co] if co else []) + reads:
        repo = str(item.get("repo", ""))
        if not _REPO.fullmatch(repo):
            raise ValueError(f"not a repository name: {repo!r}")
        tokens[repo.lower()] = str(item.get("token", ""))
    exp = int((time.time() if now is None else now) + int(spec.get("timeout_s", 3600)) + MARGIN_S)
    p = seal(Grant(session=str(spec.get("id", "")), tokens=tokens,
                   write=str(co["repo"]).lower() if co else "", exp=exp), k)
    out = dict(spec)
    if co:
        out["checkout"] = {**co, "token": p, "via": u}
    if reads:
        out["read_checkouts"] = [{**rc, "token": p, "via": u} for rc in reads]
    return out


def ended_token(k: bytes) -> str:
    """The bearer the proxy sends for ENDED_PATH: derived from the broker key, which only the tool and
    the proxy hold, so no other secret is needed and nothing else can read the list."""
    import hashlib
    import hmac

    return hmac.new(k, b"valxel ended sessions v1", hashlib.sha256).hexdigest()


class EndedSessions:
    """Sessions that ended before their passes expired, in this process (one replica, tests). Each
    entry is kept until its pass would have expired anyway, so the list stays small."""

    def __init__(self) -> None:
        import threading

        self._lock = threading.Lock()
        self.rows: list[tuple[int, str, int]] = []  # (seq, session, until)

    def add(self, session: str, until: int) -> None:
        with self._lock:
            now = int(time.time())
            self.rows = [r for r in self.rows if r[2] > now]
            seq = (self.rows[-1][0] if self.rows else int(time.time() * 1000)) + 1
            self.rows.append((seq, session, int(until)))

    def since(self, cursor: int) -> tuple[list[dict], int]:
        with self._lock:
            rows = [r for r in self.rows if r[0] > cursor]
        return [{"session": s, "until": u} for _, s, u in rows], max([cursor, *(r[0] for r in rows)])


class PostgresEndedSessions:
    """Ended sessions for every tool replica (the proxy asks any of them). Platform-wide, like
    session revocations."""

    DDL = ("create table if not exists valxel_ended_sessions (seq bigserial primary key, session text not null,"
           " until bigint not null, at timestamptz not null default now())",)

    def __init__(self, pool) -> None:
        self.pool = pool
        with pool.connection() as conn:
            for statement in self.DDL:
                conn.execute(statement)

    def add(self, session: str, until: int) -> None:
        with self.pool.connection() as conn:
            conn.execute("insert into valxel_ended_sessions (session, until) values (%s, %s)", (session, int(until)))
            conn.execute("delete from valxel_ended_sessions where until < %s", (int(time.time()),))

    def since(self, cursor: int) -> tuple[list[dict], int]:
        with self.pool.connection() as conn:
            rows = conn.execute("select seq, session, until from valxel_ended_sessions where seq > %s"
                                " order by seq limit 5000", (int(cursor),)).fetchall()
        rows = [dict(r) if isinstance(r, dict) else {"seq": r[0], "session": r[1], "until": r[2]} for r in rows]
        return ([{"session": r["session"], "until": int(r["until"])} for r in rows],
                max([int(cursor), *(int(r["seq"]) for r in rows)]))


_ENDED: dict[str, EndedSessions | PostgresEndedSessions] = {"store": EndedSessions()}


def use_ended_store(store) -> None:
    """The tool's database store, once it has one (api/app.py prepare)."""
    _ENDED["store"] = store


def ended_store():
    return _ENDED["store"]


def revoke_github_token(token: str, *, opener=None) -> bool:
    """Revoke one installation token at GitHub (DELETE /installation/token, authenticated with the
    token itself). False when GitHub didn't confirm; the token still expires within the hour."""
    from urllib.request import Request, build_opener

    if not token or token.startswith(PREFIX):
        return False
    req = Request("https://api.github.com/installation/token", method="DELETE",
                  headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                           "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "valxel-sdlc"})
    try:
        with (opener or build_opener()).open(req, timeout=10) as resp:
            return resp.status == 204
    except Exception as exc:  # noqa: BLE001 - 401: already expired or revoked; either way it's dead
        return getattr(exc, "code", 0) == 401


def end_session(spec: dict, *, now: float | None = None, revoke=None) -> dict:
    """At a session's end, however it ended: its pass is refused from the next proxy poll, and the
    GitHub tokens in it are revoked. Returns {"ended": session, "revoked": n, "failed": n}."""
    sid = str(spec.get("id") or "")
    tokens = {str(item.get("token", "")) for item in [spec.get("checkout") or {}, *(spec.get("read_checkouts") or [])]}
    tokens.discard("")
    if sid:
        until = int((time.time() if now is None else now) + int(spec.get("timeout_s", 3600)) + MARGIN_S)
        ended_store().add(sid, until)
    revoke = revoke or revoke_github_token
    done = [revoke(t) for t in sorted(tokens)]
    return {"ended": sid, "revoked": sum(done), "failed": len(done) - sum(done)}


def remote_url(repo: str, via: str = "") -> str:
    """Where a session's clone of `repo` points: the broker when `via` names it, else GitHub."""
    if not via:
        return f"https://github.com/{repo}.git"
    if not _URL.fullmatch(via):
        raise ValueError(f"not a broker address: {via!r}")
    return f"{via}/git/{repo}.git"


def host(u: str) -> str:
    """The host part of a broker URL, for allowlists."""
    return u.split("://", 1)[-1].split(":", 1)[0].split("/", 1)[0]


# ------------------------------------------------------------------ the proxy's side

_GIT_PATH = re.compile(r"/git/([A-Za-z0-9-]{1,39}/[A-Za-z0-9_.-]{1,100}?)\.git/"
                       r"(info/refs|git-upload-pack|git-receive-pack)(\?.*)?")


def parse_target(target: str) -> tuple[str, str, str] | None:
    """(repo, operation, upstream path) for a broker request target, or None. operation is 'read'
    or 'write' (git-receive-pack, or the refs advertisement for one). Absolute-form targets
    (http://host:port/git/...), as a client sends to a proxy, count by their path."""
    if target.startswith(("http://", "https://")):
        rest = target.split("://", 1)[1]
        target = "/" + rest.split("/", 1)[1] if "/" in rest else "/"
    m = _GIT_PATH.fullmatch(target)
    if not m:
        return None
    repo, endpoint, query = m.group(1), m.group(2), (m.group(3) or "")
    if endpoint == "info/refs":
        service = dict(p.split("=", 1) for p in query[1:].split("&") if "=" in p).get("service", "")
        if service not in ("git-upload-pack", "git-receive-pack"):
            return None
        op = "write" if service == "git-receive-pack" else "read"
    else:
        op = "write" if endpoint == "git-receive-pack" else "read"
    return repo, op, f"/{repo}.git/{endpoint}{query}"
