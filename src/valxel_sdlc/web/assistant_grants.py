"""Assistants a person has connected, and revoking one at a time (fix 5, ADR 0008).

An assistant (an MCP or A2A client) acts for a person with an access token from the identity
provider. Signing the person out everywhere cut off every assistant at once; this cuts off one:

- the first call from a client for a person records a grant: login, client, scopes, first and last
  use (last use written at most every CACHE_S seconds per replica);
- a revoked grant refuses the client's tokens, unexpired ones and ones from a later refresh too,
  within CACHE_S seconds on every replica;
- allowing the client again is a deliberate step (allow()), never automatic on the next sign-in.

The grant is the person's, across workspaces: it's their assistant. The person revokes their own;
an admin of a workspace they belong to can revoke theirs (api/routers/workspaces.py). Both are
audited by the caller.
"""

from __future__ import annotations

import threading
import time
from typing import Any

CACHE_S = 30  # how long a replica trusts its answer: revocation takes effect within this


def _key(login: str, client: str) -> tuple[str, str]:
    return (login or "").strip().lower(), (client or "").strip()


class _Cached:
    """allowed() answers, kept CACHE_S seconds per (login, client)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seen: dict[tuple[str, str], tuple[float, bool]] = {}  # key -> (until, allowed)

    def _cached(self, key) -> bool | None:
        with self._lock:
            hit = self._seen.get(key)
        return hit[1] if hit and hit[0] > time.time() else None

    def _remember(self, key, allowed: bool) -> None:
        with self._lock:
            self._seen[key] = (time.time() + CACHE_S, allowed)

    def _forget(self, key) -> None:
        with self._lock:
            self._seen.pop(key, None)

    def _use(self, key, scopes: list[str], now: float) -> bool:
        raise NotImplementedError

    def use(self, login: str, client: str, scopes: list[str] | tuple = ()) -> bool:
        """Record a call by `client` for `login`; False when the person or an admin revoked it."""
        key = _key(login, client)
        if not all(key):
            return False
        hit = self._cached(key)
        if hit is not None:
            return hit
        allowed = self._use(key, sorted(set(scopes)), time.time())
        self._remember(key, allowed)
        return allowed


class MemoryGrants(_Cached):
    def __init__(self) -> None:
        super().__init__()
        self.rows: dict[tuple[str, str], dict] = {}

    def _use(self, key, scopes: list[str], now: float) -> bool:
        with self._lock:
            row = self.rows.setdefault(key, {"login": key[0], "client": key[1], "scopes": scopes, "first_used": now,
                                             "last_used": now, "revoked_at": None, "revoked_by": "", "reason": ""})
            if row["revoked_at"] is None:
                row["last_used"], row["scopes"] = now, sorted(set(row["scopes"]) | set(scopes))
            return row["revoked_at"] is None

    def list(self, login: str) -> list[dict]:
        with self._lock:
            return sorted((dict(r) for (who, _), r in self.rows.items() if who == _key(login, "")[0]),
                          key=lambda r: -r["last_used"])

    def revoke(self, login: str, client: str, by: str, reason: str = "") -> bool:
        key = _key(login, client)
        with self._lock:
            row = self.rows.get(key)
            if row is None:
                return False
            row.update(revoked_at=time.time(), revoked_by=by, reason=reason[:300])
        self._forget(key)
        return True

    def allow(self, login: str, client: str, by: str) -> bool:
        key = _key(login, client)
        with self._lock:
            row = self.rows.get(key)
            if row is None or row["revoked_at"] is None:
                return False
            row.update(revoked_at=None, revoked_by="", reason=f"allowed again by {by}")
        self._forget(key)
        return True


class PostgresGrants(_Cached):
    """Grants for every replica. Platform-wide, like session revocations: keyed by the person."""

    DDL = ("create table if not exists valxel_assistant_grants (login text not null, client text not null,"
           " scopes text[] not null default '{}', first_used timestamptz not null default now(),"
           " last_used timestamptz not null default now(), revoked_at timestamptz, revoked_by text not null default '',"
           " reason text not null default '', primary key (login, client))",)

    def __init__(self, pool: Any) -> None:
        super().__init__()
        self.pool = pool
        with pool.connection() as conn:
            for statement in self.DDL:
                conn.execute(statement)

    def _use(self, key, scopes: list[str], now: float) -> bool:
        with self.pool.connection() as conn:
            row = conn.execute(
                "insert into valxel_assistant_grants (login, client, scopes) values (%s, %s, %s)"
                " on conflict (login, client) do update set"
                "  last_used = case when valxel_assistant_grants.revoked_at is null then now()"
                "               else valxel_assistant_grants.last_used end,"
                "  scopes = case when valxel_assistant_grants.revoked_at is null then"
                "            array(select distinct unnest(valxel_assistant_grants.scopes || excluded.scopes) order by 1)"
                "           else valxel_assistant_grants.scopes end"
                " returning revoked_at", (key[0], key[1], scopes)).fetchone()
        revoked = row["revoked_at"] if isinstance(row, dict) else row[0]
        return revoked is None

    def list(self, login: str) -> list[dict]:
        with self.pool.connection() as conn:
            rows = conn.execute(
                "select login, client, scopes, extract(epoch from first_used) as first_used,"
                " extract(epoch from last_used) as last_used, extract(epoch from revoked_at) as revoked_at,"
                " revoked_by, reason from valxel_assistant_grants where login = %s order by last_used desc",
                (_key(login, "")[0],)).fetchall()
        return [dict(r) for r in rows]

    def revoke(self, login: str, client: str, by: str, reason: str = "") -> bool:
        key = _key(login, client)
        with self.pool.connection() as conn:
            n = conn.execute("update valxel_assistant_grants set revoked_at = now(), revoked_by = %s, reason = %s"
                             " where login = %s and client = %s", (by, reason[:300], *key)).rowcount
        self._forget(key)
        return bool(n)

    def allow(self, login: str, client: str, by: str) -> bool:
        key = _key(login, client)
        with self.pool.connection() as conn:
            n = conn.execute("update valxel_assistant_grants set revoked_at = null, revoked_by = '', reason = %s"
                             " where login = %s and client = %s and revoked_at is not null",
                             (f"allowed again by {by}", *key)).rowcount
        self._forget(key)
        return bool(n)
