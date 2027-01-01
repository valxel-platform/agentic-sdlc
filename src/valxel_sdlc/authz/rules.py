"""Compile the packaged policy once. Only the closed operators below can run."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

from . import Decision, Resource, Subject, allow, deny
from .facts import Facts

Predicate = Callable[[Facts], bool]
ROLES = ("viewer", "member", "approver", "admin", "owner")
KINDS = ("person", "assistant", "agent")
FLAGS = frozenset(
    [
        "strong",
        "registered",
        "self_serve",
        "open_dev",
        "org_member",
        "no_workspace_role",
        "product_member",
        "platform_org",
        "required_scope",
        "author",
        "named",
        "direct_approver",
        "tool_owner",
        "general",
        "granted_group",
    ]
)
CHOICES = {
    "kind": KINDS,
    "workspace_roles": ROLES,
    "parent_roles": ROLES,
    "wants": ("page", "grafana", "traces", "logs", "mlflow"),
}


@dataclass(frozen=True)
class Rule:
    action: str
    says: str
    today: str
    check: Callable[[Subject, Resource, dict], Decision]


def _choice(key: str, values: list) -> Predicate:
    if not isinstance(values, list) or not values or any(v not in CHOICES[key] for v in values):
        raise ValueError("invalid choice")
    allowed = frozenset(values)
    if key == "kind":
        return lambda f: f.subject.kind in allowed
    if key == "wants":
        return lambda f: f.context.get("wants") in allowed
    if key == "workspace_roles":
        return lambda f: f.resource.kind == "workspace" and f.subject.role_in(f.resource.id) in allowed
    return lambda f: bool(f.resource.workspace) and f.subject.role_in(f.resource.workspace) in allowed


def _atom(key: str, value: object) -> Predicate:
    if key in CHOICES and isinstance(value, list):
        return _choice(key, value)
    if key == "max_age_seconds" and type(value) is int and value > 0:
        return lambda f: f.subject.signed_in_at > 0 and 0 <= f.context["now"] - f.subject.signed_in_at <= value
    if isinstance(value, str) and value.strip():
        if key == "scope":
            return lambda f: value in f.subject.scopes
        if key == "workspace_group":
            return lambda f: f.in_group(value)
    raise ValueError("unknown operator or invalid argument")


def _combine(key: str, terms: tuple[Callable[[Facts], str], ...]) -> Callable[[Facts], str]:
    def failed_terms(f: Facts) -> str:
        failures = []
        for term in terms:
            failure = term(f)
            if key == "all" and failure:
                return failure
            if key == "any" and not failure:
                return ""
            if failure:
                failures.append(failure)
        return " or ".join(failures)

    return failed_terms


def _compile(expr: object, depth: int = 0) -> Callable[[Facts], str]:
    """Empty string permits. Failures name policy terms only, never caller or resource values."""
    if depth > 12:
        raise ValueError("policy nesting limit")
    if isinstance(expr, str) and expr in FLAGS:
        return lambda f: "" if f.matches(expr) else expr
    if not isinstance(expr, dict) or len(expr) != 1:
        raise ValueError("expected one operator")
    key, value = next(iter(expr.items()))
    if key == "some_product":
        test = _compile(value, depth + 1)

        def some_product(f: Facts) -> str:
            for resource, context in f.context.get("products", ()):
                if not test(Facts(f.subject, resource, context)):
                    return ""
            return "some_product"

        return some_product
    if key in ("all", "any") and isinstance(value, list) and value:
        terms = tuple(_compile(term, depth + 1) for term in value)

        return _combine(key, terms)
    test_atom = _atom(key, value)
    return lambda f: "" if test_atom(f) else key


def _rule(row: dict, subjects: tuple) -> Rule:
    required = {"action", "says", "today", "permit"}
    if not isinstance(row, dict) or set(row) - {"confirm_team_if_delegated"} != required:
        raise ValueError("invalid rule fields")
    if not all(isinstance(row[k], str) and row[k].strip() for k in ("action", "says", "today")):
        raise ValueError("missing rule metadata")
    action = row["action"]
    confirm = row.get("confirm_team_if_delegated", False)
    if not re.fullmatch(r"[a-z_]+(?:\.[a-z_]+)+", action) or not isinstance(confirm, bool):
        raise ValueError("invalid action or obligation")
    failure = _compile(row["permit"])

    def check(subject: Subject, resource: Resource, context: dict) -> Decision:
        if not subject.login.strip() or subject.kind not in subjects or not resource.id:
            return deny("missing identity or resource")
        reason = failure(Facts(subject, resource, context))
        if reason:
            return deny(f"{action}: requires {reason}")
        if confirm and context.get("via_team"):
            return allow("confirm_team")
        return allow()

    return Rule(action, row["says"], row["today"], check)


def _unique(pairs: list) -> dict:
    if len(dict(pairs)) != len(pairs):
        raise ValueError("duplicate policy field")
    return dict(pairs)


def load_policy(raw: bytes) -> tuple[dict[str, Rule], str]:
    doc = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(doc, dict) or set(doc) != {"schema", "revision", "subjects", "rules"}:
        raise ValueError("invalid policy fields")
    if type(doc["schema"]) is not int or doc["schema"] != 1:
        raise ValueError("unsupported schema")
    if type(doc["revision"]) is not int or doc["revision"] < 1:
        raise ValueError("invalid revision")
    if not isinstance(doc["rules"], list) or not doc["rules"]:
        raise ValueError("missing rules")
    subjects = doc["subjects"]
    if not isinstance(subjects, list) or not subjects or any(v not in KINDS for v in subjects):
        raise ValueError("invalid subjects")
    rules: dict[str, Rule] = {}
    for row in doc["rules"]:
        rule = _rule(row, tuple(subjects))
        if rule.action in rules:
            raise ValueError("duplicate action")
        rules[rule.action] = rule
    return rules, f"{doc['revision']}:{hashlib.sha256(raw).hexdigest()}"


try:
    _rules, POLICY_ID = load_policy(Path(__file__).with_name("policy.json").read_bytes())
except (OSError, ValueError, RecursionError):
    logging.getLogger("valxel.authz").error("authz.policy.invalid: denying all policy decisions")
    _rules, POLICY_ID = {}, "invalid"


RULES = MappingProxyType(_rules)


def table() -> list[dict]:
    """The rules for review: action, the rule, and where it's decided today."""
    return [{"action": r.action, "says": r.says, "today": r.today} for r in RULES.values()]
