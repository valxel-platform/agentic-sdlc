"""Provider API specs reach the repos that call them (api_contracts.py): the tool copies them and a
quick G4 check catches calls to operations a provider doesn't have; CI does the validation."""

import yaml

from valxel_sdlc import api_contracts as ac
from valxel_sdlc.integrations.github import StubGitHub

REPOS = [{"name": "acme/web", "role": "consumer"}, {"name": "acme/api", "role": "provider"},
         {"name": "acme/billing", "role": "provider"}]
HLD = ("## Endpoints\n- acme/web: external; calls api, billing, nowhere\n- acme/api: project; calls none\n"
       "## Flows\n```mermaid\nsequenceDiagram\n  web->>api: GET /api/v1/orders/{id}\n"
       "  web->>billing: POST /api/v1/invoices?draft=true\n  web->>api: DELETE /api/v1/orders/{id}\n```\n")
SPEC = "openapi: 3.0.3\ninfo: {title: api, version: 1.2.0}\npaths:\n  /api/v1/orders/{id}:\n    get: {}\n"


def test_a_repo_calls_the_providers_its_endpoints_line_names():
    assert ac.providers(HLD, "acme/web", REPOS) == ["acme/api", "acme/billing"]  # unknown names ignored
    assert ac.providers(HLD, "acme/api", REPOS) == []


def test_specs_come_from_the_feature_branch_when_the_provider_changes_too():
    gh = StubGitHub()
    gh.files[("acme/api", "main", ac.SPEC)] = SPEC
    gh.files[("acme/api", "feature/F-1", ac.SPEC)] = SPEC + "  /api/v1/orders:\n    post: {}\n"
    gh.files[("acme/billing", "main", ac.SPEC)] = "openapi: 3.0.3\npaths: {}\n"
    files = ac.repo_files(gh, "acme/web", HLD, REPOS, changed={"acme/web", "acme/api"}, branch="feature/F-1")
    assert files["contracts/apis/api.openapi.yaml"].endswith("post: {}\n")  # api changes in this feature
    assert files["contracts/apis/billing.openapi.yaml"] == "openapi: 3.0.3\npaths: {}\n"  # billing doesn't
    lock = yaml.safe_load(files[ac.LOCK])
    assert lock["api"]["ref"] == "feature/F-1" and lock["billing"]["ref"] == "default branch"
    assert len(lock["api"]["sha256"]) == 64


def test_no_spec_no_files():
    assert ac.repo_files(StubGitHub(), "acme/web", HLD, REPOS, changed=set(), branch="b") == {}


def test_sync_writes_only_what_changed():
    gh = StubGitHub()
    gh.files[("acme/api", "main", ac.SPEC)] = SPEC
    first = ac.sync(gh, "acme/web", HLD, REPOS, changed=set(), branch="b", message="m")
    assert first == ["contracts/apis/api.openapi.yaml", ac.LOCK]
    assert ac.sync(gh, "acme/web", HLD, REPOS, changed=set(), branch="b", message="m") == []
    gh.files[("acme/api", "main", ac.SPEC)] = SPEC + "  /x:\n    get: {}\n"
    assert ac.sync(gh, "acme/web", HLD, REPOS, changed=set(), branch="b", message="m") == first


def test_the_design_may_only_call_operations_the_provider_has():
    apis = {"acme/api": {"operations": ["GET /api/v1/orders/{id}"]},
            "acme/billing": {"operations": ["POST /api/v1/invoices"]}}
    found = ac.design_findings(HLD, apis, changing=set())
    assert len(found) == 1 and "DELETE /api/v1/orders/{id} on api" in found[0]  # path params and queries match
    assert ac.design_findings(HLD, apis, changing={"acme/api"}) == []  # api's contract changes in this design
    assert ac.design_findings(HLD, {"acme/api": {"missing": True}}, changing=set()) == []  # no spec: nothing to check


def test_g4_reports_a_call_to_an_operation_the_provider_lacks():
    from valxel_sdlc.knowledge import design_review

    hld = "## Affected repos\n- acme/web: calls the API\n" + HLD
    pack = {"contracts": {"apis": {"acme/api": {"version": "1.2.0", "operations": ["GET /api/v1/orders/{id}"]}}}}
    assert any("DELETE /api/v1/orders/{id}" in f for f in design_review(hld, pack)["findings"])


def test_the_build_writes_the_specs_a_consumer_calls_into_its_branch(engine, monkeypatch):
    from valxel_sdlc.agents import templates

    real = templates._endpoint_lines

    def consumer_calls_provider(repos):
        return [line + "; calls farm-field-api" if "farm-mobile:" in line else line for line in real(repos)]

    monkeypatch.setattr(templates, "_endpoint_lines", consumer_calls_provider)
    gh = engine.services.github
    gh.files[("acme-farm/farm-field-api", "main", ac.SPEC)] = SPEC
    fid = engine.start(product_id="FARM", title="Field notes")["feature_id"]
    v = engine.auto_drive(fid)
    copies = {(r, b) for (r, b, p) in gh.files if p == "contracts/apis/farm-field-api.openapi.yaml"}
    assert copies and all(r == "acme-farm/farm-mobile" for r, _ in copies), v.get("status")
    assert ("acme-farm/farm-mobile", f"feature/{fid}") in copies
    lock = yaml.safe_load(gh.files[("acme-farm/farm-mobile", f"feature/{fid}", ac.LOCK)])
    assert lock["farm-field-api"]["repo"] == "acme-farm/farm-field-api"
    # The provider calls nothing: it gets no copies.
    assert not [k for k in gh.files if k[0] == "acme-farm/farm-field-api" and k[2].startswith(ac.DIR)]
