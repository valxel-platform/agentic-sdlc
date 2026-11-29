"""One trace id to every store that holds it (trace_links.py), and GET /api/traces/{id}."""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from valxel_sdlc import trace_links as tl
from valxel_sdlc.api.app import create_app
from valxel_sdlc.web.auth import AuthConfig

TID = "4efaaf4d1e8720b39541901950019ee5"
AWS = {"cloud": {"provider": "aws", "region": "us-east-1", "placement": "shared", "workspace": "acme",
                 "accounts": {"dev": "111111111111", "staging": "111111111111", "production": "222222222222"}},
       "data_planes": {"non_production": "acme-nonprod", "production": "acme-prod"},
       "error_tracking": {"provider": "glitchtip", "url": "https://errors.acme.example"}}


def test_xray_form_both_ways_and_ids_from_any_store():
    assert tl.to_xray(TID) == "1-4efaaf4d-1e8720b39541901950019ee5"
    assert tl.from_xray(tl.to_xray(TID)) == TID
    for given in (TID.upper(), tl.to_xray(TID), f"tr-{TID}"):
        assert tl.normalize(given) == TID
    for bad in ("", "abc", "0" * 32, "g" * 32):
        with pytest.raises(ValueError):
            tl.normalize(bad)


def test_links_for_an_aws_product_from_where_it_runs(monkeypatch):
    monkeypatch.setenv("VALXEL_MLFLOW_URL", "https://mlflow.{cluster}.example.com")
    links = {link["name"]: link for link in tl.product_links(tl.load("config"), TID, "FARM", "production", AWS)}
    assert links["Request"]["url"] == ("https://us-east-1.console.aws.amazon.com/cloudwatch/home?region=us-east-1"
                                       "#xray:traces/1-4efaaf4d-1e8720b39541901950019ee5")
    assert f"`trace.id` = '{TID}'" in links["Logs"]["query"]
    assert links["Agent"]["url"] == f"https://mlflow.acme-prod.example.com/#/experiments/1/traces/tr-{TID}"
    assert links["Errors"]["url"] == f"https://errors.acme.example/farm/issues?query=trace_id%3A{TID}"
    # Staging's MLflow is the non-production cluster's.
    staging = {link["name"]: link for link in tl.product_links(tl.load("config"), TID, "FARM", "staging", AWS)}
    assert "acme-nonprod" in staging["Agent"]["url"]


def test_a_link_whose_values_arent_known_is_left_out(monkeypatch):
    monkeypatch.delenv("VALXEL_MLFLOW_URL", raising=False)
    rt = {"cloud": {"provider": "gcp", "accounts": {"production": "acme-farm-p"}}}
    links = {link["name"]: link for link in tl.product_links(tl.load("config"), TID, "FARM", "production", rt)}
    assert set(links) == {"Request", "Logs"}  # no MLflow address, no GlitchTip
    assert links["Request"]["url"] == f"https://console.cloud.google.com/traces/list?project=acme-farm-p&tid={TID}"
    assert tl.product_links(tl.load("config"), TID, "FARM", "production", {}) == []


def test_deployed_image_is_recorded_when_openchoreo_can_say():
    oc = SimpleNamespace(release_image=lambda **kw: {"image": f"ghcr.io/acme/{kw['component']}@sha256:abc"})
    got = tl.deployed_image(oc, {"component": "farm-api"}, {"release": "farm-api-r3"})
    assert got == "ghcr.io/acme/farm-api@sha256:abc"
    assert tl.deployed_image(SimpleNamespace(), {"component": "x"}, {"release": "r"}) == ""
    boom = SimpleNamespace(release_image=lambda **kw: 1 / 0)
    assert tl.deployed_image(boom, {"component": "x"}, {"release": "r"}) == ""


@pytest.fixture
def client(engine, monkeypatch):
    monkeypatch.setenv("VALXEL_MLFLOW_URL", "https://mlflow.{cluster}.example.com")
    monkeypatch.setattr(engine.services, "snapshot",
                        lambda pid: SimpleNamespace(product=SimpleNamespace(runtime=AWS)))
    with TestClient(create_app(engine, auth=AuthConfig(mode="dev", secret="x" * 40), web_dist=None)) as c:
        assert c.post("/api/auth/dev-login", json={"login": "ben"}).status_code == 200
        yield c


def test_the_api_gives_links_and_the_feature_behind_an_image(client, engine, monkeypatch):
    pid = sorted(engine.services.settings.registry)[0]
    image = "ghcr.io/acme/farm-api@sha256:" + "a" * 64
    fid = f"{pid}-F-7"
    monkeypatch.setattr(engine, "_rows", lambda p, kind: [{"feature_id": fid, "title": "Pay by card", "seq": 7}]
                        if p == pid else [])
    monkeypatch.setattr(engine, "_state", lambda f: {"deployments": {"farm-api": {
        "repo": "farm-api", "component": "farm-api", "env": "production", "release": "farm-api-r3",
        "sha": "abc1234", "image": image}}, "release": {"id": f"{pid}-R-2"}} if f == fid else {})
    got = client.get(f"/api/traces/{tl.to_xray(TID)}", params={"product": pid, "version": image}).json()
    assert got["trace_id"] == TID and {link["name"] for link in got["links"]} >= {"Request", "Logs", "Agent", "Errors"}
    assert got["built_by"][0]["feature_id"] == fid and got["built_by"][0]["release"] == f"{pid}-R-2"
    assert got["built_by"][0]["deployments"][0]["sha"] == "abc1234" and "sessions" in got["built_by"][0]
    assert client.get(f"/api/traces/{TID}", params={"product": pid, "version": "other"}).json()["built_by"] == []
    assert client.get("/api/traces/nope", params={"product": pid}).status_code == 400
    assert client.get(f"/api/traces/{TID}", params={"product": "NOPE"}).status_code == 404
