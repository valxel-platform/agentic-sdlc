"""A design isn't limited to the templates: it fits a component to the role whose template does the
job, and when none does, proposes a new kind of component on the nearest one ('(new: <role>)').
The build starts from that template, so the platform's capabilities come with it, and goes beyond."""

from pathlib import Path
from types import MappingProxyType

from valxel_sdlc.agents.context import product_pack
from valxel_sdlc.agents.parse import parse_affected_repos, parse_new_repos
from valxel_sdlc.graph.phase import new_component_instruction
from valxel_sdlc.inception import checks as inception_checks
from valxel_sdlc.inception import formats as inception_formats
from valxel_sdlc.provisioning import check_proposal, effective_standards, load_standards, plan
from valxel_sdlc.repo_roles import ROLES

ROOT = Path(__file__).resolve().parents[1]
STD = load_standards(ROOT / "config" / "repos.yaml")

HLD = """## ADRs
- ADR-SHP-FEAT-3-1: Create acme/shp-scorer: it runs a Python fraud model on the order stream; no template serves models
## New repos
- acme/shp-scorer (new: event-worker as model-scorer): Scores each order for fraud [ADR-SHP-FEAT-3-1]
## Affected repos
- acme/shp-orders-api (provider)
- acme/shp-scorer (new: event-worker as model-scorer)
"""


class Product:
    product_id = "SHP"
    org = "acme"
    data_class = "payments"
    approvers = MappingProxyType({"g5": ("acme/leads",), "security": ("acme/security",)})
    high_risk_paths = ()


def policy():
    return {"org": "acme", "prefix": "shp-", "pattern": STD.naming["pattern"], "max_length": 50,
            "roles": sorted(STD.roles)}


def test_a_new_kind_of_component_is_proposed_on_the_nearest_template():
    [p] = parse_new_repos(HLD)
    assert (p["role"], p["new"], p["adr"]) == ("event-worker", True, "ADR-SHP-FEAT-3-1")
    assert "no template serves models" in p["why"]
    assert [r["role"] for r in parse_affected_repos(HLD)] == ["provider", "event-worker"]
    assert check_proposal(policy(), [p], set()) == []  # proposed, not refused

    built = plan(Product, p, effective_standards(STD, "payments", None))
    assert built["template"] == "valxel-platform/template-event-worker"  # the platform's capabilities come with it
    assert built["new"] is True and "Python fraud model" in built["why"]


def test_a_role_no_template_has_points_at_the_new_form_rather_than_a_dead_end():
    [p] = parse_new_repos("## New repos\n- acme/shp-scorer (model-server): Scores orders [ADR-SHP-FEAT-3-1]\n")
    [finding] = [f for f in check_proposal(policy(), [p], set()) if "model-server" in f]
    assert "(new: <role>)" in finding and "why none fits" in finding


def test_the_coder_builds_beyond_the_template_and_keeps_the_platforms_capabilities():
    said = new_component_instruction({"hld_text": HLD}, {"repo": "acme/shp-scorer", "role": "event-worker"})
    assert "starts from the event-worker template" in said and "the language or a framework included" in said
    for capability in ("audit", "tracing", "error-reports", "flags", "product-events"):
        assert capability in said, capability
    assert ".valxel/capabilities.yaml" in said
    # A repo that fits its template gets no such instruction.
    assert new_component_instruction({"hld_text": HLD}, {"repo": "acme/shp-orders-api", "role": "provider"}) == ""


def test_the_designer_is_told_to_fit_first_and_propose_when_nothing_fits():
    p = type("P", (), {"name": "Shop", "product_id": "SHP", "org": "acme", "data_class": "payments", "repos": [],
                       "repo_prefix": "shp-", "high_risk_paths": []})()
    pack = product_pack(p)
    assert all(role in pack for role in ROLES)  # every role, not a stale list
    assert "(new: <nearest role> as <kind>)" in pack


def test_product_inception_takes_a_new_kind_of_component_with_its_adr():
    arch = """## Components
- scorer (new: event-worker as model-scorer): scores orders for fraud, for G1 [repo: acme/shp-scorer]
## ADRs
- ADR-SHP-1: scorer runs a Python model on the order stream; no template serves models
"""
    [c] = inception_formats.components(arch)
    assert (c["role"], c["new"]) == ("event-worker", True)
    found = inception_checks.architecture(arch, {"org": "acme", "prefix": "shp-"})
    assert not [f for f in found if "template" in f or "new kind" in f]
    no_adr = arch.replace("scorer runs", "the model runs")
    found = inception_checks.architecture(no_adr, {"org": "acme", "prefix": "shp-"})
    assert any("scorer is a new kind of component" in f for f in found)
