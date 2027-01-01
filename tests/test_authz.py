"""ADR 0015 (fix 10): who may do what in one function. Stage 2: shadow mode. The rules mirror
today's checks; every disagreement is recorded, never acted on; and no new route may decide on its
own: it goes through a helper the rules shadow, or the inventory grows in review."""

import ast
import re
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from valxel_sdlc import authz
from valxel_sdlc.authz import Resource, Subject, decide
from valxel_sdlc.authz.rules import RULES, table
from valxel_sdlc.web.auth import User, can_decide

ROOT = Path(__file__).resolve().parent.parent
ROUTERS = ROOT / "src/valxel_sdlc/api/routers"
INVENTORY = ROOT / "config/authz-inventory.txt"
# A refusal beside one of these is compared with a rule (shadowed today, enforced at stage 3)...
SHADOWED = re.compile(r"\b(admin_of|may_start|founder_of|confirm_decider|member_of|sees|approves|opens|tool_owner"
                      r"|allowed)\(|authz\.shadow\(")
# ...unless the function also checks the person itself, where no rule sees it.
OWN_CHECK = re.compile(r"\bcan_decide\(|in lanes_for\(|\.matches\(|\brole_in\(|\.roles\b|user\.member_of\(")
# Refusals that aren't about what a person may do.
NOT_AUTHORIZATION = {
    "auth.callback": "signing in: there is nobody to decide about yet",
    "auth._admit": "signing in: whether the account is the member's (workspaces.py memberships)",
    "auth.link_sign_in": "the person's own account, and how recently they signed in to it",
    "auth.oidc_callback": "signing in: there is nobody to decide about yet",
    "intake.intake_message": "the gateway's rule on which data class a model provider may get",
}


def person(role="", ws="acme", strong=True, signed=0.0, **kw):
    return Subject(login="ana", roles={ws: role} if role else {}, strong=strong,
                   signed_in_at=signed or time.time(), **kw)


WS = Resource("workspace", "acme", "acme")


def test_an_action_without_a_rule_is_denied():
    d = decide(person("owner"), "workspace.delete", WS)
    assert not d and "no rule" in d.reason


@pytest.mark.parametrize(("role", "strong", "allowed"), [("admin", True, True), ("owner", True, True),
                                                         ("admin", False, False), ("approver", True, False),
                                                         ("", True, False)])
def test_workspace_admin(role, strong, allowed):
    assert bool(decide(person(role, strong=strong), "workspace.admin", WS)) is allowed


def test_viewers_dont_start_work():
    pr = Resource("product", "CLN", "acme")
    assert not decide(person("viewer"), "product.start", pr)
    assert decide(person("member"), "product.start", pr)


def test_pause_and_resume():
    assert decide(person("admin", strong=False), "workspace.pause", WS)  # stopping is never hard
    assert not decide(person("member"), "workspace.pause", WS)
    assistant = Subject(login="ana", kind="assistant", roles={"acme": "admin"}, scopes=frozenset({"read"}))
    assert not decide(assistant, "workspace.pause", WS)
    assert decide(person("admin", signed=time.time() - 60), "workspace.resume", WS)
    assert not decide(person("admin", signed=time.time() - 7200), "workspace.resume", WS)


def test_deciding_needs_a_recent_sign_in_and_a_team_is_confirmed():
    gate = Resource("gate", "f-1")
    assert not decide(person(signed=time.time() - 5 * 3600), "feature.decide.signin", gate)
    d = decide(person(), "feature.decide.signin", gate, {"via_team": True})
    assert d and d.obligations == ("confirm_team",)


def test_assistant_scopes():
    a = Subject(login="ana", kind="assistant", scopes=frozenset({"read"}))
    route = Resource("route", "POST /features/f/decisions/i")
    assert not decide(a, "assistant.call", route, {"needs": "decide"})
    assert decide(a, "assistant.call", Resource("route", "GET /me"), {"needs": "read"})
    assert not decide(a, "assistant.call", Resource("route", "DELETE /x"), {"needs": None})


def test_a_failing_rule_denies(monkeypatch):
    broken = RULES["product.start"]
    failure = type(broken)(broken.action, "", "", lambda s, r, c: 1 / 0)
    monkeypatch.setattr(authz.rules, "RULES", {"product.start": failure})
    assert not decide(person("member"), "product.start", Resource("product", "CLN", "acme"))


def test_shadow_records_disagreements_and_never_acts(monkeypatch):
    recorded = []
    authz.record_to(SimpleNamespace(record=lambda action, **kw: recorded.append((action, kw))))
    monkeypatch.setattr(authz, "counts", authz.Counter())
    monkeypatch.setattr(authz, "recent", [])
    got = authz.shadow("workspace.admin", person("member"), WS, None, today=True)  # today allowed, rule denies
    assert not got
    authz.shadow("workspace.admin", person("admin"), WS, None, today=True)  # agree
    rep = authz.report()
    assert rep["actions"]["workspace.admin"] == {"agree": 1, "disagree": 1}
    assert recorded and recorded[0][0] == "authz.disagree" and recorded[0][1]["details"]["today"] is True
    authz.record_to(None)


def test_every_rule_names_what_it_replaces():
    for r in table():
        assert r["says"] and r["today"], r["action"]


def _own_source(fn: ast.AST) -> str:
    """A function's code without the functions defined inside it."""
    nested = [n for child in ast.iter_child_nodes(fn) for n in ast.walk(child)
              if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)]
    return ast.unparse(fn) if not nested else "\n".join(
        ast.unparse(n) for n in getattr(fn, "body", []) if not any(x in nested for x in ast.walk(n)))


def _deciding_on_their_own(sources: dict[str, str] | None = None) -> set[str]:
    """Functions in the routers, routes (async too) and helpers, that refuse (401/403) without a
    shadowed helper, or beside one with a check of their own that no rule sees."""
    out = set()
    for name, text in (sources or {f.stem: f.read_text() for f in sorted(ROUTERS.glob("*.py"))}).items():
        for fn in (n for n in ast.walk(ast.parse(text)) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)):
            src = _own_source(fn)
            if not re.search(r"HTTPException\((401|403)", src):
                continue
            raw = OWN_CHECK.search(src) and not re.search(r"authz\.shadow|\b(allowed|opens)\(", src)
            if raw or not SHADOWED.search(src):
                out.add(f"{name}.{fn.name}")
    return out


def test_the_inventory_check_sees_async_routes_helpers_and_half_covered_ones():
    refuse = "    raise HTTPException(403, 'no')\n"
    found = _deciding_on_their_own({"r": (
        f"async def hook():\n{refuse}def helper():\n{refuse}"
        f"def half(user):\n    admin_of(user, 'w')\n    if not can_decide(user, {{}}):\n    {refuse}"
        f"def covered(user):\n    if not sees(user, 'p'):\n    {refuse}"
        f"def outer():\n    x = 1\n    def inner():\n    {refuse}")})
    assert found == {"r.hook", "r.helper", "r.half", "r.inner"}


def test_no_new_route_decides_on_its_own():
    """The inventory (ADR 0015, stage 1): routes still deciding inline, to move into rules. It may
    only shrink: a new route uses a shadowed helper or authz, or is added here in review."""
    listed = {line.split("#")[0].strip() for line in INVENTORY.read_text().splitlines()} - {""}
    found = _deciding_on_their_own() - set(NOT_AUTHORIZATION)
    assert found <= listed, f"routes deciding on their own, not in {INVENTORY.name}: {sorted(found - listed)}"
    assert not (listed - found), f"moved into the rules: take them out of {INVENTORY.name}: {sorted(listed - found)}"


# --- the routes' rules against today's answers -----------------------------------------------------
PEOPLE: dict[str, dict] = {
    "org": {"orgs": ["Acme"]},
    "member": {"roles": {"ws": "member"}},
    "narrowed": {"roles": {"ws": "member"}, "products": {"ws": ["OTHER"]}},
    "viewer": {"roles": {"ws": "viewer"}, "products": {"ws": ["CLN"]}},
    "admin": {"roles": {"ws": "admin"}},
    "owner": {"roles": {"ws": "owner"}},
    "elsewhere": {"orgs": ["rival"], "roles": {"other": "owner"}, "groups": ["other/support"]},
    "nobody": {},
    "support": {"groups": ["WS/support"]},
    "traces": {"roles": {"ws": "member"}, "groups": ["ws/ml"]},
    "team": {"teams": ["acme/leads"]},
    "group": {"groups": ["ws/leads"]},
    "group-one-factor": {"groups": ["ws/leads"], "strong": False},
    "idp-one-factor": {"teams": ["idp:leads"], "strong": False},
    "author": {"login": "Author"},
}
SEES = {"org", "member", "viewer", "admin", "owner", "traces"}
FACTS = {"registered": True, "org": "acme", "open": False}
CLN = Resource("product", "CLN", "ws")


def subject(who: str) -> Subject:
    return Subject.of(User(**{"login": who, **PEOPLE[who]}))


def let_in(action: str, resource: Resource, context: dict | None = None) -> set[str]:
    return {who for who in PEOPLE if decide(subject(who), action, resource, context)}


@pytest.mark.parametrize("action", ["product.see", "feature.resume", "feature.sync"])
def test_who_sees_a_product(action):
    assert let_in(action, CLN, FACTS) == SEES
    assert let_in(action, Resource("product", "NEW"), {**FACTS, "registered": False, "open": True}) == set()


def test_dev_sign_in_sees_everything_only_without_memberships():
    assert "nobody" in let_in("product.see", CLN, {**FACTS, "open": True})
    assert "elsewhere" not in let_in("product.see", CLN, {**FACTS, "open": True})


def test_starting_an_intake_takes_one_product():
    assert let_in("intake.start", Resource("intake", "new"), {"products": [(CLN, FACTS)]}) == SEES
    assert let_in("intake.start", Resource("intake", "new"), {"products": []}) == set()


@pytest.mark.parametrize("action", ["gate.decide", "gate.override", "record.merge", "inception.start", "finding.accept",
                                    "break_glass.decide", "incident.edit", "eval_case.decide"])
def test_who_approves(action):
    """A group approves only from a two-factor sign-in, whichever approver is listed first."""
    listed = ["@acme/leads", "group:ws/leads", "idp:leads", "owner"]
    want = {who for who in PEOPLE if can_decide(User(**{"login": who, **PEOPLE[who]}), {"approvers": listed})}
    assert let_in(action, Resource("gate", "f/1", "ws"), {"approvers": listed}) == want == {"team", "group", "owner"}
    assert let_in(action, Resource("gate", "f/1", "ws"), {"approvers": []}) == set()


def test_who_changes_a_request():
    asked = Resource("feature", "f", "ws")
    assert let_in("feature.change", asked, {"approvers": ["acme/leads"], "created_by": "Author"}) == {"author", "team"}
    assert let_in("feature.change", asked, {"approvers": [], "created_by": None}) == set()


@pytest.mark.parametrize("action", ["outcome.record", "observability.review"])
def test_owners_enter_numbers_from_any_sign_in(action):
    assert let_in(action, CLN, {"approvers": ["group:ws/leads"]}) == {"group", "group-one-factor"}


def test_who_opens_support():
    def who(wants, **kw):
        return let_in("support.open", CLN, {**FACTS, "mlflow_groups": ["ml"], "wants": wants, **kw})

    for wants in ("page", "grafana", "traces"):
        assert who(wants) == SEES | {"support"}
    assert who("mlflow") == {"traces"}
    assert who("logs", data_class="phi") == {"traces"}
    assert who("logs", data_class="general") == SEES | {"support"}


def test_workspace_and_tool_rules():
    ws = Resource("workspace", "ws", "ws")
    assert let_in("support.settings", CLN) == {"admin", "owner"}
    assert let_in("workspace.plan", ws) == {"owner"}
    assert let_in("workspace.see", ws) == {w for w in PEOPLE if "ws" in PEOPLE[w].get("roles", {})}
    assert let_in("signals.unmatched", Resource("platform", "ACME")) == {"org"}
    assert let_in("tool.own", Resource("tool", "valxel"), {"owners": {"acme/leads", "viewer"}}) == {"team", "viewer"}
    assert let_in("tool.own", Resource("tool", "valxel"), {"owners": set()}) == set()
    assert not decide(Subject.of(User(login="ana", idp="mcp")), "assistant.manage", Resource("assistant", "ana"))
    assert decide(Subject.of(User(login="ana")), "assistant.manage", Resource("assistant", "ana"))
