"""Who may do what, decided in one function (ADR 0015; ADR 0008, fix 10).

    decide(subject, action, resource, context) -> Decision

`subject` is a person, an assistant acting for one (with its scopes) or an agent session. `action`
is one of the closed list in `rules.RULES`. `resource` names what it's done to. `context` carries
what a rule needs that isn't the subject's own: the time, the gate's approvers and author, the
product's workspace, whether the workspace is paused. A rule never reads a request.

A Decision is allow or deny, a reason a person can read, and obligations the caller must meet
before acting (a recent sign-in, a passkey, confirming a team with GitHub). Row-level security and
cloud IAM remain the last layer: this is the first.

**Shadow mode** (ADR 0015, stage 2). Today's checks still decide. Each calls `shadow(...)` with
its own answer; `decide` runs beside it, and a disagreement is logged (`authz.disagree`, with the
action, the subject and both answers) and counted, never acted on. Enforcement requires separate review.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger("valxel.authz")


def names(approver: str, login: str, teams: Iterable[str], groups: Iterable[str]) -> bool:
    """An approver entry (a login, a GitHub team, a workspace's or an identity provider's group) names this person."""
    a = approver.strip().lstrip("@").lower()
    if a.startswith("group:"):  # a workspace's approver group
        return a[len("group:"):] in {g.lower() for g in groups}
    if "/" in a or a.startswith("idp:"):  # a team; or a group in the team's own identity provider, read at sign-in
        return a in {t.lower() for t in teams}
    return a == login.lower()


@dataclass(frozen=True)
class Subject:
    """Who is asking. `kind`: person, assistant (a person's MCP or A2A client) or agent (a session)."""

    login: str
    kind: str = "person"
    roles: dict[str, str] = field(default_factory=dict)  # workspace -> role
    strong: bool = False  # a passkey sign-in
    signed_in_at: float = 0.0
    scopes: frozenset[str] = frozenset()  # an assistant's (fix 4); empty for people and agents
    idp: str = ""
    orgs: tuple[str, ...] = ()
    teams: tuple[str, ...] = ()
    groups: tuple[str, ...] = ()
    products: dict[str, list[str]] = field(default_factory=dict)  # workspace -> those they may see ([] = all)

    @classmethod
    def of(cls, user: Any, scopes: frozenset[str] | None = None) -> Subject:
        """From the web app's User (web/auth.py)."""
        idp = str(getattr(user, "idp", "") or "")
        return cls(login=str(getattr(user, "login", "") or ""), kind="assistant" if idp == "mcp" else "person",
                   roles=dict(getattr(user, "roles", {}) or {}), strong=bool(getattr(user, "strong", False)),
                   signed_in_at=float(getattr(user, "signed_in_at", 0) or 0), scopes=frozenset(scopes or ()),
                   idp=idp, orgs=tuple(getattr(user, "orgs", None) or ()),
                   teams=tuple(getattr(user, "teams", None) or ()),
                   groups=tuple(getattr(user, "groups", None) or ()),
                   products=dict(getattr(user, "products", None) or {}))

    def role_in(self, workspace: str) -> str:
        return self.roles.get(workspace, "")

    def matches(self, approver: str) -> bool:
        return names(approver, self.login, self.teams, self.groups)


@dataclass(frozen=True)
class Resource:
    kind: str  # workspace, product, feature, gate, assistant
    id: str
    workspace: str = ""


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str = ""
    obligations: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return self.allowed


def allow(*obligations: str, reason: str = "") -> Decision:
    return Decision(True, reason, tuple(obligations))


def deny(reason: str) -> Decision:
    return Decision(False, reason)


def decide(subject: Subject, action: str, resource: Resource, context: dict | None = None) -> Decision:
    """The one answer to "may `subject` do `action` to `resource`?" An action without a rule is denied."""
    from .rules import RULES

    rule = RULES.get(action)
    if rule is None:
        return deny(f"no rule for {action}: nothing is allowed without one")
    ctx = {"now": time.time(), **(context or {})}
    try:
        return rule.check(subject, resource, ctx)
    except Exception as exc:  # a rule that fails denies
        log.exception("authz rule %s failed", action)
        return deny(f"{action}: the rule couldn't decide ({type(exc).__name__})")


# --- shadow mode ----------------------------------------------------------------------------------
_lock = threading.Lock()
counts: Counter = Counter()  # (action, "agree" | "disagree") -> n, for /metrics and the report
recent: list[dict] = []  # the last disagreements, newest last
RECENT = 200
_audit: list = [None]  # where disagreements are recorded (the audit trail), set by the app


def record_to(audit: Any) -> None:
    _audit[0] = audit


def shadow(action: str, subject: Subject, resource: Resource, context: dict | None, today: bool) -> Decision:
    """Compare today's answer with decide()'s, record a disagreement, and return decide()'s answer
    without acting on it. Never raises."""
    try:
        from .rules import POLICY_ID

        got = decide(subject, action, resource, context)
    except Exception:  # never let the shadow break the real check
        log.exception("authz shadow %s", action)
        return deny("shadow failed")
    agree = bool(got) == bool(today)
    log.info("authz.shadow policy=%s action=%s kind=%s allowed=%s agree=%s",
             POLICY_ID, action, subject.kind, got.allowed, agree)
    with _lock:
        counts[(action, "agree" if agree else "disagree")] += 1
        if not agree:
            row = {"at": time.time(), "action": action, "subject": subject.login, "kind": subject.kind,
                   "resource": f"{resource.kind}:{resource.id}", "today": bool(today), "decide": bool(got),
                   "reason": got.reason, "policy_id": POLICY_ID}
            recent.append(row)
            del recent[:-RECENT]
    if not agree:
        log.warning("authz.disagree %s %s on %s:%s: today %s, decide %s (%s)", action, subject.login,
                    resource.kind, resource.id, "allow" if today else "deny", "allow" if got else "deny", got.reason)
        audit = _audit[0]
        if audit is not None:
            try:
                audit.record("authz.disagree", actor=subject.login, resource=(resource.kind, [resource.id]),
                             workspace=resource.workspace or None,
                             details={"action": action, "today": bool(today), "decide": bool(got),
                                      "reason": got.reason, "policy_id": POLICY_ID})
            except Exception:  # the record is best effort; the log line above stands
                log.exception("authz.disagree not recorded")
    return got


def report() -> dict:
    """Agreement per action, and the latest disagreements: what stage 3 waits on."""
    from .rules import POLICY_ID

    with _lock:
        actions = sorted({a for a, _ in counts})
        return {"policy_id": POLICY_ID,
                "actions": {a: {"agree": counts[(a, "agree")], "disagree": counts[(a, "disagree")]} for a in actions},
                "recent": list(recent)}
