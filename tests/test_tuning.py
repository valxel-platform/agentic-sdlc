"""Tuning targets and alerts from production (ADR 0013, the loop)."""

import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from langgraph.checkpoint.memory import InMemorySaver

from valxel_sdlc.config import load_settings
from valxel_sdlc.engine import FeatureEngine
from valxel_sdlc.ops import incident as incident_mod
from valxel_sdlc.ops import observability as obs
from valxel_sdlc.ops import tuning
from valxel_sdlc.ops.signals import from_alertmanager
from valxel_sdlc.services import build_services

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "governance"

API = "acme-farm/farm-field-api"
PLAN = {"components": {API: {"role": "provider", "template": "http-service", "version": 1,
                             "availability_pct": 99.9, "latency_ms": 500}}}


def prom(component, alert, status="firing"):
    return {"source": "prometheus", "component": component, "status": status,
            "labels": {"alertname": f"{component}-{alert}", "valxel_alert": alert, "component": component}}


def hourly(n_hours=24 * 28, requests=100, errors=0.0, p95=300.0, start_month="2026-10"):
    """n hours of series as OpenChoreo's observer returns them."""
    req, bad, lat = [], [], []
    for i in range(n_hours):
        month = start_month if i < n_hours // 2 else "2026-11"
        ts = f"{month}-01T{i % 24:02d}:00:00Z"
        req.append({"timestamp": ts, "value": requests})
        bad.append({"timestamp": ts, "value": errors})
        lat.append({"timestamp": ts, "value": p95})
    return {"requestCount": req, "unsuccessfulRequestCount": bad, "latencyPercentile95th": lat}


def measured(**kw):
    return {API: tuning.summarize(hourly(**kw))}


def verdicts(kind, n, alert="fast-burn"):
    return [{"component": "farm-field-api", "alert": "" if kind == "missed" else alert, "verdict": kind,
             "incident_id": f"FARM-INC-{i}"} for i in range(1, n + 1)]


# -- the postmortem's question

def test_the_postmortem_asks_about_each_slo_alert_and_each_silent_component():
    plan = {"components": {API: {}, "acme-farm/farm-sync-worker": {}}}
    signals = [prom("farm-field-api", "fast-burn"), prom("farm-field-api", "fast-burn", "resolved"),
               {"source": "sentry", "component": "farm-sync-worker", "labels": {}},
               {"source": "openchoreo", "component": "farm-field-api",
                "labels": {"alertname": "farm-field-api-memory"}}]
    rv = tuning.review(signals, plan)
    assert rv == {"fired": [{"component": "farm-field-api", "alert": "fast-burn"}], "unalerted": ["farm-sync-worker"]}
    assert tuning.review([], plan) is None


def test_verdicts_are_checked_against_the_question():
    rv = {"fired": [{"component": "farm-field-api", "alert": "fast-burn"}], "unalerted": ["farm-sync-worker"]}
    ok = tuning.check_verdicts(rv, [{"component": "farm-field-api", "alert": "fast-burn", "verdict": "noise"},
                                    {"component": "farm-sync-worker", "verdict": "missed"}])
    assert [v["verdict"] for v in ok] == ["noise", "missed"]
    for bad, says in [
        ({"component": "farm-field-api", "alert": "slow-burn", "verdict": "useful"}, "didn't fire"),
        ({"component": "farm-field-api", "verdict": "missed"}, "raised no alert"),
        ({"component": "farm-field-api", "alert": "fast-burn", "verdict": "maybe"}, "is one of"),
    ]:
        with pytest.raises(tuning.TuningError, match=says):
            tuning.check_verdicts(rv, [bad])
    with pytest.raises(tuning.TuningError, match="asks nothing"):
        tuning.check_verdicts(None, [{"component": "x", "verdict": "missed"}])


# -- what production did

def test_summarize_reads_the_observers_series():
    m = tuning.summarize(hourly(requests=100, errors=0.2, p95=120))
    assert m["hours"] == 672 and m["requests"] == 67200
    assert m["availability_pct"] == pytest.approx(99.8)
    assert m["p95_ms"] == 120 and set(m["monthly"]) == {"2026-10", "2026-11"}
    secs = tuning.summarize({"requestCount": [{"timestamp": "2026-11-01T00", "value": 10}],
                             "latencyP95Seconds": [{"timestamp": "2026-11-01T00", "value": 0.25}]})
    assert secs["p95_ms"] == 250


# -- the rules

def test_noise_with_a_target_stricter_than_it_runs_loosens_the_target():
    [c] = tuning.propose(PLAN, measured(errors=0.15), verdicts("noise", 3))
    assert (c["field"], c["from"], c["to"]) == ("availability_pct", 99.9, 99.5)
    assert c["evidence"] == ["FARM-INC-1", "FARM-INC-2", "FARM-INC-3"]


def test_noise_while_the_target_holds_confirms_the_alert_for_longer():
    changes = tuning.propose(PLAN, measured(errors=0.01), verdicts("noise", 3, alert="medium-burn"))
    c = next(x for x in changes if x["field"].startswith("alert_for"))
    assert (c["field"], c["from"], c["to"]) == ("alert_for.medium-burn", "15m", "30m")


def test_two_months_over_budget_proposes_relaxing_or_reliability_work():
    [c] = tuning.propose(PLAN, measured(errors=0.3), [], months=["2026-10", "2026-11"])
    assert (c["field"], c["to"]) == ("availability_pct", 99.5)
    assert "plan reliability work" in c["why"]


def test_a_missed_incident_tightens_the_target_when_it_runs_better():
    [c] = tuning.propose(PLAN, measured(errors=0.04), verdicts("missed", 1))
    assert (c["field"], c["from"], c["to"]) == ("availability_pct", 99.9, 99.95)


def test_a_missed_incident_tightens_latency_when_availability_is_already_close():
    changes = tuning.propose(PLAN, measured(errors=0.08, p95=120), verdicts("missed", 1))
    c = next(x for x in changes if x["field"] == "latency_ms")
    assert (c["from"], c["to"]) == (500, 250)  # 1.5 times 120 ms, up to the next bucket boundary


def test_far_better_than_target_tightens_one_step():
    plan = {"components": {API: {**PLAN["components"][API], "availability_pct": 99.5}}}
    changes = tuning.propose(plan, measured(errors=0.0, p95=300), [])
    assert [(c["field"], c["to"]) for c in changes] == [("availability_pct", 99.9)]


def test_latency_budgets_follow_what_it_really_does():
    slow = tuning.propose(PLAN, measured(errors=0.05, p95=700), [])
    assert [(c["field"], c["to"]) for c in slow] == [("latency_ms", 1000)]  # 840 ms, up to a boundary
    fast = tuning.propose(PLAN, measured(errors=0.05, p95=90), [])
    assert [(c["field"], c["to"]) for c in fast] == [("latency_ms", 250)]  # 180 ms, up to a boundary


def test_nothing_moves_on_too_little_data():
    assert tuning.propose(PLAN, measured(n_hours=24 * 7, errors=0.0, p95=90), []) == []
    assert tuning.propose(PLAN, measured(requests=1, errors=0.0, p95=90), []) == []


def test_apply_makes_the_changes():
    changes = [{"repo": API, "field": "availability_pct", "to": 99.5},
               {"repo": API, "field": "alert_for.fast-burn", "to": "4m"}]
    out = tuning.apply(PLAN, changes)
    assert out["components"][API]["availability_pct"] == 99.5
    assert out["components"][API]["alert_for"] == {"fast-burn": "4m"}
    assert PLAN["components"][API]["availability_pct"] == 99.9  # the input is left as it was


# -- the catalog

CAT = {"templates": {"http-service": {"version": 2, "latency_ms": 500}}}


def comp(latency, template="http-service"):
    return {"template": template, "version": 2, "availability_pct": 99.9, "latency_ms": latency}


def test_a_default_moved_the_same_way_across_products_becomes_a_new_version():
    plans = {"CLN": {"components": {"a/one": comp(250), "a/two": comp(100)}},
             "FARM": {"components": {"b/one": comp(250), "b/two": comp(500)}}}
    [c] = tuning.catalog_changes(CAT, plans)
    assert (c["template"], c["field"], c["from"], c["to"], c["version"]) == ("http-service", "latency_ms", 500, 250, 3)
    assert c["products"] == ["CLN", "FARM"]
    # One product doing it alone isn't a pattern.
    assert tuning.catalog_changes(CAT, {"CLN": plans["CLN"] | {"components": {
        **plans["CLN"]["components"], "a/three": comp(250)}}}) == []


def test_a_draft_in_production_is_proposed_for_the_catalog():
    draft = {"version": 1, "title": "code-sandbox (draft)", "roles": ["code-sandbox"], "sli": "http",
             "latency_ms": 500, "panels": ["requests"], "draft": True}
    plans = {"FARM": {"components": {"b/sandbox": {**comp(500, "code-sandbox-draft"), "draft_template": draft}}}}
    assert tuning.catalog_changes(CAT, plans, live=set()) == []
    [c] = tuning.catalog_changes(CAT, plans, live={"b/sandbox"})
    assert c["template"] == "code-sandbox" and c["field"] == "new"
    assert c["to"]["title"] == "code-sandbox" and "draft" not in c["to"]


# -- through the incident flow and the monthly review

@pytest.fixture
def gov_root(tmp_path):
    from conftest import one_sender_is_enough

    root = tmp_path / "governance"
    shutil.copytree(EXAMPLES, root)
    return one_sender_is_enough(root)


def make(tmp_path, gov_root):
    s = load_settings(mode="stub", database_url="", artifact_dir=tmp_path / "a",
                      governance_source="local", governance_root=gov_root)
    svc = build_services(s)
    return FeatureEngine(svc, InMemorySaver()), svc


def later(monkeypatch, minutes):
    from datetime import timedelta

    monkeypatch.setattr(incident_mod, "_clock", lambda: datetime.now(UTC) + timedelta(minutes=minutes))


def slo_alert(status="firing", component="cln-intake-api", name="fast-burn"):
    return {"alerts": [{"status": status, "fingerprint": f"slo-{name}", "startsAt": "2026-11-03T21:00:00Z",
                        "labels": {"alertname": f"{component}-{name}", "valxel_alert": name, "severity": "critical",
                                   "component": component, "valxel_product": "CLN"},
                        "annotations": {"summary": f"{component}: fast burn"}}]}


def test_the_postmortem_asks_about_the_alert_and_keeps_the_answer(tmp_path, gov_root, monkeypatch):
    eng, _ = make(tmp_path, gov_root)
    assert eng.auto_drive(eng.create(product_id="CLN", title="Consent capture at intake"))["status"] == "done"
    [iid] = eng.ingest(from_alertmanager(slo_alert()))
    eng.ingest(from_alertmanager(slo_alert(status="resolved")))
    later(monkeypatch, 11)
    eng.poke_now(iid)
    pm = next(p for p in eng.pending(iid) if p.get("gate") == "postmortem")
    assert pm["alert_review"]["fired"] == [{"component": "cln-intake-api", "alert": "fast-burn"}]
    eng.decide(iid, pm["interrupt_id"], {"decision": "approve", "approver": "oncall-1", "alert_verdicts": [
        {"component": "cln-intake-api", "alert": "fast-burn", "verdict": "noise"}]})
    [v] = eng.alert_verdicts("CLN")
    assert (v["verdict"], v["incident_id"], v["by"]) == ("noise", iid, "oncall-1")
    assert any(e["kind"] == "alert_verdicts" for e in eng.view(iid)["events"])


def _with_plan(gov_root, components):
    path = gov_root / "acme-clinic" / "cln-governance" / "runtime" / "observability.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(obs.dump_product({"components": components}))


def test_the_monthly_review_opens_a_pull_request_with_the_evidence(tmp_path, gov_root):
    _with_plan(gov_root, {"acme-clinic/cln-intake-api": {"role": "provider", "template": "http-service",
                                                         "version": 1, "availability_pct": 99.5, "latency_ms": 500}})
    eng, svc = make(tmp_path, gov_root)
    svc.openchoreo.http_histories[("cln-intake-api", "production")] = {"available": True, "series": hourly(p95=300)}
    [rv] = [r for r in eng.review_observability("CLN", at=datetime(2026, 12, 3, tzinfo=UTC))]
    [c] = rv["changes"]
    assert (c["field"], c["from"], c["to"]) == ("availability_pct", 99.5, 99.9)  # it runs far better
    pr = next(p for p in svc.github.prs.values() if p["url"] == rv["pr"])
    assert pr["title"] == "CLN: tune targets and alerts (2026-12)" and "100% available" in pr["body"]
    stored = next(c for (repo, branch, path), c in svc.github.files.items()
                  if branch == "valxel/observability-tuning-2026-12" and path == "runtime/observability.yaml")
    assert obs.load_product(stored)["components"]["acme-clinic/cln-intake-api"]["availability_pct"] == 99.9
    # Once a month: the same day again proposes nothing more.
    assert eng.review_observability("CLN", at=datetime(2026, 12, 4, tzinfo=UTC)) == []


def test_a_draft_in_production_goes_to_the_platforms_catalog(tmp_path, gov_root):
    draft = {"version": 1, "title": "code-sandbox (draft)", "roles": ["code-sandbox"], "sli": "http",
             "latency_ms": 500, "panels": ["requests"], "draft": True}
    _with_plan(gov_root, {"acme-clinic/cln-sandbox": {"role": "code-sandbox", "template": "code-sandbox-draft",
                                                      "version": 1, "availability_pct": 99.9, "latency_ms": 500,
                                                      "draft_template": draft}})
    eng, svc = make(tmp_path, gov_root)
    svc.openchoreo.http_histories[("cln-sandbox", "production")] = {"available": True, "series": hourly(n_hours=48)}
    made = eng.review_observability(at=datetime(2026, 12, 3, tzinfo=UTC))
    cat = next(r for r in made if r.get("catalog"))
    assert [c["template"] for c in cat["changes"]] == ["code-sandbox"]
    text = next(c for (repo, branch, path), c in svc.github.files.items()
                if branch == "valxel/observability-catalog-2026-12")
    assert text.startswith("# Observability templates")  # the file's header is kept
    assert yaml.safe_load(text)["templates"]["code-sandbox"]["version"] == 1


def test_the_api_refuses_verdicts_the_postmortem_didnt_ask_for():
    from fastapi import HTTPException

    from valxel_sdlc.api.models import DecisionIn
    from valxel_sdlc.api.routers.features import _check_observability

    item = {"gate": "postmortem", "alert_review": {"fired": [{"component": "cln-intake-api", "alert": "fast-burn"}],
                                                   "unalerted": []}}
    ok = DecisionIn(decision="approve", alert_verdicts=[{"component": "cln-intake-api", "alert": "fast-burn",
                                                         "verdict": "useful"}])
    _check_observability(item, ok)
    for bad_item, body, says in [
        (item, {"component": "cln-intake-api", "alert": "slow-burn", "verdict": "noise"}, "didn't fire"),
        ({"gate": "g4"}, {"component": "cln-intake-api", "alert": "fast-burn", "verdict": "noise"}, "postmortem"),
    ]:
        with pytest.raises(HTTPException) as exc:
            _check_observability(bad_item, DecisionIn(decision="approve", alert_verdicts=[body]))
        assert exc.value.status_code == 422 and says in exc.value.detail


# -- "Review now": the product's owners and architects, once in ten minutes

def _client(eng):
    from fastapi.testclient import TestClient

    from valxel_sdlc.api.app import create_app
    from valxel_sdlc.web.auth import AuthConfig

    return TestClient(create_app(eng, auth=AuthConfig(mode="dev", secret="x" * 40), web_dist=None))


def _login(client, login, teams, orgs=("acme-clinic",)):
    assert client.post("/api/auth/dev-login", json={"login": login, "teams": list(teams),
                                                    "orgs": list(orgs)}).status_code == 200


def test_review_now_runs_the_review_for_an_architect_and_opens_its_pull_request(tmp_path, gov_root):
    _with_plan(gov_root, {"acme-clinic/cln-intake-api": {"role": "provider", "template": "http-service",
                                                         "version": 1, "availability_pct": 99.5, "latency_ms": 500}})
    eng, svc = make(tmp_path, gov_root)
    svc.openchoreo.http_histories[("cln-intake-api", "production")] = {"available": True, "series": hourly(p95=300)}
    with _client(eng) as client:
        _login(client, "ana", ["acme-clinic/architects"])
        st = client.get("/api/products/CLN/observability").json()
        assert st["can_review"] is True and st["last_review"] == {} and st["wait_minutes"] == 0
        r = client.post("/api/products/CLN/observability/review", json={})
        assert r.status_code == 200, r.text
        body = r.json()
        assert [c["to"] for c in body["changes"]] == [99.9] and body["pr"]
        assert body["last_review"]["by"] == "ana"
        pr = next(p for p in svc.github.prs.values() if p["url"] == body["pr"])
        assert pr["body"].startswith("A tuning review ana asked for for CLN")
        # A double click: refused, not a second pull request.
        again = client.post("/api/products/CLN/observability/review", json={})
        assert again.status_code == 429 and "try again in" in again.json()["detail"]
        assert client.get("/api/products/CLN/observability").json()["wait_minutes"] > 0


def test_review_now_is_only_for_the_products_owners_and_architects(tmp_path, gov_root):
    _with_plan(gov_root, {"acme-clinic/cln-intake-api": {"role": "provider", "template": "http-service",
                                                         "version": 1, "availability_pct": 99.5, "latency_ms": 500}})
    eng, _ = make(tmp_path, gov_root)
    with _client(eng) as client:
        _login(client, "dev", ["acme-clinic/tech-leads"])  # a member, not an owner or architect
        assert client.get("/api/products/CLN/observability").json()["can_review"] is False
        r = client.post("/api/products/CLN/observability/review", json={})
        assert r.status_code == 403 and "product owners and architects" in r.json()["detail"]
    with _client(eng) as client:
        _login(client, "outsider", ["acme-farm/architects"], orgs=("acme-farm",))  # another product's org
        assert client.post("/api/products/CLN/observability/review", json={}).status_code == 403
        assert client.get("/api/products/CLN/observability").status_code == 403
        assert client.post("/api/products/NOPE/observability/review", json={}).status_code == 404


def test_review_now_needs_a_plan_first(tmp_path, gov_root):
    eng, _ = make(tmp_path, gov_root)
    with _client(eng) as client:
        _login(client, "po", ["acme-clinic/product-owners"])
        r = client.post("/api/products/CLN/observability/review", json={})
        assert r.status_code == 409 and "G4 makes one" in r.json()["detail"]
