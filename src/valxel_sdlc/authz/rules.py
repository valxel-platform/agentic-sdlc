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


def _see(s: Subject, r: Resource, ctx: dict) -> Decision:
    if not ctx.get("registered"):
        return deny(f"no product {r.id}")
    if ctx.get("open") and not s.orgs and not s.roles:
        return allow()  # dev sign-in, with nobody's memberships
    if ctx["org"].lower() in {o.lower() for o in s.orgs}:
        return allow()
    if r.workspace in s.roles and (not s.products.get(r.workspace) or r.id in s.products[r.workspace]):
        return allow()
    return deny(f"not a member of {r.id}'s organization or workspace")


def _see_any(s: Subject, r: Resource, ctx: dict) -> Decision:
    return allow() if any(_see(s, p, facts) for p, facts in ctx["products"]) else deny("a member of no product")


def _approve(s: Subject, r: Resource, ctx: dict) -> Decision:
    """A login or GitHub team decides from any sign-in; a group only from a two-factor one."""
    named = [a for a in ctx["approvers"] if s.matches(a)]
    if s.strong and named:
        return allow()
    if any(not a.strip().lstrip("@").lower().startswith(("group:", "idp:")) for a in named):
        return allow()
    return deny("a group approves only from a two-factor sign-in" if named else "not one of its approvers")


def _asked_or_approve(s: Subject, r: Resource, ctx: dict) -> Decision:
    return allow() if ctx.get("created_by") == s.login else _approve(s, r, ctx)


def _named(s: Subject, r: Resource, ctx: dict) -> Decision:
    return allow() if any(s.matches(a) for a in ctx["approvers"]) else deny("not one of its owners")


def _tool_owner(s: Subject, r: Resource, ctx: dict) -> Decision:
    return allow() if {s.login, *s.teams} & set(ctx["owners"]) else deny("not one of the tool's owners")


def _platform_org(s: Subject, r: Resource, ctx: dict) -> Decision:
    return allow() if r.id.lower() in {o.lower() for o in s.orgs} else deny(f"not a member of {r.id}")


def _member(s: Subject, r: Resource, ctx: dict) -> Decision:
    return allow() if r.id in s.roles else deny(f"not a member of {r.id}")


def _owner(s: Subject, r: Resource, ctx: dict) -> Decision:
    return allow() if s.role_in(r.id) == "owner" else deny(f"only {r.id}'s owners")


def _editor(s: Subject, r: Resource, ctx: dict) -> Decision:
    ok = rank(s.role_in(r.workspace)) >= rank("admin")
    return allow() if ok else deny(f"only {r.workspace}'s admins")


def _support(s: Subject, r: Resource, ctx: dict) -> Decision:
    """`wants`: page, grafana, mlflow, logs or traces (support.py)."""
    groups = {g.lower() for g in s.groups}
    if not (_see(s, r, ctx) or (r.workspace and f"{r.workspace}/support".lower() in groups)):
        return deny(f"neither a member of {r.id} nor in its support group")
    granted = bool(r.workspace) and any(f"{r.workspace}/{g}".lower() in groups for g in ctx["mlflow_groups"])
    wants = ctx["wants"]
    if wants in ("page", "grafana", "traces") or granted:
        return allow()
    if wants == "logs" and ctx.get("data_class") == "general":
        return allow()
    return deny(f"{wants}: only the groups a workspace admin allows")


def _in_person(s: Subject, r: Resource, ctx: dict) -> Decision:
    return deny("in the web app, not through an assistant") if s.kind == "assistant" else allow()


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
    Rule("assistant.manage", "a person manages their assistants in the web app; an assistant never does",
         "api/routers/auth.py _assistant_call", _in_person),
    Rule("product.see", "a member of the product's GitHub org, or of its workspace with the product in their "
         "profile",
         "api/context.py sees", _see),
    Rule("intake.start", "whoever sees a product starts an intake chat",
         "api/routers/intake.py intake_start", _see_any),
    Rule("feature.resume", "whoever sees the product carries its stopped work on (viewers too)",
         "api/routers/features.py resume", _see),
    Rule("feature.sync", "whoever sees the product retries its tracker sync (viewers too)",
         "api/routers/features.py sync", _see),
    Rule("feature.change", "the person who asked for it, or its approvers, changes the request, its size or how "
         "it ships",
         "api/routers/threads.py change_request, change_ship, resize", _asked_or_approve),
    Rule("gate.decide", "a gate's approvers decide it", "api/routers/features.py decide", _approve),
    Rule("gate.override", "the traceability approvers release with gaps", "api/routers/features.py decide", _approve),
    Rule("record.merge", "the thread's approvers or the council merge its record and start its first feature",
         "api/routers/threads.py merge_record, first_feature", _approve),
    Rule("inception.start", "the inception starters start a product",
         "api/routers/threads.py create_inception, intake.py submit_sized", _approve),
    Rule("finding.accept", "the product's security approvers accept a finding's risk",
         "api/routers/findings.py accept_finding", _approve),
    Rule("break_glass.decide", "the product's security approvers decide a break-glass request or a merge",
         "api/routers/repo_governance.py _security_approver", _approve),
    Rule("incident.edit", "the product's on-call merges or splits its incidents",
         "api/routers/signals.py oncall", _approve),
    Rule("eval_case.decide", "the case's deciders accept or drop it",
         "api/routers/signals.py decide_eval_case", _approve),
    Rule("outcome.record", "the product's owners enter its numbers, from any sign-in",
         "api/routers/reports.py record_reading", _named),
    Rule("observability.review", "the product's owners and architects run its tuning review, from any sign-in",
         "api/routers/reports.py review_observability_now", _named),
    Rule("tool.own", "the tool's owners (VALXEL_EVAL_APPROVERS) see its health, safe mode and eval cases",
         "api/routers/auth.py tool_owner", _tool_owner),
    Rule("signals.unmatched", "members of the platform's organization see signals that matched no product",
         "api/routers/signals.py unmatched_signals", _platform_org),
    Rule("support.open", "a member or the workspace's support group opens the page, Grafana and traces; agent traces, "
         "and logs that may hold customer data, only the groups an admin allows",
         "api/routers/support.py open_, product, reading", _support),
    Rule("support.settings", "the workspace's admins choose who may open agent traces, from any sign-in",
         "api/routers/support.py set_settings", _editor),
    Rule("workspace.see", "a workspace's members see its shared cloud accounts",
         "api/routers/workspaces.py cloud_accounts", _member),
    Rule("workspace.plan", "a workspace's owners change its plan",
         "api/routers/workspaces.py change_plan", _owner),
]}


def table() -> list[dict]:
    """The rules for review: action, the rule, and where it's decided today."""
    return [{"action": r.action, "says": r.says, "today": r.today} for r in RULES.values()]
