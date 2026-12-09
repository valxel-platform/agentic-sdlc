"""The product's file for the platform's telemetry (platform_products.py), rendered by the platform's
own generator: a copy of platform-foundation's scripts/grafana-products.py in tests/fixtures/platform
(refresh it when the generator changes)."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from valxel_sdlc import platform_products as pp
from valxel_sdlc.integrations.github import StubGitHub

INFRA = "acme/platform-foundation"
GENERATOR = (Path(__file__).parent / "fixtures" / "platform" / "grafana-products.py").read_text()
AWS = {"provider": "aws", "region": "us-east-1", "placement": "shared",
       "accounts": {"dev": "111111111111", "staging": "111111111111", "production": "222222222222"}}


def gh_with(files: dict | None = None) -> StubGitHub:
    gh = StubGitHub()
    gh.files[(INFRA, "main", pp.GENERATOR)] = GENERATOR
    for path, text in (files or {}).items():
        gh.files[(INFRA, "main", path)] = text
    return gh


def test_the_file_takes_the_registry_data_class_and_the_runtime_accounts():
    f = pp.product_file("FARM", "general", AWS)
    assert f == {"product": "FARM", "project": "farm", "data_class": "general",
                 "planes": {"nonprod": {"account": "111111111111", "region": "us-east-1"},
                            "prod": {"account": "222222222222", "region": "us-east-1"}}}
    # A workspace's product names its workspace on AWS: Grafana reads as valxel-<it>-grafana-reader there.
    assert pp.product_file("FARM", "general", AWS, "acme")["workspace"] == "acme"
    gcp = pp.product_file("CLN", "phi", {"provider": "gcp",
                                         "accounts": {"staging": "acme-cln-np", "production": "acme-cln-p"}})
    assert gcp["planes"] == {"nonprod": {"project": "acme-cln-np"}, "prod": {"project": "acme-cln-p"}}
    for bad, why in ((("FARM", "", AWS), "no data class"), (("FARM", "general", {"provider": "aws"}), "no accounts"),
                     (("FARM", "general", {**AWS, "provider": "azure"}), "Azure connections aren't set up")):
        with pytest.raises(pp.NotPossible, match=why):
            pp.product_file(*bad)


def test_the_platforms_generator_renders_it_with_the_other_products():
    other = {"product": "SHOP", "project": "shop", "data_class": "payments",
             "planes": {"prod": {"account": "333333333333", "region": "us-east-1"}}}
    gh = gh_with({f"{pp.PRODUCTS_DIR}/SHOP.json": json.dumps(other)})
    files = pp.render(gh, INFRA, pp.product_file("FARM", "general", AWS))
    # Today's generator writes the data classes under mlflow/; one from before wrote them under aws/.
    assert set(files) == {f"{pp.PRODUCTS_DIR}/FARM.json", "gitops/apps/grafana/products.yaml",
                          "gitops/apps/product-telemetry/mlflow/data-classes.yaml"}
    classes = json.loads(files["gitops/apps/product-telemetry/mlflow/data-classes.yaml"].split("\n", 3)[3])
    statements = " ".join(classes[0]["value"]["trace_statements"][0]["statements"])
    assert '"general") where' in statements and '"payments") where' in statements  # both products, one generator
    assert "FARM/Viewer:FARM:Viewer" in files["gitops/apps/grafana/products.yaml"]
    assert "metrics-reader-111111111111-us-east-1" in files["gitops/apps/grafana/products.yaml"]


def test_a_refusal_or_a_missing_generator_is_said():
    with pytest.raises(pp.NotPossible, match=r"no scripts/grafana-products\.py"):
        pp.render(StubGitHub(), INFRA, pp.product_file("FARM", "general", AWS))
    bad = {**pp.product_file("FARM", "general", AWS), "project": "Not_A_Label"}
    with pytest.raises(pp.NotPossible, match=r"refused it: .*OpenChoreo project"):
        pp.render(gh_with(), INFRA, bad)


def test_the_product_gate_opens_one_pull_request_with_it():
    gh = gh_with()
    registry = {"FARM": SimpleNamespace(data_class="general")}
    services = SimpleNamespace(github=gh, settings=SimpleNamespace(registry=registry))
    out = pp.propose(services, product_id="FARM", cloud=AWS, infra_repo=INFRA)
    assert out["data_class"] == "general" and f"{pp.PRODUCTS_DIR}/FARM.json" in out["files"]
    assert gh.files[(INFRA, "valxel/observability-farm", f"{pp.PRODUCTS_DIR}/FARM.json")]
    assert pp.propose(services, product_id="FARM", cloud=AWS, infra_repo="")["skipped"]


SUB_NP, SUB_P = "1b2c3d4e-0000-4000-8000-000000000001", "1b2c3d4e-0000-4000-8000-000000000002"
TENANT, GRAFANA = "00000000-0000-4000-8000-0000000000aa", "00000000-0000-4000-8000-0000000000bb"
AZURE = {"provider": "azure", "region": "eastus2", "accounts": {"staging": SUB_NP, "production": SUB_P}}


def test_an_azure_plane_is_read_by_its_monitor_workspace_as_the_connections_grafana_identity(monkeypatch):
    from valxel_sdlc import product_metrics

    seen = []

    def lookup(subscription, plane, token, arm=None):
        seen.append((subscription, plane, token))
        if plane not in ("farm-nonprod", "farm-prod"):
            raise product_metrics.NoStore(f"no Azure Monitor workspace named {plane}")
        return f"https://{plane}.eastus2.prometheus.monitor.azure.com"

    monkeypatch.setattr(product_metrics, "azure_query_endpoint", lookup)
    svc = SimpleNamespace(connections=SimpleNamespace(azure=SimpleNamespace(
        token=lambda account, job: f"{job}@{account}",
        reach_of=lambda account: {"tenant": TENANT, "grafana_client_id": GRAFANA})))
    f = pp.product_file("FARM", "general", AZURE, azure_plane=pp.azure_plane(svc, "FARM", AZURE))
    assert f["planes"]["prod"] == {"query_endpoint": "https://farm-prod.eastus2.prometheus.monitor.azure.com",
                                   "tenant": TENANT, "client_id": GRAFANA}
    assert ("agents" + "@" + SUB_P) in {t for _, _, t in seen}  # read as valxel-agents, never Grafana
    # The platform's generator takes it as it is: Grafana reads that workspace as that identity.
    files = pp.render(gh_with(), INFRA, f)
    synced = next(d for d in yaml.safe_load_all(files["gitops/apps/grafana/products.yaml"])
                  if d and d["metadata"]["name"] == "grafana-products")
    [farm] = [x for x in json.loads(synced["data"]["products.json"]) if x["product"] == "FARM"]
    assert farm["planes"]["prod"] == f["planes"]["prod"]
    # A subscription connected without Grafana's identity: the endpoint alone (Grafana's own identity).
    svc.connections.azure.reach_of = lambda account: {"tenant": TENANT}
    plain = pp.product_file("FARM", "general", AZURE, azure_plane=pp.azure_plane(svc, "FARM", AZURE))
    assert plain["planes"]["nonprod"] == {"query_endpoint": "https://farm-nonprod.eastus2.prometheus.monitor.azure.com"}
    # Before the planes are built there is no workspace: the file waits, and says why.
    with pytest.raises(pp.NotPossible, match="isn't built yet"):
        pp.product_file("SHOP", "general", AZURE, azure_plane=pp.azure_plane(svc, "SHOP", AZURE))
    assert pp.azure_plane(SimpleNamespace(), "FARM", AZURE) is None


def test_the_g4_dashboard_goes_into_the_file_and_the_generator_takes_it():
    from valxel_sdlc.ops import observability as obs

    plan = obs.choose(obs.recommend(obs.load_catalog(""), {"components": {}},
                                    [{"name": "acme-farm/farm-field-api", "role": "provider"}]), [])
    board = obs.dashboard("FARM", plan, obs.load_catalog(""), native=True)
    f = pp.product_file("FARM", "general", AWS, dashboards=[board])
    assert f["dashboards"] == [board]
    files = pp.render(gh_with(), INFRA, f)  # the platform's generator checks it reads only the product's planes
    assert '  dashboards-FARM.json: |' in files["gitops/apps/grafana/products.yaml"]
    written = json.loads(files["gitops/apps/grafana/products/FARM.json"])
    assert written["dashboards"][0]["uid"] == "valxel-farm-components"


def test_a_file_proposed_for_another_reason_keeps_what_g4_put_there():
    kept = {"dashboards": [{"uid": "valxel-farm-components", "title": "FARM: components", "panels": []}],
            "alerts": [{"alert": "api-fast-burn", "expr": "x", "for": "2m",
                        "labels": {"valxel_product": "FARM", "component": "api"}}]}
    gh = gh_with({"gitops/apps/grafana/products/FARM.json": json.dumps({"product": "FARM", **kept})})
    assert pp.current_g4(gh, INFRA, "FARM") == kept
    assert pp.current_g4(gh_with(), INFRA, "FARM") == {}
    gh.files[(INFRA, "main", "gitops/apps/grafana/products/FARM.json")] = "not json"
    assert pp.current_g4(gh, INFRA, "FARM") == {}


def test_g4s_alert_rules_go_into_the_file_and_the_generator_takes_them():
    from valxel_sdlc.ops import observability as obs

    cat = obs.load_catalog("")
    plan = obs.choose(obs.recommend(cat, {"components": {}},
                                    [{"name": "acme-farm/farm-field-api", "role": "provider"}]), [])
    rules = obs.alert_rules("FARM", plan, cat, {"components": {"acme-farm/farm-field-api": {"max": 6}}})
    f = pp.product_file("FARM", "general", AWS, alerts=rules["groups"][0]["rules"])
    files = pp.render(gh_with(), INFRA, f)  # the platform's generator checks names, labels and durations
    assert "  alerts-FARM.json: |" in files["gitops/apps/grafana/products.yaml"]
    written = json.loads(files["gitops/apps/grafana/products/FARM.json"])["alerts"]
    assert {r["alert"] for r in written} >= {"farm-field-api-fast-burn", "farm-field-api-slow-burn"}
    assert all(r["labels"]["valxel_product"] == "FARM" for r in written)
