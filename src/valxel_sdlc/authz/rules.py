"""The rules, one per action, and where each is decided today (ADR 0015's inventory).

Printed with `valxel authz rules`. Each rule reads only its arguments: the subject, the resource,
and the context the caller passes (the time, the gate's approvers, whether the workspace is paused).
Adding an action means adding a rule here, with the place it replaces.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from . import Decision, Resource, Subject, allow, deny

PRIVILEGED_TTL = 4 * 3600  # approvers and admins sign in again every 4 hours (api/context.py)
RESUME_SIGNIN_S = 3600  # resuming a paused workspace (fix 8)
ROLES = ("viewer", "member", "approver", "admin", "owner")  # workspaces.ROLES


def rank(role: str) -> int:
    return ROLES.index(role) if role in ROLES else -1


@dataclass(frozen=True)
class Rule:
    action: str
    says: str  # the rule in a sentence, for review
    today: str  # where it's decided today: what stage 3 replaces
    check: Callable[[Subject, Resource, dict], Decision]


def _start(s: Subject, r: Resource, ctx: dict) -> Decision:
    if s.role_in(r.workspace) == "viewer":
        return deny("viewers see a product but don't start work on it")
    return allow()


def _admin(s: Subject, r: Resource, ctx: dict) -> Decision:
    if rank(s.role_in(r.id)) < rank("admin"):
        return deny(f"only {r.id}'s admins")
    if not s.strong:
        return deny("changing a workspace needs a passkey sign-in")
    return allow()


def _found(s: Subject, r: Resource, ctx: dict) -> Decision:
    d = _admin(s, r, ctx)
    if not d:
        return d
    if not ctx.get("self_serve"):
        return deny(f"{r.id}'s products are started by the product council")
    return allow()


def _pause(s: Subject, r: Resource, ctx: dict) -> Decision:
    if rank(s.role_in(r.id)) < rank("admin"):
        return deny(f"only {r.id}'s admins can pause it")
    if s.kind == "assistant" and "decide" not in s.scopes:
        return deny("an assistant pauses only with the decide scope")
    return allow()


def _resume(s: Subject, r: Resource, ctx: dict) -> Decision:
    d = _admin(s, r, ctx)
    if not d:
        return d
    if s.kind == "assistant" or ctx["now"] - s.signed_in_at > RESUME_SIGNIN_S:
        return deny("resuming needs a sign-in within the last hour, in the web app")
    return allow()


def _decide_signin(s: Subject, r: Resource, ctx: dict) -> Decision:
    if ctx["now"] - s.signed_in_at > PRIVILEGED_TTL:
        return deny("deciding needs a sign-in from the last 4 hours")
    return allow(*(["confirm_team"] if ctx.get("via_team") else []))


def _assistant_scope(s: Subject, r: Resource, ctx: dict) -> Decision:
    need = ctx.get("needs")
    if not need:
        return deny(f"assistants can't reach {r.id}")
    if need not in s.scopes:
        return deny(f"this assistant wasn't granted the {need} scope")
    return allow()


def _revoke_member_assistant(s: Subject, r: Resource, ctx: dict) -> Decision:
    return _admin(s, Resource("workspace", r.workspace, r.workspace), ctx)


RULES: dict[str, Rule] = {r.action: r for r in [
    Rule("product.start", "anyone but a viewer of the product's workspace starts work on it",
         "api/context.py may_start", _start),
    Rule("workspace.admin", "a workspace's admins and owners change it, from a passkey sign-in",
         "api/context.py admin_of", _admin),
    Rule("workspace.found", "an admin of a self-serve workspace starts its products",
         "api/context.py founder_of", _found),
    Rule("workspace.pause", "any admin pauses a workspace, from any sign-in; an assistant needs decide",
         "api/routers/workspaces.py pause_workspace", _pause),
    Rule("workspace.resume", "an admin resumes it after a passkey sign-in within the hour, in the web app",
         "api/routers/workspaces.py resume_workspace", _resume),
    Rule("feature.decide.signin", "a gate is decided from a sign-in less than 4 hours old; a team approver's "
         "team is confirmed with GitHub", "api/context.py confirm_decider", _decide_signin),
    Rule("assistant.call", "an assistant reaches a route only with the scope it needs (fix 4)",
         "api/mcp.py call_api", _assistant_scope),
    Rule("assistant.revoke_member", "an admin of the member's workspace revokes their assistant (fix 5)",
         "api/routers/workspaces.py revoke_member_assistant", _revoke_member_assistant),
]}


def table() -> list[dict]:
    """The rules for review: action, the rule, and where it's decided today."""
    return [{"action": r.action, "says": r.says, "today": r.today} for r in RULES.values()]
