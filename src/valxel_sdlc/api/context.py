"""What every route group shares: the engine, sign-in, and who may do what.

create_app builds one Context; each module in api/routers takes it and returns its routes."""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any

from fastapi import HTTPException, Request

from .. import authz
from ..engine import FeatureEngine
from ..intake import IntakeStore
from ..workspaces import IdentityRefused
from ..web.auth import (
    SESSION_COOKIE,
    PRIVILEGED_TTL,
    AuthConfig,
    GitHubOAuth,
    SessionSigner,
    User,
    can_decide,
    needs_passkey,
    user_from_payload,
)

TEAM_RECHECK_S = 300  # how long GitHub's "still a member" holds before a decision asks again
CONNECT_COOKIE = "valxel_connect"  # an OAuth tool connection's state, between Valxel and the vendor


def make_context(engine: FeatureEngine | None, auth: AuthConfig | None, oauth: GitHubOAuth | None) -> SimpleNamespace:
    """The shared state and helpers, as closures over this app's engine and sign-in settings."""
    state: dict[str, Any] = {"engine": engine, "pool": None}
    auth = auth or AuthConfig.from_env()
    signer = SessionSigner(auth.ring())
    oauth = oauth or GitHubOAuth(auth)
    from ..web.assistant_grants import MemoryGrants
    from ..web.sessions import MemorySessions

    # Postgres once the engine has a database (api/app.py): intake chats, revoked sessions, and the
    # assistants people have connected.
    stores: dict[str, Any] = {"intakes": IntakeStore(), "sessions": MemorySessions(),
                              "assistant_grants": MemoryGrants()}
    team_seen: dict[tuple[str, str], float] = {}  # (team, login) -> until when GitHub's "yes" holds

    def eng() -> FeatureEngine:
        return state["engine"]

    def with_memberships(user: User) -> User:
        """The person's workspaces, roles and groups, read now (valxel_sdlc.workspaces): a member
        removed or suspended loses them on their next request, whatever their cookie says."""
        ws: Any = eng().services.workspaces
        if ws is None:
            return user
        ws.confined = auth.confined
        if auth.mode != "dev" and not user.issuer:  # a session from before accounts were kept
            raise HTTPException(401, "Sign in again to continue")
        try:
            mine = ws.memberships(user.login, user.email, user.issuer, user.subject)
        except IdentityRefused as exc:
            raise HTTPException(401, str(exc), headers={"Cache-Control": "no-store"}) from exc
        user.roles = {m["workspace"]: m["role"] for m in mine}
        user.products = {m["workspace"]: list(m.get("products") or []) for m in mine}
        user.groups = ws.groups_of({m["id"] for m in mine}, set(user.roles))
        return user

    def session(request: Request) -> dict | None:
        """The cookie's payload, unless it was revoked (web/sessions.py): signed out, signed out
        everywhere, or by an admin."""
        payload = signer.loads(request.cookies.get(SESSION_COOKIE))
        if payload and stores["sessions"].revoked(payload):
            return None
        return payload

    def signed_in(request: Request) -> User | None:
        """Who sent this request, with their memberships, or None: no checks beyond the session."""
        user = user_from_payload(session(request))
        try:
            return with_memberships(user) if user is not None else None
        except HTTPException:  # another account with a member's address: nobody
            return None

    def current_user(request: Request) -> User:
        user = user_from_payload(session(request))
        if user is None:
            raise HTTPException(401, "Sign in to continue")
        user = with_memberships(user)
        from ..workspaces import rank

        if (any(rank(r) >= rank("approver") for r in user.roles.values())
                and time.time() - (user.signed_in_at or 0) > PRIVILEGED_TTL):
            raise HTTPException(401, "Approvers and admins sign in again every 4 hours")
        if (request.method not in ("GET", "HEAD") and "application/json" not in request.headers.get("content-type", "")
                and request.headers.get("x-valxel-client") != "web"):
            # With SameSite=Lax cookies this blocks cross-site form posts. A request that isn't JSON (a
            # file upload, a DELETE) carries X-Valxel-Client instead, which a cross-site form can't send.
            raise HTTPException(415, "Send JSON")
        return user

    def confirm_decider(user: User, approvers: list[str]) -> None:
        """Before a decision by someone can_decide already let through (review finding 5):

        - their sign-in is less than 4 hours old, whoever they are (a GitHub team approver has no
          workspace role, so current_user's check didn't cover them);
        - a team they decide through still has them: teams are read at sign-in and kept in the
          cookie, so GitHub is asked now. A "yes" holds for TEAM_RECHECK_S; a "no" isn't kept, so
          being added back works at once. If GitHub can't say, the decision waits (fail closed).
        Deciding through their own login or a workspace group (read on every request) needs no call."""
        recent = time.time() - (user.signed_in_at or 0) <= PRIVILEGED_TTL
        via = [a.strip().lstrip("@") for a in approvers if user.matches(a)]
        authz.shadow("feature.decide.signin", authz.Subject.of(user), authz.Resource("gate", ",".join(approvers)[:200]),
                     {"via_team": any("/" in a and not a.lower().startswith("group:") for a in via)}, recent)
        if not recent:
            raise HTTPException(401, "Deciding needs a sign-in from the last 4 hours: sign in again")
        if not via or any(not a.lower().startswith("group:") and "/" not in a for a in via):
            return  # their own login
        if any(a.lower().startswith("group:") for a in via) and user.strong:
            return  # a workspace group, read on every request
        if any(a.lower().startswith("idp:") for a in via) and user.strong:
            return  # an identity provider's group, read at a sign-in from the last 4 hours
        gh = eng().services.github
        from ..integrations.github import StubGitHub

        if user.idp == "dev" and not isinstance(gh, StubGitHub):
            return  # dev sign-in's teams are made up: a live GitHub doesn't know them
        unknown = False
        now = time.time()
        for team in (a for a in via if "/" in a and not a.lower().startswith("group:")):
            key = (team.lower(), user.login.lower())
            if team_seen.get(key, 0) > now:
                return
            org, slug = team.split("/", 1)
            member = gh.team_member(org=org, team=slug, login=user.login)
            if member:
                team_seen[key] = now + TEAM_RECHECK_S
                return
            unknown = unknown or member is None
        if unknown:
            raise HTTPException(503, "GitHub can't confirm your team membership right now; try again shortly")
        raise HTTPException(403, f"GitHub says you're no longer in {', '.join(via)}: you can't decide this")

    def lanes_for(user: User) -> list[str]:
        """Products the person may see: their GitHub org's (as before), and their workspaces' (all, or
        the products their profile lists)."""
        reg = eng().services.settings.registry
        if auth.mode == "dev" and not user.orgs and not user.roles:
            return list(reg)
        return [pid for pid, e in reg.items() if user.member_of(e.governance.org)
                or (e.workspace in user.roles and (not user.products.get(e.workspace)
                                                   or pid in user.products[e.workspace]))]

    def role_in(user: User, workspace: str) -> str:
        return user.roles.get(workspace, "")

    def may_start(user: User, product_id: str) -> None:
        """Viewers see a product but don't start work on it."""
        ws = eng().services.settings.registry[product_id].workspace
        today = role_in(user, ws) != "viewer"
        resource, facts = product_facts(product_id)
        authz.shadow("product.start", authz.Subject.of(user), resource, facts, today)
        if not today:
            raise HTTPException(403, "Viewers can't start features; ask an admin for the member role")

    def founder_of(user: User, workspace: str) -> None:
        """An admin of a self-serve workspace may start its products: their Product group approves
        the product gate, not the platform's council."""
        self_serve = bool((wsx().get(workspace) or {}).get("self_serve"))
        authz.shadow("workspace.found", authz.Subject.of(user), authz.Resource("workspace", workspace, workspace),
                     {"self_serve": self_serve}, _admin_ok(user, workspace) and self_serve)
        admin_of(user, workspace)
        if not self_serve:
            raise HTTPException(403, f"{workspace}'s products are started by the product council")

    def _admin_ok(user: User, workspace: str) -> bool:
        from ..workspaces import rank

        return rank(role_in(user, workspace)) >= rank("admin") and bool(user.strong)

    def admin_of(user: User, workspace: str) -> str:
        from ..workspaces import rank

        authz.shadow("workspace.admin", authz.Subject.of(user), authz.Resource("workspace", workspace, workspace),
                     None, _admin_ok(user, workspace))
        role = role_in(user, workspace)
        if rank(role) < rank("admin"):
            raise HTTPException(403, f"Only {workspace}'s admins can do that")
        if not user.strong:
            raise HTTPException(403, "Changing a workspace needs a passkey sign-in. Choose 'Use a passkey' "
                                     "(add one first from your workspace page), then try again.")
        return role

    def decorate(fid: str, item: dict, user: User) -> dict:
        if item["type"] == "external":  # CI or OpenChoreo, not a person
            return {**item, "approvers": [], "can_decide": False}
        approvers = list(item.get("approvers") or [])
        out = {**item, "approvers": approvers, "can_decide": can_decide(user, {"approvers": approvers}),
               "needs_passkey": needs_passkey(user, approvers)}
        if out["can_decide"]:
            why = eng().separation_for(fid, item, user.login)
            if why:  # they may still send it back or stop it; approving goes to another approver
                out["separation"] = item.get("separation") or why
                if eng().services.settings.limits.separation_of_duties_waiver:
                    out["waiver_allowed"] = True  # or they approve it themselves, with a reason
        return out

    def local_path(path: str) -> str:
        """A page of this app to return to after sign-in, or "/": never another site."""
        ok = path.startswith("/") and not path.startswith(("//", "/\\", "/api/")) and "\n" not in path and "\r" not in path
        return path[:300] if ok else "/"


    def independent_review():
        """Reviews every product PR with an agent that has none of its author's context (T-144)."""
        if "independent_review" not in stores:
            from ..independent_review import IndependentReview

            stores["independent_review"] = IndependentReview(eng().services, eng().services.github)
        return stores["independent_review"]

    def wsx():
        ws = eng().services.workspaces
        if ws is None:
            raise HTTPException(404, "Workspaces are off")
        return ws

    def allowed(user: User, action: str, resource: authz.Resource, context: dict | None, today: bool) -> bool:
        """Today's answer. The action's rule runs beside it, and a disagreement is recorded (ADR 0015, stage 2)."""
        authz.shadow(action, authz.Subject.of(user), resource, context, today)
        return today

    def product_facts(product_id: str) -> tuple[authz.Resource, dict]:
        """The product as a rule sees it: its workspace and the GitHub org that owns it."""
        e = eng().services.settings.registry.get(product_id)
        return (authz.Resource("product", str(product_id or ""), e.workspace if e else ""),
                {"registered": e is not None, "org": e.governance.org if e else "", "open": auth.mode == "dev"})

    def sees(user: User, product_id: str, action: str = "product.see") -> bool:
        resource, facts = product_facts(product_id)
        return allowed(user, action, resource, facts, product_id in lanes_for(user))

    def approves(user: User, action: str, thing: str, approvers: list[str], *, product_id: str = "",
                 created_by: str | None = None) -> bool:
        """One of `approvers`, or the person who asked for it where the caller passes `created_by`."""
        today = (created_by is not None and created_by == user.login) or can_decide(user, {"approvers": approvers})
        resource = authz.Resource(action.split(".", 1)[0], thing, product_facts(product_id)[0].workspace)
        return allowed(user, action, resource, {"approvers": approvers, "created_by": created_by}, today)

    def member_of(user: User, product_id: str) -> None:
        if not sees(user, product_id):
            if product_id not in eng().services.settings.registry:
                raise HTTPException(404, f"Unknown product {product_id}")
            raise HTTPException(403, f"You aren't a member of {product_id}'s organization")

    return SimpleNamespace(state=state, auth=auth, signer=signer, oauth=oauth, stores=stores, eng=eng, with_memberships=with_memberships, signed_in=signed_in, session=session, confirm_decider=confirm_decider, current_user=current_user, lanes_for=lanes_for, role_in=role_in, may_start=may_start, founder_of=founder_of, admin_of=admin_of, decorate=decorate, local_path=local_path, independent_review=independent_review, wsx=wsx, member_of=member_of, allowed=allowed, product_facts=product_facts, sees=sees, approves=approves)
