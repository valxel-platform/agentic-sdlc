"""The products' own metrics in their cloud's store (product_metrics.py): where each cloud's store is,
how the tool signs in, that a query stays with its product, the goal source's `store: platform`, and
the incident triage's HTTP view on Google Cloud and Azure (T-171, T-175)."""

import pytest

from valxel_sdlc import product_metrics as pm
from valxel_sdlc.outcomes import Metric
from valxel_sdlc.outcomes.sources import PrometheusSource

AWS = {"cloud": {"provider": "aws", "region": "us-east-1",
                 "accounts": {"staging": "111111111111", "production": "222222222222"}}}
GCP = {"cloud": {"provider": "gcp", "region": "us-central1",
                 "accounts": {"staging": "acme-cln-np", "production": "acme-cln-p"}}}
AZ_SUB = "1b2c3d4e-0000-4000-8000-000000000001"
AZURE = {"cloud": {"provider": "azure", "region": "eastus", "accounts": {"staging": "s-np", "production": AZ_SUB}}}


class Http:
    def __init__(self, body=None):
        self.calls, self.body = [], body or {"data": {"resultType": "vector",
                                                      "result": [{"value": [0, "42"]}]}}

    def __call__(self, url, params, headers):
        self.calls.append((url, params, headers))
        return self.body


class Gcp:
    def __init__(self):
        self.asked = []

    def token(self, account, job, *, workspace):
        self.asked.append((account, job))
        return "gcp-token"


class Azure:
    def __init__(self):
        self.asked = []

    def token(self, account, job, reach=None, scope=""):
        self.asked.append((account, job, scope))
        return f"az-token{':' + scope if scope else ''}"


def test_aws_reads_through_the_accounts_reader_pinned_to_the_project():
    http = Http()
    store = pm.store_for("CLN", AWS, "prod", http=http)
    store.query("sum(x)", 1000)
    url, params, headers = http.calls[0]
    assert url == "http://metrics-reader-222222222222-us-east-1.grafana.svc/api/v1/query"
    assert params["project"] == "cln" and headers == {}   # the reader signs; the tool holds no AWS key for it
    assert pm.store_for("CLN", AWS, "nonprod").url.startswith("http://metrics-reader-111111111111-")


def test_gcp_reads_managed_prometheus_as_the_projects_agents_account():
    http, gcp = Http(), Gcp()
    store = pm.store_for("CLN", GCP, "prod", gcp=gcp, http=http)
    store.query("sum(x)", 1000)
    url, _, headers = http.calls[0]
    assert url == "https://monitoring.googleapis.com/v1/projects/acme-cln-p/location/global/prometheus/api/v1/query"
    assert headers == {"Authorization": "Bearer gcp-token"} and gcp.asked == [("acme-cln-p", "agents")]


def test_azure_finds_the_planes_workspace_and_reads_it_as_the_agents_identity():
    http, az = Http(), Azure()
    arm_calls = []

    def arm(path, token, api_version):
        arm_calls.append((path, token))
        return {"value": [{"name": "other-prod", "properties": {"metrics": {"prometheusQueryEndpoint": "https://x"}}},
                          {"name": "cln-prod", "properties": {"metrics": {
                              "prometheusQueryEndpoint": "https://cln-prod-abcd.eastus.prometheus.monitor.azure.com"}}}]}

    store = pm.store_for("CLN", AZURE, "prod", azure=az, http=http, arm=arm)
    store.query("sum(x)", 1000)
    assert arm_calls == [(f"/subscriptions/{AZ_SUB}/providers/Microsoft.Monitor/accounts", "az-token")]
    url, _, headers = http.calls[0]
    assert url == "https://cln-prod-abcd.eastus.prometheus.monitor.azure.com/api/v1/query"
    assert headers["Authorization"] == f"Bearer az-token:{pm.AZURE_PROMETHEUS_SCOPE}"
    with pytest.raises(pm.NoStore, match="no Azure Monitor workspace named cln-prod"):
        pm.store_for("CLN", AZURE, "prod", azure=az, arm=lambda *a: {"value": []})


def test_a_goals_own_query_isnt_sent_where_products_share_a_plane():
    shared = {"cloud": {**GCP["cloud"], "placement": "shared", "workspace": "acme"}}
    with pytest.raises(pm.NoStore, match="shares its workspace"):
        pm.store_for("CLN", shared, "prod", own_query=True, gcp=Gcp())
    # The triage's own queries name the project, so they may.
    assert pm.store_for("CLN", shared, "prod", gcp=Gcp()).url.endswith("/prometheus")
    # On AWS the reader pins the project, shared or not.
    assert pm.store_for("CLN", {"cloud": {**AWS["cloud"], "placement": "shared"}}, "prod", own_query=True).params
    with pytest.raises(pm.NoStore, match="doesn't say where"):
        pm.store_for("CLN", {}, "prod")


def test_the_http_view_names_the_project_and_component_in_every_selector():
    http = Http({"data": {"result": [{"values": [[100, "6"], [400, "NaN"], [700, "9"]]}]}})
    red = pm.http_red(pm.Store(url="http://r", http=http), project="cln", component="emr-scheduling",
                      start=0, end=900)
    assert red["requestCount"] == [{"time": 100.0, "value": 6.0}, {"time": 700.0, "value": 9.0}]
    for _, params, _ in http.calls:
        assert 'project="cln",component="emr-scheduling"' in params["query"] and params["step"] == "300s"
    assert any('outcome="SERVER_ERROR"' in p["query"] for _, p, _ in http.calls)
    assert any("histogram_quantile(0.95" in p["query"] for _, p, _ in http.calls)


def test_triage_fills_an_empty_http_view_and_keeps_a_full_one():
    http = Http({"data": {"result": [{"values": [[100, "3"]]}]}})
    observed = {"available": True, "logs": [], "metrics": {"http": {"requestCount": [], "errorCount": []}}}
    got = pm.fill_http(observed, "CLN", GCP, "ns/emr-scheduling", gcp=Gcp(), http=http, now=3600)
    assert got["metrics"]["http"]["requestCount"] == [{"time": 100.0, "value": 3.0}]
    assert "cloud's metrics store" in got["metrics"]["http_source"]
    assert 'component="emr-scheduling"' in http.calls[0][1]["query"]
    full = {"metrics": {"http": {"requestCount": [{"time": 1, "value": 2}]}}}
    assert pm.fill_http(full, "CLN", GCP, "c", gcp=Gcp(), http=Http(), now=3600) is full
    failed = pm.fill_http({"metrics": {}}, "CLN", {}, "c", now=3600)
    assert "no HTTP metrics" in failed["metrics"]["http_note"]


def _metric(query="sum(increase(emr_api_events_total{event=\"checkin_completed\"}[$window]))"):
    return Metric(goal_id="GOAL-1", source="prometheus", query=query, unit="count", direction="up")


def test_a_goal_reads_the_platform_store_for_the_products_plane():
    http = Http()
    src = PrometheusSource(http=http)
    r = src.read({"store": "platform", "runtime": AWS}, _metric(), "2026-11-01T00:00:00Z", "2026-11-02T00:00:00Z",
                 product_id="CLN")
    assert r.status == "ok" and r.value == 42.0
    url, params, _ = http.calls[0]
    assert "metrics-reader-222222222222" in url and params["project"] == "cln" and "[86400s]" in params["query"]
    nonprod = src.read({"store": "platform", "plane": "nonprod", "runtime": AWS}, _metric(), "2026-11-01T00:00:00Z",
                       "2026-11-02T00:00:00Z", product_id="CLN")
    assert nonprod.status == "ok" and "111111111111" in http.calls[1][0]
    shared = {"cloud": {**GCP["cloud"], "placement": "shared", "workspace": "acme"}}
    refused = src.read({"store": "platform", "runtime": shared}, _metric(), "2026-11-01T00:00:00Z",
                       "2026-11-02T00:00:00Z", product_id="CLN")
    assert refused.status == "error" and "shares its workspace" in refused.note
    no_url = src.read({}, _metric(), "2026-11-01T00:00:00Z", "2026-11-02T00:00:00Z", product_id="CLN")
    assert no_url.status == "error" and "store: platform" in no_url.note
