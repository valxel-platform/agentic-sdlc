"""A product's own templates and services: offered to its own designs and its workspace's, never to
another workspace's (they meet only through what the platform adopts)."""

import pytest

from valxel_sdlc import offerings, patterns, resources
from valxel_sdlc.config import RegistryEntry, RepoPointer
from valxel_sdlc.graph.phase import new_component_instruction

CLINIC = """templates:
  - kind: claims-adjudicator
    base: event-worker
    repo: acme-health/cln-template-adjudicator
    use_for: adjudicating claims against plan rules, with an audit trail of each decision
    not_for: payments
    data_classes: [phi]
services:
  - service: opensearch
    module: acme-health/cln-infra-modules//opensearch
    use_for: full-text search with facets
    data_classes: [general, phi]
    security: KMS at rest, TLS, fine-grained access by pod identity
    audit: OpenSearch audit logs to the platform's log sink
    observability: cluster metrics and slow logs in the platform's dashboards, with alarms
    metrics: callers count their searches and zero results
    cost: dev $60, staging $120, production $410 a month
"""


class Source:
    def __init__(self, files):
        self.files = files

    def resolve(self, org, repo, ref):
        return "head"

    def read(self, org, repo, path, sha, optional=False):
        return self.files.get(f"{org}/{repo}/{path}")


class Services:
    def __init__(self, entries, files):
        self.settings = type("S", (), {"registry": {e.product_id: e for e in entries},
                                       "entry": lambda _, pid: self.settings.registry[pid]})()
        self.governance = type("G", (), {"source": Source(files)})()


def entry(pid, workspace, data_class="phi"):
    return RegistryEntry(product_id=pid, governance=RepoPointer("acme-health", f"{pid.lower()}-governance"),
                         data_class=data_class, workspace=workspace)


SERVICES = Services(
    [entry("CLN", "acme-health"), entry("DNT", "acme-health"), entry("PAY", "acme-health", "payments"),
     entry("OTHER", "globex")],
    {"acme-health/cln-governance/offerings.yaml": CLINIC},
)


def test_a_product_sees_its_workspaces_offerings_never_another_workspaces():
    dental = offerings.available(SERVICES, "DNT")
    assert [t["kind"] for t in dental["templates"]] == ["claims-adjudicator"]
    assert dental["templates"][0]["owner"] == "CLN"
    assert offerings.available(SERVICES, "OTHER") == {"templates": [], "services": []}  # another workspace
    # Same workspace, but the template isn't approved for payments data: only the service shows.
    pay = offerings.available(SERVICES, "PAY")
    assert pay["templates"] == [] and pay["services"] == []  # opensearch: general and phi only
    view = offerings.render(dental, "DNT")
    assert "template 'claims-adjudicator' (CLN, on event-worker)" in view
    assert "'(new: event-worker as claims-adjudicator)'" in view and "new opensearch" in view


def test_an_offering_is_checked_like_the_platforms():
    with pytest.raises(offerings.OfferingsError) as bad:
        offerings.load("templates:\n  - kind: X\n    base: gateway\n    repo: nope\n    data_classes: [secret]\n"
                       "services:\n  - service: redis\n    use_for: cache\n    data_classes: [general]\n")
    said = str(bad.value)
    for problem in ("lowercase words", "isn't a platform role", "<org>/<repo>", "use_for", "data_classes",
                    "'module:'", "security, audit, observability, metrics, cost"):
        assert problem in said, problem
    broken = Services([entry("CLN", "w"), entry("DNT", "w")], {"acme-health/cln-governance/offerings.yaml": "x: ["})
    assert offerings.available(broken, "DNT") == {"templates": [], "services": []}  # another's mistake: skipped


HLD = """## ADRs
- ADR-DNT-FEAT-2-1: Create acme-health/dnt-adjudicator: dental claims need the clinic's adjudication rules engine
## New repos
- acme-health/dnt-adjudicator (new: event-worker as claims-adjudicator): Adjudicates dental claims [ADR-DNT-FEAT-2-1]
## Resources
- claim-search: new opensearch
    writes: dnt-adjudicator; reads: dnt-api
"""


def test_a_design_builds_on_its_workspaces_template_and_module():
    offers = offerings.available(SERVICES, "DNT")
    said = new_component_instruction({"hld_text": HLD, "offerings": offers},
                                     {"repo": "acme-health/dnt-adjudicator", "role": "event-worker"})
    assert "starts from CLN's 'claims-adjudicator' template (acme-health/cln-template-adjudicator" in said
    repos = [{"name": "acme-health/dnt-adjudicator", "role": "event-worker"}, {"name": "acme-health/dnt-api",
                                                                                "role": "provider"}]
    # The offered service brings its guarantees and module: the design needn't repeat them, nor an ADR.
    assert resources.check(HLD, repos, {"aws_catalog": {}, "offerings": offers}) == []
    assert resources.check(HLD, repos, {"aws_catalog": {}})  # without the offering, they're missing
    told = resources.instruction({"hld_text": HLD, "offerings": offers}, {"repo": "acme-health/dnt-adjudicator"})
    assert "CLN's module (acme-health/cln-infra-modules//opensearch)" in told


def design(product, feature, kind):
    return {"id": f"{product}-{feature}", "product_id": product, "feature": feature, "status": "in_design",
            "patterns": [{"kind": kind, "type": "component", "base": "event-worker", "repo": "r"}]}


def test_repeats_in_one_product_become_its_own_offering_across_products_the_platforms():
    from valxel_sdlc.integrations.catalog import InMemoryCatalog

    mine = {"kind": "intake-router", "type": "component", "base": "event-worker", "repo": "r"}
    catalog = InMemoryCatalog()
    for f in ("CLN-FEAT-1", "CLN-FEAT-2", "CLN-FEAT-3"):
        catalog.register(design("CLN", f, "intake-router"))
    [req] = patterns.repeating(catalog, [mine], "CLN")
    assert (req["scope"], req["product_id"]) == ("product", "CLN")
    assert patterns.request(req)["title"] == "Product template: intake-router"
    assert patterns.repeating(catalog, [mine], "CLN", {"intake-router"}) == []  # already offered
    catalog.register(design("DNT", "DNT-FEAT-1", "intake-router"))  # another product adopts it
    [req] = patterns.repeating(catalog, [mine], "DNT", {"intake-router"})
    assert req["scope"] == "platform"
