"""The product's file for the platform's telemetry (platform_products.py), rendered by the platform's
own generator: a copy of platform-foundation's scripts/grafana-products.py in tests/fixtures/platform
(refresh it when the generator changes)."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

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
                     (("FARM", "general", {**AWS, "provider": "azure"}), "query endpoint")):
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
