"""The architect's job: the best design for the requirement, across the templates, the platform
catalog and the cloud's other managed services, with its options weighed and costed; every choice
keeping the platform's security, audit, observability and business metrics; and a choice that
keeps repeating built once, as a template, for everyone."""

from valxel_sdlc import patterns, resources
from valxel_sdlc.evaluators.checks import _options
from valxel_sdlc.integrations.catalog import InMemoryCatalog

OPTIONS = """## Options
- Option 1 (recommended): product search on OpenSearch, written by a search worker on the event-worker template
    fit: relevance, facets and typos, as asked; effort: one worker and the index; risk: a new service to run
    cost: dev $60, staging $120, production $410
- Option 2: Postgres full-text search on the search template
    fit: keyword search only, no facets; effort: least, the template does it; risk: relevance falls short
    cost: dev $0, staging $0, production $45 (the shared Postgres)
    why not: the requirement's facets and typo tolerance need a search engine
"""

RESOURCES = """## ADRs
- ADR-SHP-FEAT-7-1: product-search runs on OpenSearch: facets and typo tolerance; the catalog has no search engine
## Resources
- product-search: new opensearch
    writes: shp-search-worker; reads: shp-api
    security: KMS at rest, TLS, fine-grained access by each pod's identity, in the product's VPC
    audit: OpenSearch audit logs to the platform's log sink; every index change from the worker's events
    observability: cluster and index metrics and slow logs into the platform's dashboards, with alarms
    metrics: the worker counts documents_indexed; the API counts search_performed and zero_results
    cost: dev $60, staging $120, production $410 a month
    iam: es:CreateDomain, es:DescribeDomain, es:UpdateDomainConfig, es:DeleteDomain, es:AddTags
"""

REPOS = [{"name": "acme/shp-search-worker", "role": "event-worker"}, {"name": "acme/shp-api", "role": "provider"}]


def test_a_design_weighs_its_options_and_their_costs():
    assert _options(OPTIONS) == []
    assert _options("## Options\n") and "no Options" in _options("")[0]
    two_recommended = OPTIONS.replace("- Option 2:", "- Option 2 (recommended):")
    assert any("the only one" in f for f in _options(two_recommended))
    no_why = OPTIONS.replace("    why not: the requirement's facets and typo tolerance need a search engine\n", "")
    assert any("why not" in f for f in _options(no_why))
    no_cost = OPTIONS.replace("    cost: dev $60, staging $120, production $410\n", "")
    assert any("Option 1: say its cost" in f for f in _options(no_cost))
    # One option is enough when nothing genuinely differs.
    one = OPTIONS.split("- Option 2", maxsplit=1)[0]
    assert _options(one) == []


def test_a_cloud_service_outside_the_catalog_is_chosen_when_it_serves_better():
    assert resources.check(RESOURCES, REPOS, {"aws_catalog": {}}) == []
    [own] = resources.self_provisioned(RESOURCES)
    assert own["type"] == "opensearch" and set(own["guarantees"]) == set(resources.GUARANTEES)
    assert resources.resolved(RESOURCES, {}) == []  # the pipeline provisions nothing for it


def test_it_must_keep_every_guarantee_and_say_who_provisions_it():
    bare = RESOURCES.split("    security:", maxsplit=1)[0]
    [found] = [f for f in resources.check(bare, REPOS, {"aws_catalog": {}}) if "guarantees" in f]
    for g in ("'security:'", "'audit:'", "'observability:'", "'metrics:'", "'cost:'"):
        assert g in found
    two_writers = RESOURCES.replace("reads: shp-api", "writes: shp-api")
    assert any("one component writes it" in f for f in resources.check(two_writers, REPOS, {"aws_catalog": {}}))
    no_adr = RESOURCES.replace("product-search runs on", "search runs on")
    assert any("add an ADR naming it" in f for f in resources.check(no_adr, REPOS, {"aws_catalog": {}}))


def test_it_names_the_actions_its_opentofu_needs_and_never_iam_or_a_wildcard():
    assert resources.self_provisioned(RESOURCES)[0]["iam"][0] == "es:CreateDomain"
    none = RESOURCES.replace("    iam: es:CreateDomain, es:DescribeDomain, es:UpdateDomainConfig, es:DeleteDomain, "
                             "es:AddTags\n", "")
    assert any("which AWS actions its OpenTofu needs" in f for f in resources.check(none, REPOS, {"aws_catalog": {}}))
    for bad in ("es:*", "iam:PassRole", "CreateDomain"):
        wild = RESOURCES.replace("es:AddTags", bad)
        assert any(f"{bad}: name each action" in f for f in resources.check(wild, REPOS, {"aws_catalog": {}})), bad


def test_g4_shows_it_and_the_coder_provisions_it_keeping_the_guarantees():
    summary = resources.summary(RESOURCES, {"types": {}}, ["dev", "staging", "production"], None)
    [row] = summary["self_provisioned"]
    assert row["provisioned_by"] == "shp-search-worker" and "production $410" in row["guarantees"]["cost"]
    writer = resources.instruction({"hld_text": RESOURCES}, {"repo": "acme/shp-search-worker"})
    assert "OpenTofu module in infra/product-search/" in writer and "KMS at rest" in writer
    assert "documents_indexed" in writer
    reader = resources.instruction({"hld_text": RESOURCES}, {"repo": "acme/shp-api"})
    assert "infra/" not in reader and "pod's own cloud identity" in reader


def design(product: str, feature: str, kind: str) -> dict:
    return {"id": f"{product}-{feature}", "product_id": product, "feature": feature, "status": "in_design",
            "patterns": [{"kind": kind, "type": "component", "base": "event-worker", "repo": f"acme/{product}-x"}]}


class Engine:
    def __init__(self):
        from valxel_sdlc.cluster import MemoryCluster

        self.cluster, self.created = MemoryCluster(), []

    def create(self, **kw):
        self.created.append(kw)
        return f"PLAT-FEAT-{len(self.created)}"


def test_a_kind_designed_three_times_becomes_a_template_once(monkeypatch):
    hld = """## ADRs
- ADR-SHP-FEAT-3-1: Create acme/shp-scorer: a Python fraud model on the order stream
## New repos
- acme/shp-scorer (new: event-worker as model-scorer): Scores orders [ADR-SHP-FEAT-3-1]
"""
    [mine] = patterns.of_design(hld)
    assert (mine["kind"], mine["base"]) == ("model-scorer", "event-worker")
    catalog = InMemoryCatalog()
    catalog.register(design("pay", "PAY-FEAT-2", "model-scorer"))
    catalog.register(design("ins", "INS-FEAT-9", "model-scorer"))
    catalog.register(design("shp", "SHP-FEAT-1", "other-kind"))
    assert patterns.repeating(catalog, [mine]) == []  # two so far
    catalog.register({**design("shp", "SHP-FEAT-3", "model-scorer"), "status": "abandoned"})
    assert patterns.repeating(catalog, [mine]) == []  # an abandoned design doesn't count
    catalog.register(design("shp", "SHP-FEAT-4", "model-scorer"))
    [req] = patterns.repeating(catalog, [mine])
    assert len(req["uses"]) == 3

    monkeypatch.setenv("VALXEL_PLATFORM_PRODUCT", "PLAT")
    engine = Engine()
    assert patterns.promote(engine, [req]) == ["PLAT-FEAT-1"]
    assert patterns.promote(engine, [req]) == []  # once
    [filed] = engine.created
    assert filed["product_id"] == "PLAT" and filed["title"] == "Template: model-scorer"
    assert "template-model-scorer" in filed["description"] and "audit" in filed["description"]


def test_a_service_provisioned_three_times_joins_the_catalog(monkeypatch):
    [p] = patterns.of_design(RESOURCES)
    assert (p["kind"], p["type"], p["repo"]) == ("opensearch", "service", "shp-search-worker")
    r = patterns.request({**p, "uses": [{"product_id": "a", "feature": "F", "repo": "x"}]})
    assert r["title"] == "Catalog service: opensearch" and "Crossplane composition" in r["description"]
    monkeypatch.delenv("VALXEL_PLATFORM_PRODUCT", raising=False)
    engine = Engine()
    assert patterns.promote(engine, [{**p, "uses": []}]) == [] and engine.created == []  # no platform product: logged
