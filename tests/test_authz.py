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

ROOT = Path(__file__).resolve().parent.parent
ROUTERS = ROOT / "src/valxel_sdlc/api/routers"
INVENTORY = ROOT / "config/authz-inventory.txt"
# Routes that use these decide through the rules (shadowed today, enforced at stage 3).
SHADOWED = ("admin_of", "may_start", "founder_of", "confirm_decider", "authz.")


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
    monkeypatch.setitem(RULES, "product.start", type(broken)(broken.action, "", "", lambda s, r, c: 1 / 0))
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


def _deciding_on_their_own() -> set[str]:
    """API routes that refuse (401/403) without going through a shadowed helper."""
    out = set()
    for f in sorted(ROUTERS.glob("*.py")):
        for fn in (n for n in ast.walk(ast.parse(f.read_text())) if isinstance(n, ast.FunctionDef)):
            if not any(re.match(r"api\.(get|post|put|patch|delete)", ast.unparse(d)) for d in fn.decorator_list):
                continue
            src = ast.unparse(fn)
            if re.search(r"HTTPException\((401|403)", src) and not any(h in src for h in SHADOWED):
                out.add(f"{f.stem}.{fn.name}")
    return out


def test_no_new_route_decides_on_its_own():
    """The inventory (ADR 0015, stage 1): routes still deciding inline, to move into rules. It may
    only shrink: a new route uses a shadowed helper or authz, or is added here in review."""
    listed = {line.split("#")[0].strip() for line in INVENTORY.read_text().splitlines()} - {""}
    found = _deciding_on_their_own()
    assert found <= listed, f"routes deciding on their own, not in {INVENTORY.name}: {sorted(found - listed)}"
    assert not (listed - found), f"moved into the rules: take them out of {INVENTORY.name}: {sorted(listed - found)}"
