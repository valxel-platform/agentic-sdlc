"""Configuration is the policy. Exercise the same compiler used at startup."""

import json
from pathlib import Path

import pytest

from valxel_sdlc import authz
from valxel_sdlc.authz import Resource, Subject, rules

WS = Resource("workspace", "acme", "acme")
ADMIN = Subject("alex", roles={"acme": "admin"}, strong=True)
RAW = Path(rules.__file__).with_name("policy.json").read_bytes()


def compile_document(doc):
    return rules.load_policy(json.dumps(doc).encode())


def test_policy_only_edit_changes_decision_and_evidence():
    doc = json.loads(RAW)
    action = "workspace.admin"
    row = next(r for r in doc["rules"] if r["action"] == action)
    row["permit"] = {"all": [{"workspace_roles": ["owner"]}, "strong"]}
    revised, identity = compile_document(doc)
    assert identity != rules.POLICY_ID
    assert not revised[action].check(ADMIN, WS, {})
    assert authz.decide(ADMIN, action, WS)
    assert len(rules.RULES) == 30


@pytest.mark.parametrize(
    "expr",
    [
        {"all": []},
        {"any": []},
        {"python": "allow()"},
        "unknown",
        {"workspace_roles": ["boss"]},
        {"max_age_seconds": True},
        {"all": ["strong"], "any": ["strong"]},
        {"some_product": None},
    ],
)
def test_invalid_rule_rejects_whole_bundle(expr):
    doc = json.loads(RAW)
    doc["rules"][-1]["permit"] = expr
    with pytest.raises(ValueError):
        compile_document(doc)


def test_duplicate_or_unsupported_bundle():
    with pytest.raises(ValueError, match="duplicate"):
        rules.load_policy(b'{"schema":1,"schema":1}')
    doc = json.loads(RAW)
    with pytest.raises(ValueError):
        compile_document({**doc, "schema": 2})
    with pytest.raises(ValueError):
        compile_document({**doc, "rules": []})
    with pytest.raises(ValueError):
        compile_document({**doc, "rules": doc["rules"] * 2})


def test_identity_boundaries():
    for actor in (Subject(""), Subject("alex", kind="agent"), Subject("alex", kind="unknown")):
        assert not authz.decide(actor, "gate.decide", WS, {"approvers": ["alex"]})
    assert not authz.decide(ADMIN, "workspace.admin", Resource("workspace", "other"))
    assert not authz.decide(ADMIN, "product.start", Resource("product", "foo", "other"))
    assert not authz.decide(ADMIN, "gate.decide", WS, {"approvers": "alex"})
    assert not authz.decide(Subject("alex", signed_in_at=101), "feature.decide.signin", WS, {"now": 100})


def test_shadow_evidence(monkeypatch):
    monkeypatch.setattr(authz, "recent", [])
    monkeypatch.setattr(authz, "counts", authz.Counter())
    authz.shadow("workspace.admin", ADMIN, WS, {"extra": "private"}, today=False)
    report = authz.report()
    assert report["recent"][0]["policy_id"] == report["policy_id"] == rules.POLICY_ID
    assert "private" not in str(report)


def test_start_by_org_membership_requires_registered_product_and_absent_workspace_role():
    product = Resource("product", "P", "ws")
    facts = {"org": "ACME", "registered": True}
    member = Subject("alex", orgs=("acme",))
    assert authz.decide(member, "product.start", product, facts)
    assert not authz.decide(member, "product.start", product, {"org": "ACME"})
    assert not authz.decide(member, "product.start", product, {**facts, "org": "elsewhere"})
    assert not authz.decide(member, "product.start", Resource("product", "P"), facts)
    for role in ("viewer", "", "unknown"):
        restricted = Subject("alex", roles={"ws": role}, orgs=("acme",))
        assert not authz.decide(restricted, "product.start", product, facts)


def test_denials_explain_the_failed_term_without_subject_data():
    weak = Subject("sensitive", roles={"acme": "admin"})
    assert authz.decide(weak, "workspace.admin", WS).reason == "workspace.admin: requires strong"
    assert authz.decide(Subject("other"), "workspace.admin", WS).reason.endswith("requires workspace_roles")
    reason = authz.decide(weak, "product.start", Resource("product", "P", "ws")).reason
    assert "parent_roles or registered" in reason
    assert "sensitive" not in reason
