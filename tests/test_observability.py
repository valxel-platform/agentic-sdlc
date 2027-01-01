"""Observability plans at G4 (ADR 0013): templates, targets, burn-rate alerts, dashboards."""

import json
import shutil
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from valxel_sdlc.api.app import create_app
from valxel_sdlc.config import load_settings
from valxel_sdlc.engine import FeatureEngine
from valxel_sdlc.ops import observability as obs
from valxel_sdlc.services import build_services
from valxel_sdlc.web.auth import AuthConfig

CAT = obs.load_catalog("")
CAPACITY = {"tier": 2, "components": {"acme-farm/farm-field-api": {"production": {"growth": {"max": 6}}}}}
COMPONENTS = [
    {"name": "acme-farm/farm-field-api", "role": "provider"},
    {"name": "acme-farm/farm-sync-worker", "role": "event-worker"},
    {"name": "acme-farm/farm-sandbox", "role": "code-sandbox"},
    {"name": "acme-farm/farm-mobile", "role": "mobile"},
    {"name": "acme-farm/farm-common", "role": "library"},
]


def recs(product=None, components=COMPONENTS, capacity=CAPACITY, data_class="general"):
    return obs.recommend(CAT, product or {"components": {}}, components, capacity=capacity, data_class=data_class)


def by_repo(rs):
    return {r["repo"]: r for r in rs}


def test_only_components_that_run_code_get_a_plan():
    rs = by_repo(recs())
    assert set(rs) == {"acme-farm/farm-field-api", "acme-farm/farm-sync-worker", "acme-farm/farm-sandbox"}


def test_a_fitting_template_is_reused_with_the_tiers_availability_and_the_kinds_latency():
    api = by_repo(recs())["acme-farm/farm-field-api"]
    assert (api["choice"], api["template"], api["version"]) == ("reuse", "http-service", 2)
    assert api["availability_pct"] == 99.9 and api["latency_ms"] == 500
    worker = by_repo(recs())["acme-farm/farm-sync-worker"]
    assert worker["template"] == "event-worker" and worker["latency_ms"] == 5000


def test_a_role_no_template_fits_gets_a_new_draft():
    sandbox = by_repo(recs())["acme-farm/farm-sandbox"]
    assert sandbox["choice"] == "new" and sandbox["template"] == "code-sandbox-draft"
    assert sandbox["draft_template"]["draft"] is True and sandbox["options"] == []
    assert "No dashboard template in the catalog fits" in sandbox["why"]


def test_an_approved_component_keeps_its_plan():
    product = {"components": {"acme-farm/farm-field-api": {"template": "http-service", "version": 1,
                                                           "availability_pct": 99.95, "latency_ms": 250}}}
    api = by_repo(recs(product))["acme-farm/farm-field-api"]
    assert api["choice"] == "keep" and api["availability_pct"] == 99.95 and api["latency_ms"] == 250
    assert api["version"] == 1  # the version it was approved with, until a G4 moves it


def test_a_budget_approved_between_boundaries_moves_up_to_the_next():
    product = {"components": {"acme-farm/farm-field-api": {"template": "http-service", "version": 1,
                                                           "availability_pct": 99.9, "latency_ms": 300}}}
    assert by_repo(recs(product))["acme-farm/farm-field-api"]["latency_ms"] == 500
    assert [obs.bucket_ms(x) for x in (1, 5, 6, 999, 1000, 60000)] == [5, 5, 10, 1000, 1000, 10000]
    assert [obs.le(x) for x in (5, 500, 1000, 10000)] == ["0.005", "0.5", "1.0", "10.0"]


def test_without_a_capacity_plan_phi_starts_at_tier_two():
    api = by_repo(recs(capacity=None, data_class="phi"))["acme-farm/farm-field-api"]
    assert api["availability_pct"] == 99.9
    assert by_repo(recs(capacity=None))["acme-farm/farm-field-api"]["availability_pct"] == 99.5


def test_burn_rate_alerts_scale_with_the_target_and_capacity_comes_from_the_plan():
    api = by_repo(recs())["acme-farm/farm-field-api"]
    names = [a["name"] for a in api["alerts"]]
    assert names == ["fast-burn", "medium-burn", "slow-burn", "at-capacity"]
    fast = api["alerts"][0]
    # 99.9% leaves 0.1% of requests to fail; 14.4 times that is 1.44%.
    assert fast["error_share_over"] == pytest.approx(0.0144) and fast["severity"] == "critical"
    assert api["alerts"][-1]["replicas_at"] == 6
    # A scheduled job has no request ratio: no burn-rate alerts.
    assert obs.alerts(99.5, "", 0) == []


def test_the_architect_can_change_targets_and_pick_another_fitting_template():
    rs = recs()
    plan = obs.choose(rs, [{"repo": "acme-farm/farm-field-api", "availability_pct": 99.95, "latency_ms": 250}],
                      approver="sunil")
    api = plan["components"]["acme-farm/farm-field-api"]
    assert api == {"role": "provider", "template": "http-service", "version": 2, "availability_pct": 99.95,
                   "latency_ms": 250, "sli": "http", "choice": "changed", "approved_by": "sunil"}
    # Components left alone are approved as proposed.
    assert plan["components"]["acme-farm/farm-sync-worker"]["choice"] == "reuse"
    assert plan["components"]["acme-farm/farm-sandbox"]["draft_template"]["draft"] is True


@pytest.mark.parametrize("choice, says", [
    ({"repo": "acme-farm/other"}, "isn't in this design"),
    ({"repo": "acme-farm/farm-field-api", "template": "scheduled-job"}, "doesn't fit a provider"),
    ({"repo": "acme-farm/farm-field-api", "availability_pct": 100}, "availability must be between"),
    ({"repo": "acme-farm/farm-field-api", "availability_pct": 50}, "availability must be between"),
    ({"repo": "acme-farm/farm-field-api", "latency_ms": 1}, "latency budget is one of"),
    ({"repo": "acme-farm/farm-field-api", "latency_ms": 300}, "latency budget is one of"),
    ({"repo": "acme-farm/farm-field-api", "latency_ms": 60000}, "latency budget is one of"),
])
def test_choices_are_checked(choice, says):
    with pytest.raises(obs.ObservabilityError, match=says):
        obs.choose(recs(), [choice])


def test_a_component_chosen_twice_is_refused():
    with pytest.raises(obs.ObservabilityError, match="chosen twice"):
        obs.choose(recs(), [{"repo": "acme-farm/farm-field-api"}, {"repo": "acme-farm/farm-field-api"}])


def test_the_files_hold_the_plan_the_dashboard_and_the_rules():
    plan = obs.choose(recs(), [])
    out = obs.files("FARM", {"components": {"acme-farm/old-api": {"template": "http-service", "version": 1,
                                                                    "availability_pct": 99.5, "latency_ms": 500}}},
                    plan, CAT, CAPACITY)
    assert list(out) == list(obs.FILES)
    stored = obs.load_product(out["runtime/observability.yaml"])["components"]
    # The feature's components are added; earlier ones stay.
    assert set(stored) == {"acme-farm/old-api", "acme-farm/farm-field-api", "acme-farm/farm-sync-worker",
                           "acme-farm/farm-sandbox"}
    assert "choice" not in stored["acme-farm/farm-field-api"]

    dash = json.loads(out["runtime/observability/dashboard.json"])
    rows = [p["title"] for p in dash["panels"] if p["type"] == "row"]
    assert "farm-field-api (http-service v2)" in rows and "old-api (http-service v1)" in rows
    exprs = [t["expr"] for p in dash["panels"] for t in p.get("targets", [])]
    # The metrics the templates publish, for one component in the environment chosen at the top.
    sel = 'component="farm-field-api", environment="$environment"'
    assert any(f'http_server_requests_seconds_bucket{{{sel}, le="0.5"}}' in e for e in exprs)
    assert any(f'http_server_requests_seconds_count{{{sel}, outcome="SERVER_ERROR"}}' in e for e in exprs)
    assert any('spring_kafka_listener_seconds_count{component="farm-sync-worker", environment="$environment", '
               'error!="none"}' in e for e in exprs)
    assert any("farm_field_api_events_total" in e for e in exprs)
    assert any("worker_dead_lettered_total" in e for e in exprs)
    gone = ("http_server_request_duration", "messaging_process", "kube_", "job=")
    assert not any(n in e for e in exprs for n in gone)
    # Every panel reads the plane chosen at the top: the platform refuses any other data source.
    assert {json.dumps(p["datasource"]) for p in dash["panels"] if p["type"] != "row"} == {'{"uid": "$datasource"}'}
    assert dash["uid"] == "valxel-farm-components"

    rules = yaml.safe_load(out["runtime/observability/alerts.yaml"])["groups"][0]["rules"]
    fast = next(r for r in rules if r["alert"] == "farm-field-api-fast-burn")
    assert fast["labels"] == {"valxel_product": "FARM", "component": "farm-field-api", "severity": "critical",
                              "valxel_alert": "fast-burn"}
    assert "[1h]" in fast["expr"] and "[5m]" in fast["expr"] and "> 0.0144" in fast["expr"]
    # The rules read the collector's per-pod summaries, not every route's series (charged per sample).
    bad = 'valxel_sli_http_requests_seconds_count{component="farm-field-api", outcome="SERVER_ERROR"}'
    assert bad in fast["expr"]
    assert "http_server_requests" not in json.dumps(rules)
    cap = next(r for r in rules if r["alert"] == "farm-field-api-at-capacity")
    pods = 'count(count by (pod) (valxel_sli_http_requests_seconds_count{component="farm-field-api"}))'
    assert cap["expr"] == f"{pods} >= 6"


def test_on_aws_the_share_within_budget_reads_native_histograms():
    plan = obs.choose(recs(), [])
    exprs = [t["expr"] for p in obs.dashboard("FARM", plan, CAT, native=True)["panels"] for t in p.get("targets", [])]
    assert any(e.startswith("(histogram_fraction(0, 0.5, sum(rate(http_server_requests_seconds{") for e in exprs)
    assert not any("_bucket" in e for e in exprs)
    assert obs.native_histograms({"provider": "aws"}) and not obs.native_histograms({"provider": "gcp"})


def test_an_agent_gets_its_runs_and_a_job_gets_no_empty_panels():
    comps = [{"name": "acme-farm/farm-advisor", "role": "agent"}, {"name": "acme-farm/farm-nightly", "role": "job"}]
    plan = obs.choose(recs(components=comps), [])
    dash = obs.dashboard("FARM", plan, CAT)
    titles = [p["title"] for p in dash["panels"]]
    assert "Agent runs per second, by how they ended" in titles and "Review decisions, by decision" in titles
    assert plan["components"]["acme-farm/farm-advisor"]["latency_ms"] == 10000
    job_row = titles.index("farm-nightly (scheduled-job v2)")
    assert job_row == len(titles) - 1 or dash["panels"][job_row + 1]["type"] == "row"  # a row, no panels


@pytest.mark.parametrize("text, says", [
    ("templates: {}", "needs dashboard templates"),
    ("templates: {Bad: {version: 1, roles: [provider]}}", "lower case"),
    ("templates: {api: {version: 0, roles: [provider]}}", "version"),
    ("templates: {api: {version: 1}}", "roles"),
    ("templates: {api: {version: 1, roles: [provider], sli: grpc}}", "sli must be"),
    ("templates: {api: {version: 1, roles: [provider], panels: [nope]}}", "unknown panels"),
])
def test_the_platforms_catalog_is_checked(text, says):
    with pytest.raises(obs.ObservabilityError, match=says):
        obs.load_catalog(text)


def test_a_platform_catalog_replaces_the_defaults():
    cat = obs.load_catalog("version: 2\ntemplates:\n  grpc-api: {version: 3, roles: [provider], sli: http,"
                           " latency_ms: 200, panels: [requests]}\n")
    r = obs.recommend(cat, {"components": {}}, [{"name": "o/api", "role": "provider"}], capacity=CAPACITY)[0]
    assert (r["template"], r["version"], r["latency_ms"]) == ("grpc-api", 3, 200)


# -- through the pipeline: G4 proposes, the architect chooses, a pull request records it, G6 shows it


EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "governance"


@pytest.fixture
def engine(tmp_path):
    root = tmp_path / "governance"
    shutil.copytree(EXAMPLES, root)
    s = load_settings(mode="stub", database_url="", artifact_dir=tmp_path / "artifacts",
                      governance_source="local", governance_root=root)
    return FeatureEngine(build_services(s), InMemorySaver())


def _drive(engine, decisions=None):
    seen = {}
    real = engine.decide

    def capture(fid, iid, decision):
        for p in engine.pending(fid):
            if p.get("interrupt_id") == iid and p.get("gate") in ("g4", "g6"):
                seen[p["gate"]] = p
        return real(fid, iid, decision)

    engine.decide = capture
    fid = engine.start(product_id="FARM", title="Field log", description="Keep each field's latest state")["feature_id"]
    v = engine.auto_drive(fid, decisions=decisions)
    return fid, v, seen


def test_g4_proposes_a_plan_and_approving_records_it_in_a_pull_request(engine):
    fid, v, seen = _drive(engine)
    assert v["status"] == "done"
    recs_ = seen["g4"]["observability"]
    assert recs_ and all(r["choice"] in ("keep", "reuse", "new") for r in recs_)
    api = next(r for r in recs_ if r["role"] == "provider")
    assert api["template"] == "http-service" and api["alerts"][0]["name"] == "fast-burn"

    state = engine._state(fid)
    plan = state["observability_plan"]["components"]
    assert set(plan) == {r["repo"] for r in recs_}
    pr = state["observability_pr"]
    gh = engine.services.github
    opened = next(p for p in gh.prs.values() if p["url"] == pr)
    assert opened["title"] == f"{fid}: observability" and set(opened["files"]) == set(obs.FILES)
    stored = next(c for (repo, branch, path), c in gh.files.items() if path == "runtime/observability.yaml")
    assert api["repo"] in obs.load_product(stored)["components"]
    assert "runs the rules on production" in opened["body"]
    # The dashboard goes to the product's Grafana through its file for the platform; with no platform
    # repo set here, G4 says why it didn't.
    said = [e for e in state["events"] if "observability_dashboard" in json.dumps(e)]
    assert said and "VALXEL_INFRA_REPO" in json.dumps(said[-1])

    # G6 shows the plan beside the evidence.
    ev = seen["g6"]["observability_evidence"]
    assert ev["pr"] == pr and {c["repo"] for c in ev["components"]} == set(plan)


def test_the_architects_change_is_what_gets_approved(engine):
    real = engine.decide
    chosen = {}

    def architect(fid, iid, decision):
        for p in engine.pending(fid):
            if p.get("interrupt_id") == iid and p.get("gate") == "g4":
                api = next(r for r in p["observability"] if r["role"] == "provider")
                chosen["repo"] = api["repo"]
                decision = {**decision, "observability": [{"repo": api["repo"], "availability_pct": 99.95,
                                                           "latency_ms": 250}]}
        return real(fid, iid, decision)

    engine.decide = architect
    fid = engine.start(product_id="FARM", title="Field log", description="Keep each field's latest state")["feature_id"]
    assert engine.auto_drive(fid)["status"] == "done"
    state = engine._state(fid)
    p = state["observability_plan"]["components"][chosen["repo"]]
    assert (p["availability_pct"], p["latency_ms"], p["choice"]) == (99.95, 250, "changed")
    said = next(e for e in state["events"] if e.get("node") == "g4" and e.get("kind") == "observability_plan")
    assert "(changed), 99.95%, 250 ms" in said["detail"]


# -- the decision API checks the architect's choice before the pipeline sees it


FARM_TEAMS = ["acme-farm/product-owners", "acme-farm/design", "acme-farm/architects", "acme-farm/tech-leads",
              "acme-farm/release-managers"]


def _at_g4(engine):
    fid = engine.start(product_id="FARM", title="Field log", description="Keep each field's latest state")["feature_id"]
    for _ in range(20):
        pending = [p for p in engine.pending(fid) if p["type"] != "external"]
        g4 = next((p for p in pending if p.get("gate") == "g4"), None)
        if g4:
            return fid, g4
        p = pending[0]
        engine.decide(fid, p["interrupt_id"], {"decision": "approve" if p["type"] == "gate" else "resolved",
                                              "approver": "someone"})
    raise AssertionError("never reached G4")


def test_the_api_takes_only_valid_choices_and_only_at_g4(engine):
    fid, g4 = _at_g4(engine)
    api_repo = next(r["repo"] for r in g4["observability"] if r["role"] == "provider")
    app = create_app(engine, auth=AuthConfig(mode="dev", secret="x" * 40), web_dist=None)
    with TestClient(app) as client:
        assert client.post("/api/auth/dev-login", json={"login": "ana", "teams": FARM_TEAMS,
                                                        "orgs": ["acme-farm"]}).status_code == 200
        url = f"/api/features/{fid}/decisions/{g4['interrupt_id']}"
        bad = client.post(url, json={"decision": "approve",
                                     "observability": [{"repo": api_repo, "template": "scheduled-job"}]})
        assert bad.status_code == 422 and "doesn't fit a provider" in bad.json()["detail"]
        unknown = client.post(url, json={"decision": "approve", "observability": [{"repo": "acme-farm/nope"}]})
        assert unknown.status_code == 422
        out_of_range = client.post(url, json={"decision": "approve",
                                              "observability": [{"repo": api_repo, "availability_pct": 100}]})
        assert out_of_range.status_code == 422  # the model's own bounds
        ok = client.post(url, json={"decision": "approve",
                                    "observability": [{"repo": api_repo, "latency_ms": 250}]})
        assert ok.status_code == 202, ok.text


def test_other_gates_refuse_observability_choices(engine):
    fid = engine.start(product_id="FARM", title="Field log", description="Keep each field's latest state")["feature_id"]
    [g1] = [p for p in engine.pending(fid) if p.get("gate") == "g1"]
    app = create_app(engine, auth=AuthConfig(mode="dev", secret="x" * 40), web_dist=None)
    with TestClient(app) as client:
        client.post("/api/auth/dev-login", json={"login": "ana", "teams": FARM_TEAMS, "orgs": ["acme-farm"]})
        r = client.post(f"/api/features/{fid}/decisions/{g1['interrupt_id']}",
                        json={"decision": "approve", "observability": [{"repo": "acme-farm/farm-field-api"}]})
        assert r.status_code == 422 and "Only G4" in r.json()["detail"]


def test_g6_says_which_components_staging_saw_no_traffic_for(engine):
    oc = engine.services.openchoreo
    oc.observations = {("farm-field-api", "staging"): {"available": True, "logs": [],
                                                       "metrics": {"http": {"requests": []}}}}
    _, _, seen = _drive(engine)
    ev = seen["g6"]["observability_evidence"]
    api = next(c for c in ev["components"] if c["repo"].endswith("/farm-field-api"))
    assert api["staging"] == "none" and api["repo"] in ev["missing_data"]



def _ago(seconds: float) -> str:
    from datetime import UTC, datetime, timedelta

    return (datetime.now(UTC) - timedelta(seconds=seconds)).isoformat()


def _worker_plan(deployed_at: str | None = None, **extra) -> dict:
    deployed_at = _ago(3 * 3600) if deployed_at is None else deployed_at
    p = {"role": "event-worker", "template": "event-worker", "version": 2, "availability_pct": 99.9,
         "latency_ms": 5000, "choice": "proposed", **extra}
    repo = "acme-farm/farm-readings-worker"
    dep = {repo: {"repo": repo, "env": "staging", "deployed_at": deployed_at}} if deployed_at else {}
    return {"product_id": "FARM", "observability_plan": {"components": {repo: p}}, "deployments": dep}


class _Lane:
    def __init__(self):
        self.runtime = {"openchoreo_project": "farm", "components": {}}


class _Store:
    """Staging's metrics store: what an instant query answers, by the environment the query names."""

    def __init__(self, by_env=None, body=None):
        self.by_env, self.body, self.queries = by_env or {}, body, []

    def query(self, q, at):
        self.queries.append(q)
        if self.body is not None:
            return self.body
        env = q.split('environment="', 1)[1].split('"', 1)[0] if 'environment="' in q else ""
        value = self.by_env.get(env)
        result = [] if value is None else [{"metric": {}, "value": [at, value]}]
        return {"status": "success", "data": {"resultType": "vector", "result": result}}


class _NoHttp:
    """OpenChoreo's observer: a Kafka worker must never be judged by its HTTP view."""

    def observe(self, **kw):
        raise AssertionError("a messaging component was checked for HTTP traffic")


def _g6(monkeypatch, store, plan):
    from types import SimpleNamespace

    import valxel_sdlc.product_metrics as pm

    monkeypatch.setattr(pm, "store_for", lambda product_id, rt, plane, **kw: store if plane == "nonprod" else None)
    ev = obs.evidence(SimpleNamespace(openchoreo=_NoHttp(), workspaces=None), plan, _Lane())
    [row] = ev["components"]
    return row["staging"], ev["missing_data"]


@pytest.mark.parametrize("plan", [_worker_plan(sli="messaging"), _worker_plan()], ids=["sli", "plan-before-sli"])
@pytest.mark.parametrize("value, staging", [("3", "data"), ("0", "none"), (None, "none")])
def test_g6_judges_a_kafka_worker_by_its_listener_not_http(monkeypatch, plan, value, staging):
    """OBS-03: an event worker's 5 s latency budget made G6 look for HTTP traffic, so every Kafka
    worker showed "no staging data". Its listener series in staging's store decides now."""
    store = _Store({"staging": value})
    got, missing = _g6(monkeypatch, store, plan)
    assert got == staging and (missing == ["acme-farm/farm-readings-worker"]) == (staging == "none")
    sel = 'project="farm",environment="staging",component="farm-readings-worker"'
    assert f"spring_kafka_listener_seconds_count{{{sel}}}" in store.queries[0]


def test_dev_traffic_alone_does_not_satisfy_g6(monkeypatch):
    """Dev, staging and change sets share the nonprod plane: only staging's series counts."""
    assert _g6(monkeypatch, _Store({"dev": "40", "staging": None}), _worker_plan(sli="messaging"))[0] == "none"


def test_one_record_anywhere_since_rollout_counts(monkeypatch):
    """The counter's increase over the whole window since rollout, not rates sampled hourly: a single
    canary consumed between two evaluation points still shows. Traffic before the rollout doesn't."""
    store = _Store({"staging": "1"})
    assert _g6(monkeypatch, store, _worker_plan(deployed_at=_ago(3 * 3600), sli="messaging"))[0] == "data"
    window = int(store.queries[0].split("[", 1)[1].split("s]", 1)[0])
    assert store.queries[0].startswith("sum(increase(") and 3 * 3600 - 60 <= window <= 3 * 3600 + 60


@pytest.mark.parametrize("body", [
    {"status": "success", "data": {"resultType": "vector", "result": [{"value": [0, "NaN"]}]}},
    {"status": "success", "data": {"resultType": "vector", "result": [{"value": [0, "lots"]}]}},
    {"status": "success", "data": {"resultType": "vector", "result": [{"value": []}]}},
    {"status": "error", "error": "bad_data"},
    {"status": "success", "data": {}},
    {"status": "success", "data": ["bad"]},
    {"status": "success", "data": "bad"},
    ["bad"],
    "bad",
], ids=["nan-only", "not-a-number", "no-sample", "store-error", "no-result", "data-list", "data-string",
        "body-list", "body-string"])
def test_unreadable_answers_are_unknown_not_none(monkeypatch, body):
    got, missing = _g6(monkeypatch, _Store(body=body), _worker_plan(sli="messaging"))
    assert got == "unknown" and missing == []


class _NotQueried(_Store):
    def query(self, q, at):
        raise AssertionError("G6 queried the store without a trustworthy post-rollout window")


@pytest.mark.parametrize("deployed_at", [_ago(60), _ago(-3600), "", "not a time"],
                         ids=["rolled-60s-ago", "future", "missing", "unreadable"])
def test_g6_is_unknown_without_enough_post_rollout_history(monkeypatch, deployed_at):
    """Astra (OBS-03, second review): a 300 s floor let a rollout 60 s ago query 300 s, so the old
    revision's traffic at T-120 s could pass. Only post-rollout history counts, and too little of it,
    or no trustworthy rollout time, is unknown, never data or none."""
    plan = _worker_plan(deployed_at=deployed_at, sli="messaging")
    if not deployed_at:
        plan["deployments"] = {}
    assert _g6(monkeypatch, _NotQueried({"staging": "1"}), plan) == ("unknown", [])


def test_g6_says_unknown_not_none_when_staging_metrics_cant_be_read(monkeypatch):
    from types import SimpleNamespace

    import valxel_sdlc.product_metrics as pm

    def no_store(*a, **kw):
        raise pm.NoStore("FARM's runtime.cloud doesn't say where its nonprod plane is")

    monkeypatch.setattr(pm, "store_for", no_store)
    ev = obs.evidence(SimpleNamespace(openchoreo=_NoHttp(), workspaces=None), _worker_plan(sli="messaging"), _Lane())
    assert ev["components"][0]["staging"] == "unknown" and ev["missing_data"] == []


def test_an_approved_plan_records_each_components_sli():
    recs = obs.recommend(obs.DEFAULT_CATALOG, {}, [{"name": "acme-farm/farm-readings-worker", "role": "event-worker"},
                                                   {"name": "acme-farm/farm-field-api", "role": "provider"}])
    plan = obs.choose(recs, None, approver="ana")
    assert {r.split("/")[1]: p["sli"] for r, p in plan["components"].items()} == {
        "farm-readings-worker": "messaging", "farm-field-api": "http"}

def test_the_example_catalog_is_the_built_in_default():
    text = (EXAMPLES / "valxel-platform/sdlc-governance/platform/observability.yaml").read_text()
    assert obs.load_catalog(text)["templates"] == obs.DEFAULT_CATALOG["templates"]


def test_slow_rules_run_less_often_and_hold_for_whole_intervals():
    plan = obs.choose(recs(), [])
    rules = obs.alert_rules("FARM", plan, CAT, CAPACITY)["groups"][0]["rules"]
    by = {r["alert"].rsplit("-", 2)[-2] + "-" + r["alert"].rsplit("-", 2)[-1]: r for r in rules
          if r["alert"].startswith("farm-field-api-")}
    assert (by["fast-burn"]["every"], by["medium-burn"]["every"], by["slow-burn"]["every"]) == ("1m", "5m", "30m")
    assert (by["fast-burn"]["for"], by["slow-burn"]["for"], by["at-capacity"]["every"]) == ("2m", "1h", "1m")
    # A tuned confirmation time that isn't a whole number of the interval rounds up to one.
    assert obs._pending("40m", "30m") == "1h" and obs._pending("7m", "5m") == "10m" and obs._pending("2m", "1m") == "2m"
    worker = next(r for r in rules if r["alert"] == "farm-sync-worker-fast-burn")
    assert 'valxel_sli_events_seconds_count{component="farm-sync-worker", error!="none"}' in worker["expr"]


def test_a_platforms_own_queries_are_used_as_they_are_for_alerts():
    own = {"total": "sum(rate(my_total{{{sel}}}[{window}]))", "bad": "sum(rate(my_bad{{{sel}}}[{window}]))",
           "fast": "sum(rate(my_fast{{{sel}}}[{window}]))"}
    cat = {"version": 1, "templates": {**CAT["templates"],
                                       "http-service": {**CAT["templates"]["http-service"], "queries": own}}}
    api = [{"name": "acme-farm/farm-field-api", "role": "provider"}]
    plan = obs.choose(obs.recommend(cat, {"components": {}}, api), [])
    [fast] = [r for r in obs.alert_rules("FARM", plan, cat)["groups"][0]["rules"] if r["alert"].endswith("fast-burn")]
    assert 'my_bad{component="farm-field-api"}[1h]' in fast["expr"] and "valxel_sli" not in fast["expr"]


def test_g4_records_a_low_volume_components_production_check_and_traffic_floor():
    plan = obs.choose(recs(), [{"repo": "acme-farm/farm-field-api", "smoke_url": "https://field.acme.example/health/read",
                                "traffic_floor": 0.1}])
    p = plan["components"]["acme-farm/farm-field-api"]
    assert p["smoke_url"] == "https://field.acme.example/health/read" and p["traffic_floor"] == 0.1
    assert "smoke_url" not in plan["components"]["acme-farm/farm-sync-worker"]
    for bad in ("http://field.acme.example/x", "https://u:p@field.acme.example/x", "https://field.acme.example/x?a=1",
                "https://field.acme.example/x#f", "https:///x", "not a url"):
        with pytest.raises(obs.ObservabilityError, match="https URL"):
            obs.choose(recs(), [{"repo": "acme-farm/farm-field-api", "smoke_url": bad}])
    for floor in (0, 1, 1.5, -0.1):
        with pytest.raises(obs.ObservabilityError, match="between 0 and 1"):
            obs.choose(recs(), [{"repo": "acme-farm/farm-field-api", "traffic_floor": floor}])
    with pytest.raises(obs.ObservabilityError, match="HTTP component"):
        obs.choose(recs(), [{"repo": "acme-farm/farm-sync-worker", "traffic_floor": 0.1}])

    rules = obs.alert_rules("FARM", plan, CAT)["groups"][0]["rules"]
    (floor,) = [r for r in rules if r["labels"]["valxel_alert"] == "traffic-floor"]
    assert floor["for"] == "30m" and floor["labels"]["severity"] == "warning"
    # Only against a valid baseline: the week-ago hour had at least 100 requests.
    assert " < 0.1) and (" in floor["expr"] and "offset 1w)) >= 100)" in floor["expr"]
    assert 'valxel_sli_http_requests_seconds_count{component="farm-field-api"}[1h]' in floor["expr"]
    # The approved route is in the product's plan, where the platform's production check reads it.
    stored = obs.load_product(obs.files("FARM", {}, plan, CAT)["runtime/observability.yaml"])["components"]
    assert stored["acme-farm/farm-field-api"]["smoke_url"] == "https://field.acme.example/health/read"
