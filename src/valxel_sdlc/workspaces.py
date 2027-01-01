"""Workspaces, members, roles and approver groups (the sign-in design, part A1).

A workspace is one customer: its products (the registry's `workspace` field, which also names its
model-provider workspace), its members and its approver groups. Members are profiles an admin
creates and invites; a person matches one by their GitHub login or verified email when they sign in.

    roles      owner > admin > approver > member > viewer
    groups     named sets of members (Product, Design, Security, Release, On-call, ...)
    gates      per product, which groups approve each gate: approvers "group:<workspace>/<group>"
               added to the product's own (product.yaml), versioned, and pinned by each feature
               when it starts (pins["groups"]), as governance is pinned by commit
    support    per product, which groups may open its agent traces in MLflow (valxel_sdlc.support):
               none until an admin grants it, versioned
    audit      every change: who, when, what

Membership is read on every request, so a member removed from a group can't approve on their next
click. Self-hosted installs need none of this: product.yaml's GitHub teams work as before.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
import time
import uuid
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Protocol

from . import append_only

ROLES = ("viewer", "member", "approver", "admin", "owner")
GATES = ("g0", "g1", "g2", "g3", "g4", "g5", "g6", "security", "oncall")
DEFAULT_GROUPS = ("Product", "Design", "Architecture", "Security", "Release", "On-call", "Support")
STATUSES = ("invited", "active", "suspended")
PAUSE_CACHE_S = 10  # how long a process trusts its answer to "is this workspace paused?"
_paused_cache: dict[str, tuple[float, dict | None]] = {}


class IdentityRefused(PermissionError):
    """Someone signed in with a member's address or login, from an account that isn't known to be
    theirs: another one is, or nobody has confirmed which one is (Workspaces.confirm)."""


class WorkspaceError(ValueError):
    pass


GITHUB = "https://github.com"


def now() -> str:
    return datetime.now(UTC).isoformat()


# --- the audit log's hash chain: one per workspace, each entry carrying the hash of the one before ---

GENESIS = "0" * 64
_CHAINED = ("workspace", "at", "actor", "action", "detail")


def stamp(at) -> str:
    return at.astimezone(UTC).isoformat() if hasattr(at, "astimezone") else str(at)


def digest(prev: str, entry: dict) -> str:
    body = json.dumps({k: entry.get(k) for k in _CHAINED}, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256((prev + body).encode()).hexdigest()


def chained(prev: str, entry: dict) -> dict:
    return {**entry, "prev_hash": prev, "hash": digest(prev, entry)}


def verify_chain(entries: list[dict]) -> dict:
    """Oldest first. {"ok", "entries", "unchained" (written before the chain), "broken_at" (index)}.
    Unchained entries may only come before the first chained one."""
    prev, unchained = GENESIS, 0
    for i, e in enumerate(entries):
        if e.get("hash") is None:
            if prev != GENESIS:
                return {"ok": False, "entries": len(entries), "unchained": unchained, "broken_at": i}
            unchained += 1
            continue
        if e.get("prev_hash") != prev or e["hash"] != digest(prev, e):
            return {"ok": False, "entries": len(entries), "unchained": unchained, "broken_at": i}
        prev = e["hash"]
    return {"ok": True, "entries": len(entries), "unchained": unchained, "broken_at": None}


def slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    if not s:
        raise WorkspaceError("A name needs letters or digits")
    return s[:40]


def rank(role: str) -> int:
    return ROLES.index(role) if role in ROLES else -1


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class WorkspaceStore(Protocol):
    def get(self, kind: str, workspace: str, key: str) -> dict | None: ...
    def put(self, kind: str, workspace: str, key: str, data: dict) -> None: ...
    def delete(self, kind: str, workspace: str, key: str) -> None: ...
    # [(kind, workspace, key, the row as it was read, the new row)]: all of them, or none and False
    # when any was changed or deleted since.
    def swap(self, changes: list[tuple[str, str, str, dict, dict]]) -> bool: ...
    def list(self, kind: str, workspace: str | None = None) -> list[dict]: ...
    def audit(self, workspace: str, actor: str, action: str, detail: dict) -> None: ...
    def audit_log(self, workspace: str, limit: int = 200) -> list[dict]: ...  # newest first
    def audit_chain(self, workspace: str) -> list[dict]: ...  # oldest first, for verify_chain


class InMemoryWorkspaceStore:
    def __init__(self) -> None:
        self._rows: dict[tuple[str, str, str], dict] = {}
        self._audit: list[dict] = []
        self._lock = threading.Lock()

    def get(self, kind, workspace, key):
        with self._lock:
            r = self._rows.get((kind, workspace, key))
            return json.loads(json.dumps(r)) if r else None

    def put(self, kind, workspace, key, data):
        with self._lock:
            self._rows[(kind, workspace, key)] = json.loads(json.dumps(data))

    def swap(self, changes):
        with self._lock:
            if any(self._rows.get((k, w, key)) != was for k, w, key, was, _ in changes):
                return False
            self._rows.update({(k, w, key): json.loads(json.dumps(new)) for k, w, key, _, new in changes})
            return True

    def delete(self, kind, workspace, key):
        with self._lock:
            self._rows.pop((kind, workspace, key), None)

    def list(self, kind, workspace=None):
        with self._lock:
            return [json.loads(json.dumps(v)) for (k, w, _), v in sorted(self._rows.items())
                    if k == kind and (workspace is None or w == workspace)]

    def audit(self, workspace, actor, action, detail):
        with self._lock:
            mine = [a for a in self._audit if a["workspace"] == workspace]
            self._audit.append(chained(mine[-1]["hash"] if mine else GENESIS, {
                "workspace": workspace, "at": now(), "actor": actor, "action": action,
                "detail": json.loads(json.dumps(detail))}))
        if getattr(self, "on_audit", None):  # mirrored to the audit sink (valxel_sdlc.audit_events)
            self.on_audit(workspace, actor, action, detail)

    def audit_log(self, workspace, limit=200):
        with self._lock:
            return [dict(a) for a in reversed(self._audit) if a["workspace"] == workspace][:limit]

    def audit_chain(self, workspace):
        with self._lock:
            return [dict(a) for a in self._audit if a["workspace"] == workspace]


class PostgresWorkspaceStore:
    DDL = (
        """CREATE TABLE IF NOT EXISTS valxel_workspace_rows (
             kind TEXT NOT NULL, workspace TEXT NOT NULL, key TEXT NOT NULL, data JSONB NOT NULL,
             updated TIMESTAMPTZ NOT NULL DEFAULT now(), PRIMARY KEY (kind, workspace, key))""",
        """CREATE TABLE IF NOT EXISTS valxel_workspace_audit (
             id BIGSERIAL PRIMARY KEY, workspace TEXT NOT NULL, at TIMESTAMPTZ NOT NULL DEFAULT now(),
             actor TEXT NOT NULL, action TEXT NOT NULL, detail JSONB NOT NULL)""",
        "CREATE INDEX IF NOT EXISTS valxel_workspace_audit_ws ON valxel_workspace_audit (workspace, id)",
        # Rows written before the chain (T-114) have none; verify reports them as unchained.
        "ALTER TABLE valxel_workspace_audit ADD COLUMN IF NOT EXISTS prev_hash TEXT",
        "ALTER TABLE valxel_workspace_audit ADD COLUMN IF NOT EXISTS hash TEXT",
        *append_only.statements("valxel_workspace_audit"),
    )

    def __init__(self, pool) -> None:
        self.pool = pool
        with pool.connection() as conn:
            for stmt in self.DDL:
                conn.execute(stmt)

    def get(self, kind, workspace, key):
        with self.pool.connection() as conn:
            row = conn.execute("SELECT data FROM valxel_workspace_rows WHERE kind = %s AND workspace = %s AND key = %s",
                               (kind, workspace, key)).fetchone()
        return row["data"] if row else None

    def put(self, kind, workspace, key, data):
        with self.pool.connection() as conn:
            conn.execute("INSERT INTO valxel_workspace_rows (kind, workspace, key, data) VALUES (%s, %s, %s, %s::jsonb) "
                         "ON CONFLICT (kind, workspace, key) DO UPDATE SET data = EXCLUDED.data, updated = now()",
                         (kind, workspace, key, json.dumps(data)))

    def swap(self, changes):
        from psycopg import Rollback

        done = False
        with self.pool.connection() as conn, conn.transaction() as tx:
            for kind, workspace, key, was, new in changes:
                # Waits for a concurrent change to the row, then compares with what that left.
                got = conn.execute("UPDATE valxel_workspace_rows SET data = %s::jsonb, updated = now() WHERE kind = %s "
                                   "AND workspace = %s AND key = %s AND data = %s::jsonb",
                                   (json.dumps(new), kind, workspace, key, json.dumps(was)))
                if got.rowcount != 1:
                    raise Rollback(tx)
            done = True
        return done

    def delete(self, kind, workspace, key):
        with self.pool.connection() as conn:
            conn.execute("DELETE FROM valxel_workspace_rows WHERE kind = %s AND workspace = %s AND key = %s",
                         (kind, workspace, key))

    def list(self, kind, workspace=None):
        with self.pool.connection() as conn:
            return [r["data"] for r in conn.execute(
                "SELECT data FROM valxel_workspace_rows WHERE kind = %(kind)s"
                " AND (%(ws)s::text IS NULL OR workspace = %(ws)s) ORDER BY workspace, key",
                {"kind": kind, "ws": workspace}).fetchall()]

    def audit(self, workspace, actor, action, detail):
        with self.pool.connection() as conn, conn.transaction():
            # One writer per workspace at a time keeps its chain linear across replicas.
            conn.execute("SELECT pg_advisory_xact_lock(hashtext('valxel_workspace_audit:' || %s))", (workspace,))
            last = conn.execute("SELECT hash FROM valxel_workspace_audit WHERE workspace = %s AND hash IS NOT NULL "
                                "ORDER BY id DESC LIMIT 1", (workspace,)).fetchone()
            row = chained(last["hash"] if last else GENESIS, {
                "workspace": workspace, "at": now(), "actor": actor, "action": action,
                "detail": json.loads(json.dumps(detail))})
            conn.execute("INSERT INTO valxel_workspace_audit (workspace, at, actor, action, detail, prev_hash, hash) "
                         "VALUES (%s, %s, %s, %s, %s::jsonb, %s, %s)",
                         (workspace, row["at"], actor, action, json.dumps(row["detail"]), row["prev_hash"], row["hash"]))
        if getattr(self, "on_audit", None):  # mirrored to the audit sink (valxel_sdlc.audit_events)
            self.on_audit(workspace, actor, action, detail)

    _NEWEST = ("SELECT at, actor, action, detail, prev_hash, hash FROM valxel_workspace_audit WHERE workspace = %s "
               "ORDER BY id DESC LIMIT %s")
    _OLDEST = ("SELECT at, actor, action, detail, prev_hash, hash FROM valxel_workspace_audit WHERE workspace = %s "
               "ORDER BY id ASC LIMIT %s")

    def _rows(self, workspace, newest_first, limit=None):
        with self.pool.connection() as conn:
            rows = conn.execute(self._NEWEST if newest_first else self._OLDEST,
                                (workspace, limit or 10_000_000)).fetchall()
        return [{"workspace": workspace, "at": stamp(r["at"]), "actor": r["actor"], "action": r["action"],
                 "detail": r["detail"], "prev_hash": r["prev_hash"], "hash": r["hash"]} for r in rows]

    def audit_log(self, workspace, limit=200):
        return self._rows(workspace, True, limit)

    def audit_chain(self, workspace):
        return self._rows(workspace, False)


class Workspaces:
    """Workspaces, members, groups and gate mappings over a store, with every change audited."""

    def __init__(self, store: WorkspaceStore, registry: dict) -> None:
        self.store = store
        self.registry = registry  # product id -> RegistryEntry (its .workspace)
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ workspaces

    def workspace_of(self, product_id: str) -> str:
        e = self.registry.get(product_id)
        return e.workspace if e else ""

    def products(self, workspace: str) -> list[str]:
        return sorted(pid for pid, e in self.registry.items() if e.workspace == workspace)

    def get(self, workspace: str) -> dict | None:
        return self.store.get("workspace", workspace, "")

    def create(self, workspace: str, *, name: str, actor: str, owner: dict | None = None, plan: str = "lite",
               self_serve: bool = False) -> dict:
        """A workspace with the default approver groups; `owner` ({name, email, github_login}) becomes
        its owner and joins every group, so a solo founder approves every gate."""
        if self.get(workspace):
            raise WorkspaceError(f"Workspace {workspace} already exists")
        # self_serve: made by sign-up, so its tools connect from its connections page and a feature waits
        # for them (valxel_sdlc.connections); a deployment's own workspaces were connected by hand.
        ws = {"id": workspace, "name": name.strip() or workspace, "plan": plan, "created": now(), "created_by": actor,
              **({"self_serve": True} if self_serve else {})}
        self.store.put("workspace", workspace, "", ws)
        for g in DEFAULT_GROUPS:
            self.store.put("group", workspace, slug(g), {"workspace": workspace, "slug": slug(g), "name": g, "members": []})
        self.store.audit(workspace, actor, "workspace.create", {"name": ws["name"], "plan": plan})
        if owner:
            m = self._new_member(workspace, owner, role="owner", actor=actor, status="active")
            for g in DEFAULT_GROUPS:
                self.set_group(workspace, slug(g), members=[*self.group(workspace, slug(g))["members"], m["id"]],
                               actor=actor)
        return ws

    # ------------------------------------------------------------- the kill switch (fix 8)
    def pause(self, workspace: str, *, actor: str, reason: str) -> dict:
        """Stop the tool's agents in this workspace and keep them stopped (ADR 0008, fix 8): no new
        agent session starts, running ones are ended at their next step or keep-alive, and gate
        decisions are held. People keep reading. Resumed only by resume()."""
        ws = self.get(workspace)
        if not ws:
            raise WorkspaceError(f"No workspace {workspace}")
        if not reason.strip():
            raise WorkspaceError("Say why the workspace is paused: the people in it see the reason")
        if not ws.get("paused"):
            ws = {**ws, "paused": {"at": now(), "by": actor, "reason": reason.strip()[:300]}}
            self.store.put("workspace", workspace, "", ws)
            self.store.audit(workspace, actor, "workspace.pause", {"reason": reason.strip()[:300]})
        _paused_cache.pop(workspace, None)
        return ws

    def resume(self, workspace: str, *, actor: str, reason: str) -> dict:
        ws = self.get(workspace)
        if not ws:
            raise WorkspaceError(f"No workspace {workspace}")
        if not reason.strip():
            raise WorkspaceError("Say why the workspace is resumed")
        if ws.get("paused"):
            ws = {k: v for k, v in ws.items() if k != "paused"}
            self.store.put("workspace", workspace, "", ws)
            self.store.audit(workspace, actor, "workspace.resume", {"reason": reason.strip()[:300]})
        _paused_cache.pop(workspace, None)
        return ws

    def paused(self, workspace: str) -> dict | None:
        """{at, by, reason} while the workspace is paused, else None. Read at most every PAUSE_CACHE_S
        seconds per process: checked on every session step."""
        if not workspace:
            return None
        hit = _paused_cache.get(workspace)
        if hit and hit[0] > time.monotonic():
            return hit[1]
        got = (self.get(workspace) or {}).get("paused") or None
        _paused_cache[workspace] = (time.monotonic() + PAUSE_CACHE_S, got)
        return got

    def set_plan(self, workspace: str, plan: str, *, actor: str) -> dict:
        """A hosted workspace moves between Lite and Full (valxel_sdlc.billing). Self-hosted isn't a
        hosted workspace's plan: that's installing Valxel yourself."""
        ws = self.get(workspace)
        if not ws:
            raise WorkspaceError(f"No workspace {workspace}")
        if plan not in ("lite", "full"):
            raise WorkspaceError("A hosted workspace's plan is lite or full")
        if ws.get("plan") == "self-hosted":
            raise WorkspaceError("This workspace runs on your own install; its plan doesn't change here")
        if ws.get("plan") != plan:
            ws = {**ws, "plan": plan}
            self.store.put("workspace", workspace, "", ws)
            self.store.audit(workspace, actor, "workspace.plan", {"plan": plan})
        return ws

    def set_cloud_accounts(self, workspace: str, value: str, *, cloud: str, actor: str) -> dict:
        """The workspace's two shared accounts (cloud/onboarding.py), where every product that shares
        runs: 'non-production: <id>, production: <id>, region: <region>', or '' to clear them."""
        from .cloud import onboarding

        ws = self.get(workspace)
        if not ws:
            raise WorkspaceError(f"No workspace {workspace}")
        if not value.strip():
            ws = {k: v for k, v in ws.items() if k != "cloud_accounts"}
        else:
            got, why = onboarding.parse(cloud, value)
            if not got:
                raise WorkspaceError(why)
            ws = {**ws, "cloud_accounts": {**got["accounts"], "region": got["region"]}}
        self.store.put("workspace", workspace, "", ws)
        self.store.audit(workspace, actor, "workspace.cloud_accounts", {"cloud_accounts": ws.get("cloud_accounts")})
        return ws

    def ensure(self, workspace: str, actor: str = "valxel") -> dict:
        """The workspace, created (no owner) the first time a product names it: existing deployments
        become workspaces with nothing else changed."""
        ws = self.get(workspace)
        if ws is None:
            return self.create(workspace, name=workspace, actor=actor, plan="self-hosted")
        for g in DEFAULT_GROUPS:  # a default group added since the workspace was made (Support)
            if self.group(workspace, slug(g)) is None:
                self.store.put("group", workspace, slug(g), {"workspace": workspace, "slug": slug(g), "name": g,
                                                             "members": []})
                self.store.audit(workspace, actor, "group.create", {"group": slug(g), "default": True})
        return ws

    def bootstrap_owner(self, workspace: str, who: dict, *, actor: str = "valxel-cli") -> dict:
        """An owner for a workspace that has none (an existing deployment's): created if missing, in
        every approver group. Run from the command line by whoever runs the tool."""
        self.ensure(workspace, actor)
        if self._owners(workspace):
            raise WorkspaceError(f"{workspace} already has an owner: they add people from its settings page")
        m = self._new_member(workspace, who, role="owner", actor=actor, status="active")
        for g in self.groups(workspace):
            self.set_group(workspace, g["slug"], members=[*g["members"], m["id"]], actor=actor)
        return m

    # ------------------------------------------------------------------ members

    def members(self, workspace: str) -> list[dict]:
        return [self._public(m) for m in self.store.list("member", workspace)]

    def member(self, workspace: str, member_id: str) -> dict | None:
        m = self.store.get("member", workspace, member_id)
        return self._public(m) if m else None

    @staticmethod
    def _public(m: dict) -> dict:
        return {k: v for k, v in m.items() if k != "invite_hash"}

    def _new_member(self, workspace: str, who: dict, *, role: str, actor: str, status: str,
                    products: list[str] | None = None) -> dict:
        if role not in ROLES:
            raise WorkspaceError(f"role must be one of {list(ROLES)}")
        email = str(who.get("email") or "").strip().lower()
        login = str(who.get("github_login") or "").strip().lstrip("@")
        if not (email or login):
            raise WorkspaceError("A profile needs an email or a GitHub login")
        if email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            raise WorkspaceError(f"{email} isn't an email address")
        for m in self.store.list("member", workspace):
            if (email and m.get("email") == email) or (login and m.get("github_login", "").lower() == login.lower()):
                raise WorkspaceError(f"{email or login} is already a member")
        bad = [p for p in products or [] if self.workspace_of(p) != workspace]
        if bad:
            raise WorkspaceError(f"{', '.join(bad)} isn't in this workspace")
        m = {"id": uuid.uuid4().hex[:12], "workspace": workspace, "name": str(who.get("name") or email or login).strip(),
             "email": email, "github_login": login, "role": role, "products": sorted(products or []),
             "status": status, "invited_by": actor, "created": now(), "updated": now(),
             **({"identities": [{"issuer": who["issuer"], "subject": who["subject"]}]} if who.get("issuer") else {})}
        self.store.put("member", workspace, m["id"], m)
        self.store.audit(workspace, actor, "member.add", {"member": m["id"], "name": m["name"], "role": role,
                                                          "status": status})
        return m

    def invite(self, workspace: str, who: dict, *, role: str, actor: str, products: list[str] | None = None) -> tuple[dict, str]:
        """A profile in the invited state and its one-time invitation token (sent by email; only
        its hash is kept). Only an owner makes another owner."""
        if role == "owner":
            raise WorkspaceError("Make someone owner by transferring ownership, not by invitation")
        m = self._new_member(workspace, who, role=role, actor=actor, status="invited", products=products)
        token = secrets.token_urlsafe(24)
        self._swap([(m, {**m, "invite_hash": _hash(token)})])
        return m, token

    def resend(self, workspace: str, member_id: str, *, actor: str) -> str:
        m = self._require(workspace, member_id)
        if m["status"] != "invited":
            raise WorkspaceError(f"{m['name']} has already accepted")
        token = secrets.token_urlsafe(24)
        self._swap([(m, {**m, "invite_hash": _hash(token), "updated": now()})])
        self.store.audit(workspace, actor, "member.reinvite", {"member": member_id})
        return token

    def accept(self, workspace: str, token: str, *, login: str, email: str = "", issuer: str = "",
               subject: str = "") -> dict:
        """The signed-in person accepts: the invitation must be theirs (its GitHub login or email)."""
        for m in self.store.list("member", workspace):
            if m.get("status") == "invited" and m.get("invite_hash") and secrets.compare_digest(m["invite_hash"], _hash(token)):
                mine = (m.get("github_login") and m["github_login"].lower() == login.lower()) or (
                    email and m.get("email") == email.lower())
                if not mine:
                    raise PermissionError("This invitation is for someone else: sign in as them")
                if not self._vouches(issuer, workspace):
                    raise PermissionError("This workspace doesn't accept that sign-in: use another one")
                was = m
                m = {**{k: v for k, v in m.items() if k != "invite_hash"}, "status": "active", "updated": now(),
                     "github_login": m.get("github_login") or login,
                     **({"identities": [{"issuer": issuer, "subject": subject}]} if issuer else {})}
                self._swap([(was, m)])
                self.store.audit(workspace, login, "member.accept", {"member": m["id"]})
                return m
        raise WorkspaceError("This invitation isn't valid any more: ask an admin to resend it")

    def _require(self, workspace: str, member_id: str) -> dict:
        m = self.store.get("member", workspace, member_id)
        if not m:
            raise WorkspaceError(f"No member {member_id}")
        return m

    def update_member(self, workspace: str, member_id: str, *, actor: str, actor_role: str, role: str | None = None,
                      products: list[str] | None = None, status: str | None = None) -> dict:
        was = self._require(workspace, member_id)
        m = dict(was)
        if m["role"] == "owner" and actor_role != "owner":
            raise PermissionError("Only an owner can change an owner")
        if role is not None:
            if role not in ROLES:
                raise WorkspaceError(f"role must be one of {list(ROLES)}")
            if role == "owner" and actor_role != "owner":
                raise PermissionError("Only an owner can make another owner")
            if m["role"] == "owner" and role != "owner" and self._owners(workspace) <= 1:
                raise WorkspaceError("A workspace keeps at least one owner")
            m["role"] = role
        if products is not None:
            bad = [p for p in products if self.workspace_of(p) != workspace]
            if bad:
                raise WorkspaceError(f"{', '.join(bad)} isn't in this workspace")
            m["products"] = sorted(products)
        if status is not None:
            if status not in ("active", "suspended") or m["status"] == "invited":
                raise WorkspaceError("Suspend or reactivate an accepted member")
            if m["role"] == "owner" and status == "suspended" and self._owners(workspace) <= 1:
                raise WorkspaceError("A workspace keeps at least one owner")
            m["status"] = status
        m["updated"] = now()
        self._swap([(was, m)])
        self.store.audit(workspace, actor, "member.update", {"member": member_id, "role": role, "products": products,
                                                              "status": status})
        return self._public(m)

    def remove_member(self, workspace: str, member_id: str, *, actor: str, actor_role: str) -> None:
        m = self._require(workspace, member_id)
        if m["role"] == "owner" and (actor_role != "owner" or self._owners(workspace) <= 1):
            raise WorkspaceError("A workspace keeps at least one owner; only an owner removes another")
        self.store.delete("member", workspace, member_id)
        for g in self.groups(workspace):
            if member_id in g["members"]:
                self.set_group(workspace, g["slug"], members=[x for x in g["members"] if x != member_id], actor=actor)
        self.store.audit(workspace, actor, "member.remove", {"member": member_id, "name": m["name"]})

    def _owners(self, workspace: str) -> int:
        return sum(1 for m in self.store.list("member", workspace) if m["role"] == "owner" and m["status"] == "active")

    def _swap(self, changes: list[tuple[dict, dict]]) -> None:
        """Write members as changed from what was read, all or none: a suspension or removal that came
        in between stands."""
        if not self.store.swap([("member", was["workspace"], was["id"], was, new) for was, new in changes]):
            raise WorkspaceError("This member was changed at the same time: try again")

    # ------------------------------------------------------------------ who someone is

    def link_github(self, *, login: str, email: str, github_login: str, github_id: int, issuer: str = "",
                    subject: str = "") -> list[dict]:
        """The signed-in person's own GitHub account, as GitHub confirmed it (never typed in), on each
        of their memberships: what lets their approvals in GitHub count (valxel_sdlc.cloud_access).
        Refused when that GitHub account is already another member's in a workspace."""
        if not github_login or not github_id:
            raise WorkspaceError("GitHub didn't say which account this is; link it again")
        mine = self.memberships(login, email, issuer, subject)
        if not mine:
            raise WorkspaceError("You aren't a member of a workspace yet")
        for m in mine:
            for other in self.store.list("member", m["workspace"]):
                if other["id"] != m["id"] and (other.get("github_login", "").lower() == github_login.lower()
                                               or other.get("github_id") == int(github_id)):
                    raise WorkspaceError(f"{github_login} is already another member's GitHub account in "
                                         f"{m['workspace']}; ask an admin")
        out = []
        for m in mine:
            cur = self.store.get("member", m["workspace"], m["id"]) or m
            linked = {**cur, "github_login": github_login, "github_id": int(github_id), "updated": now()}
            if cur.get("identities"):  # that GitHub account signs them in too, and no other does
                linked["identities"] = [i for i in cur["identities"] if i["issuer"] != GITHUB] + [
                    {"issuer": GITHUB, "subject": str(github_id)}]
            self._swap([(cur, linked)])
            self.store.audit(m["workspace"], login, "member.link_github",
                             {"member": m["id"], "github_login": github_login, "was": cur.get("github_login", "")})
            out.append(self._public(linked))
        return out

    # {issuer: the only workspaces it vouches for} (web/auth.py AuthConfig.confined), set by the API.
    confined: Mapping[str, frozenset[str]] = MappingProxyType({})

    def _vouches(self, issuer: str, workspace: str) -> bool:
        return issuer not in self.confined or workspace in self.confined[issuer]

    def _whose(self, m: dict, login: str, email: str, issuer: str, subject: str) -> str:
        """Whether this membership is the signed-in account's: "theirs", "unbound" (their address, and
        no account confirmed yet), "another" (their address, someone else's account) or "" (not theirs)."""
        if issuer and any(i["issuer"] == issuer and i["subject"] == subject for i in m.get("identities") or []):
            return "theirs" if self._vouches(issuer, m["workspace"]) else "another"
        if issuer == GITHUB and m.get("github_id") and str(m["github_id"]) == subject:
            return "theirs"  # linked before memberships were bound
        if not ((login and m.get("github_login", "").lower() == login) or (email and m.get("email") == email)):
            return ""
        if issuer == GITHUB and m.get("github_id"):
            return "another"
        if m.get("identities"):
            # A provider confined to its own workspaces can't take an address from anyone elsewhere.
            return "another" if any(i["issuer"] == issuer or i["issuer"] not in self.confined
                                    for i in m["identities"]) else ""
        return "unbound" if self._vouches(issuer, m["workspace"]) else "another"

    def memberships(self, login: str, email: str = "", issuer: str = "", subject: str = "") -> list[dict]:
        """The person's active memberships, in every workspace: those of the account they signed in with
        (issuer and subject). An address or a login proves nothing by itself, since a mailbox or a
        username can be given to someone else, so any other account that has a member's is refused
        everywhere (IdentityRefused): approver lists name people by address too. Only development
        sign-in, which has no accounts, is matched by address."""
        login, email = login.lower(), email.lower()
        mine = []
        for m in self.store.list("member"):
            if m.get("status") not in ("active", "suspended"):
                continue
            whose = self._whose(m, login, email, issuer, subject)
            if whose == "another":
                raise IdentityRefused("This address belongs to another account here. Sign in the way you did before; "
                                      "from the workspace page you can then add this way too. If that account is "
                                      "gone, ask an admin to remove you and invite you again")
            if whose == "unbound" and issuer:
                raise IdentityRefused("This account hasn't been confirmed as yours yet. Send whoever runs Valxel here "
                                      f"your account, so they can: issuer {issuer} subject {subject}")
            if whose and m["status"] == "active":
                mine.append(m)
        return [self._public(m) for m in mine]

    def confirm(self, workspace: str, address: str, issuer: str, subject: str, *, actor: str) -> dict:
        """An operator, having checked with the person, says which account is a member's: one who joined
        before accounts were kept, or whose account is gone. It replaces any account they had."""
        address, issuer = address.strip().lower().lstrip("@"), issuer.strip().rstrip("/")
        members = self.store.list("member", workspace)
        m = next((m for m in members
                  if address and address in (m.get("email"), m.get("github_login", "").lower())), None)
        if m is None:
            raise WorkspaceError(f"No member {address} in {workspace}")
        if m["status"] == "invited":
            raise WorkspaceError(f"{m['name']} hasn't accepted yet: accepting confirms their account")
        if not issuer or not subject:
            raise WorkspaceError("Name the account: its issuer and subject, as their sign-in showed them")
        account = {"issuer": issuer, "subject": subject}

        def accounts(o: dict) -> list[dict]:  # a GitHub link from before accounts were kept is one too
            linked = {"issuer": GITHUB, "subject": str(o.get("github_id"))}
            return [*(o.get("identities") or []), *([linked] if o.get("github_id") else [])]

        if any(account in accounts(o) for o in members if o["id"] != m["id"]):
            raise WorkspaceError("That account is already another member's")
        was = [a for i, a in enumerate(accounts(m)) if a not in accounts(m)[:i]]
        # Every way in they had ends here: another is added only by asking for it (link_sign_in).
        kept = {k: v for k, v in m.items() if k != "github_id" or account == {"issuer": GITHUB, "subject": str(v)}}
        self._swap([(m, {**kept, "identities": [account], "updated": now()})])
        self.store.audit(workspace, actor, "member.identity_confirmed",
                         {"member": m["id"], **account, "was": was})
        return self._public({**kept, "identities": [account]})

    def unconfirmed(self, workspace: str) -> list[dict]:
        """Members who can't sign in until someone says which account is theirs. One who linked their
        GitHub account can, with GitHub."""
        return [m for m in self.members(workspace)
                if m["status"] != "invited" and not m.get("identities") and not m.get("github_id")]

    def link_sign_in(self, old: dict, new: dict) -> None:
        """Someone signed in as `old` asked to add another way to sign in, and signed in as `new` ({login,
        email, issuer, subject}): on every membership with that address, or on none."""
        was = ("", "", old["issuer"], old["subject"])
        to = (new["login"].lower(), new["email"].lower(), new["issuer"], new["subject"])
        account, changes = {"issuer": new["issuer"], "subject": new["subject"]}, []
        for m in self.store.list("member"):
            if m.get("status") not in ("active", "suspended") or self._whose(m, *to) in ("", "theirs"):
                continue
            other_github = new["issuer"] == GITHUB and m.get("github_id")  # linked by them: that one stands
            if (m["status"] != "active" or other_github or not self._vouches(new["issuer"], m["workspace"])
                    or self._whose(m, *was) != "theirs"):
                raise IdentityRefused("That sign-in can't be added: its address is also a member's this account "
                                      "isn't. Nothing was changed")
            changes.append((m, {**m, "identities": [*(m.get("identities") or []), account], "updated": now()}))
        if not changes:
            raise IdentityRefused("That sign-in can't be added: it is already yours, or has another address")
        self._swap(changes)
        for m, _ in changes:
            self.store.audit(m["workspace"], old["login"], "member.identity_linked", {"member": m["id"], **account})

    def groups_of(self, member_ids: set[str], workspaces: set[str]) -> list[str]:
        """"<workspace>/<group>" for each group the members are in."""
        return sorted(f"{g['workspace']}/{g['slug']}" for ws in workspaces for g in self.groups(ws)
                      if member_ids & set(g["members"]))

    # ------------------------------------------------------------------ groups

    def groups(self, workspace: str) -> list[dict]:
        return self.store.list("group", workspace)

    def group(self, workspace: str, group: str) -> dict | None:
        return self.store.get("group", workspace, group)

    def create_group(self, workspace: str, name: str, *, actor: str) -> dict:
        s = slug(name)
        if self.group(workspace, s):
            raise WorkspaceError(f"A group {name} already exists")
        g = {"workspace": workspace, "slug": s, "name": name.strip(), "members": []}
        self.store.put("group", workspace, s, g)
        self.store.audit(workspace, actor, "group.create", {"group": s})
        return g

    def set_group(self, workspace: str, group: str, *, members: list[str], actor: str) -> dict:
        g = self.group(workspace, group)
        if not g:
            raise WorkspaceError(f"No group {group}")
        known = {m["id"] for m in self.store.list("member", workspace)}
        missing = [m for m in members if m not in known]
        if missing:
            raise WorkspaceError(f"Not members of this workspace: {', '.join(missing)}")
        g["members"] = sorted(set(members))
        self.store.put("group", workspace, group, g)
        self.store.audit(workspace, actor, "group.members", {"group": group, "members": g["members"]})
        return g

    def delete_group(self, workspace: str, group: str, *, actor: str) -> None:
        used = [pid for pid in self.products(workspace)
                if any(group in gs for gs in (self.mapping(pid) or {}).get("gates", {}).values())]
        if used:
            raise WorkspaceError(f"{group} approves gates on {', '.join(used)}: change those first")
        traces = [scope for scope in (workspace, *self.products(workspace))
                  if group in self.support(scope).get("mlflow_groups", [])]
        if traces:
            raise WorkspaceError(f"{group} may open agent traces on {', '.join(traces)}: change that first")
        self.store.delete("group", workspace, group)
        self.store.audit(workspace, actor, "group.delete", {"group": group})

    # ------------------------------------------------------------------ gate mappings

    def mapping(self, product_id: str, version: int | None = None) -> dict | None:
        """The product's gate-to-group mapping: a given version (a feature's pin) or the latest."""
        ws = self.workspace_of(product_id)
        versions = [m for m in self.store.list("gates", ws) if m["product"] == product_id]
        if not versions:
            return None
        if version is None:
            return max(versions, key=lambda m: m["version"])
        return next((m for m in versions if m["version"] == version), None)

    def set_mapping(self, product_id: str, gates: dict[str, list[str]], *, actor: str) -> dict:
        ws = self.workspace_of(product_id)
        if not ws:
            raise WorkspaceError(f"Unknown product {product_id}")
        unknown = sorted(set(gates) - set(GATES))
        if unknown:
            raise WorkspaceError(f"Unknown gates {unknown}: use {list(GATES)}")
        have = {g["slug"] for g in self.groups(ws)}
        missing = sorted({g for gs in gates.values() for g in gs} - have)
        if missing:
            raise WorkspaceError(f"No such groups: {', '.join(missing)}")
        with self._lock:
            cur = self.mapping(product_id)
            m = {"product": product_id, "version": (cur["version"] + 1) if cur else 1,
                 "gates": {g: sorted(set(v)) for g, v in gates.items() if v}, "by": actor, "at": now()}
            self.store.put("gates", ws, f"{product_id}:{m['version']:06d}", m)
        self.store.audit(ws, actor, "gates.set", {"product": product_id, "version": m["version"], "gates": m["gates"]})
        return m

    # ------------------------------------------------------------------ support access

    def support(self, scope: str) -> dict:
        """Who may open an MLflow's agent traces, latest version. An MLflow belongs to clusters: the
        workspace's shared pair (scope: the workspace id), or a product's own (scope: its id, for
        products that don't share, as PHI and payments never do). Empty until an admin grants it."""
        ws = scope if self.get(scope) else self.workspace_of(scope)
        stored = self.store.list("support", ws) if ws else []
        versions = [m for m in stored if m.get("scope", m.get("product")) == scope]
        latest = max(versions, key=lambda m: m["version"]) if versions else {"mlflow_groups": [], "version": 0}
        return {**latest, "scope": scope}

    def set_support(self, scope: str, *, mlflow_groups: list[str], actor: str) -> dict:
        ws = scope if self.get(scope) else self.workspace_of(scope)
        if not ws:
            raise WorkspaceError(f"Unknown workspace or product {scope}")
        have = {g["slug"] for g in self.groups(ws)}
        missing = sorted(set(mlflow_groups) - have)
        if missing:
            raise WorkspaceError(f"No such groups: {', '.join(missing)}")
        with self._lock:
            cur = self.support(scope)
            m = {"scope": scope, "version": cur["version"] + 1, "mlflow_groups": sorted(set(mlflow_groups)),
                 "by": actor, "at": now()}
            self.store.put("support", ws, f"{scope}:{m['version']:06d}", m)
        self.store.audit(ws, actor, "support.set", {"scope": scope, "version": m["version"],
                                                    "mlflow_groups": m["mlflow_groups"]})
        return m

    def approvers(self, product_id: str, version: int | None = None) -> dict[str, list[str]]:
        """Gate -> ["group:<workspace>/<group>", ...] from the mapping (pinned version or latest)."""
        m = self.mapping(product_id, version)
        ws = self.workspace_of(product_id)
        return {g: [f"group:{ws}/{s}" for s in gs] for g, gs in (m or {}).get("gates", {}).items()}

    def merge(self, snap, version: int | None):
        """A governance snapshot whose product approvers include the mapping's groups, and whose pins
        record the mapping version, so a feature started now keeps it."""
        extra = self.approvers(snap.product.product_id, version)
        m = self.mapping(snap.product.product_id, version)
        pins = {**snap.pins, "groups": m["version"] if m else 0}
        if not extra:
            return replace(snap, pins=pins)
        approvers = {k: list(v) for k, v in snap.product.approvers.items()}
        for gate, names in extra.items():
            approvers[gate] = [*approvers.get(gate, []), *[n for n in names if n not in approvers.get(gate, [])]]
        return replace(snap, pins=pins, product=replace(snap.product, approvers=approvers))
