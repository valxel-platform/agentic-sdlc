"""The non-production triage: why a pre-production test failed and who fixes it (ops/test_triage.py),
non-production signals kept out of incidents, and errors no test caught holding a build."""

from types import SimpleNamespace

import pytest

from valxel_sdlc.cluster import MemoryCluster
from valxel_sdlc.graph import delivery, merge_train
from valxel_sdlc.ops import test_triage as tt

TASKS = [{"id": "TASK-1", "repo": "o/api", "acs": ["AC-1", "AC-2"]},
         {"id": "TASK-2", "repo": "o/web", "acs": ["AC-2"]}]


def state(**kw):
    return {"feature_id": "F-1", "product_id": "FARM", "title": "t", "tasks": TASKS, "events": [
        {"node": "deploy_staging", "kind": "deployed", "at": "2026-12-07T10:00:00+00:00"}],
        "deployments": {"o/api": {"repo": "o/api", "sha": "abc1234", "release": "api-r7"}}, **kw}


def suite(kind, st, repo="o/api", criteria=None):
    return {"kind": kind, "state": st, "repo": repo, "details": {"criteria": criteria or {}}}


def res(*suites, results=()):
    return {"status": "failed", "quality": {"stage": "staging", "suites": list(suites)}, "results": list(results)}


def signal(env="staging", source="alertmanager", status="firing", at="2026-12-07T10:05:00+00:00", **kw):
    return {"product_id": "FARM", "env": env, "source": source, "status": status, "at": at,
            "fingerprint": kw.pop("fingerprint", f"{source}:1"), "title": kw.pop("title", "Kafka broker down"),
            "component": kw.pop("component", ""), "labels": kw.pop("labels", {}), **kw}


# --------------------------------------------------------------------------- classify

def test_an_unhealthy_environment_is_the_cause_whatever_failed():
    c = MemoryCluster()
    tt.record(c, signal())
    health = tt.unhealthy(c, "FARM", "staging", "2026-12-07T10:00:00+00:00")
    t = tt.classify(state(), res(suite("acceptance", "failed", criteria={"AC-1": "failed"})), ["x"], ["o/api"], health)
    assert (t["cause"], t["confidence"], t["route"]) == ("environment", "high", "people")
    assert "Kafka broker down" in t["evidence"][0]


def test_a_resolved_alert_from_before_the_deploy_doesnt_count():
    c = MemoryCluster()
    tt.record(c, signal(at="2026-12-07T09:00:00+00:00"))
    tt.record(c, signal(status="resolved", at="2026-12-07T09:30:00+00:00"))
    assert tt.unhealthy(c, "FARM", "staging", "2026-12-07T10:00:00+00:00") == []


def test_only_infrastructure_errors_point_at_the_environment():
    lines = ["o/api: connect ECONNREFUSED 10.0.0.4:5432", "o/web: 503 Service Unavailable"]
    assert tt.classify(state(), res(), lines, ["o/api"], [])["cause"] == "environment"
    # One assertion among them, and it's ours.
    assert tt.classify(state(), res(), [*lines, "expected 3 crops, got 2"], ["o/api"], [])["cause"] == "code"


def test_a_failed_criterion_no_task_covers_goes_to_the_plan():
    t = tt.classify(state(), res(suite("acceptance", "failed", criteria={"AC-9": "failed"})), ["x"], [], [])
    assert t["cause"] == "plan" and "AC-9" in t["evidence"][0]


def test_components_that_pass_alone_but_fail_together_point_at_the_design():
    r = res(suite("unit", "passed"), suite("contract", "passed", "o/web"),
            suite("acceptance", "failed", criteria={"AC-2": "failed"}))
    t = tt.classify(state(), r, ["AC-2 failed"], ["o/api", "o/web"], [])
    assert (t["cause"], t["route"]) == ("design", "people")
    assert "o/api, o/web meet" in t["evidence"][0]


def test_a_unit_failure_is_code_even_when_a_criterion_spans_repos():
    r = res(suite("unit", "failed"), suite("acceptance", "failed", criteria={"AC-2": "failed"}))
    assert tt.classify(state(), r, ["x"], ["o/api"], [])["cause"] == "code"


def test_only_performance_failing_is_a_design_question_for_a_person():
    r = res(suite("acceptance", "passed"), suite("performance", "failed"))
    assert tt.classify(state(), r, ["p95 900ms > 300ms"], ["o/api"], [])[("cause")] == "design"


def test_nothing_of_ours_named_and_a_healthy_environment_is_unknown():
    assert tt.classify(state(), res(), ["the platform said no"], [], [])["cause"] == "unknown"


# --------------------------------------------------------------------------- the loop

@pytest.fixture
def services():
    return SimpleNamespace(cluster=MemoryCluster(),
                           feature_snapshot=lambda s: SimpleNamespace(product=SimpleNamespace(max_loops=3)))


def people(st, r):
    return lambda triage=None: merge_train._people_said(st, "staging", r, ok="production_wait",
                                                         retry="deploy_staging", triage=triage)


def test_code_goes_back_to_the_coders_with_the_triage_recorded(services):
    st = state()
    r = res(suite("unit", "failed"), results=[{"repo": "o/api", "state": "failed", "message": "expected 3 got 2"}])
    cmd = merge_train.fix_or_ask(services, st, "staging", r, people(st, r))
    assert cmd.goto == "build"
    assert cmd.update["rerun_repos"] == ["o/api"] and cmd.update["triage"][0]["cause"] == "code"


def test_another_cause_goes_to_people_who_can_send_it_back_to_the_architecture(services, monkeypatch):
    asked = []
    said = {"decision": "redesign", "approver": "ann", "feedback": "contract"}
    monkeypatch.setattr(merge_train, "interrupt", lambda p: asked.append(p) or said)
    st = state()
    r = res(suite("unit", "passed"), suite("contract", "passed", "o/web"),
            suite("acceptance", "failed", criteria={"AC-2": "failed"}),
            results=[{"repo": "o/web", "state": "failed", "message": "AC-2 failed"}])
    cmd = merge_train.fix_or_ask(services, st, "staging", r, people(st, r))
    assert asked[0]["triage"]["cause"] == "design"
    assert set(asked[0]["allowed"]) >= {"resolved", "retry", "abort", "fix", "redesign", "replan"}
    assert cmd.goto == "architecture"
    assert cmd.update["approvals"] == {"g4": False}  # the architects approve the changed design again
    assert "ann sent this back" in cmd.update["feedback"]["architecture"]
    assert cmd.update["triage"][0]["decision"] == "redesign"


def test_a_person_can_send_a_triaged_failure_to_the_coders_anyway(services, monkeypatch):
    monkeypatch.setattr(merge_train, "interrupt", lambda p: {"decision": "fix", "approver": "ann"})
    services.cluster.put("x", None)
    tt.record(services.cluster, signal())  # Kafka was down: environment
    st = state()
    r = res(results=[{"repo": "o/api", "state": "failed", "message": "boom"}])
    cmd = merge_train.fix_or_ask(services, st, "staging", r, people(st, r))
    assert cmd.goto == "build" and cmd.update["rerun_repos"] == ["o/api"]


def test_security_findings_skip_triage(services):
    seen = []
    r = {"status": "security", "quality": {"blocking": []}, "results": []}
    merge_train.fix_or_ask(services, state(), "staging", r, lambda: seen.append("security approvers") or "asked")
    assert seen == ["security approvers"]


# --------------------------------------------------------------------------- signals

def test_errors_the_new_build_raised_fail_a_stage_whose_tests_passed():
    svc = SimpleNamespace(cluster=MemoryCluster())
    st = state()
    ok = {"status": "success", "results": []}
    tt.record(svc.cluster, signal(source="sentry", fingerprint="sentry:9", title="TypeError in sync",
                                  component="api", labels={"release": "abc1234"}))
    tt.record(svc.cluster, signal(source="sentry", fingerprint="sentry:8", title="old", labels={"release": "zzz"}))
    out = delivery._with_silent_failures(svc, st, "staging", ok)
    assert out["status"] == "failed" and "no test caught" in out["reason"]
    assert [(r["repo"], r["message"].split(" (")[0]) for r in out["results"]] == [("o/api", "TypeError in sync")]
    tt.record(svc.cluster, signal(source="sentry", fingerprint="sentry:9", status="resolved",
                                  labels={"release": "abc1234"}))
    assert delivery._with_silent_failures(svc, st, "staging", ok) == ok


def test_production_signals_are_not_kept_in_the_record():
    c = MemoryCluster()
    tt.record(c, signal(env="production"))
    tt.record(c, signal(env=""))
    assert tt.signals(c, "FARM", "production") == [] and tt.signals(c, "FARM", "") == []


@pytest.mark.parametrize("env, prod", [("production", True), ("", True), ("prd-eu", True), ("Staging", False),
                                       ("dev", False), ("cs-f-12", False), ("qa", False)])
def test_only_known_non_production_environments_skip_incidents(env, prod):
    assert tt.is_production(env) is prod


# --------------------------------------------------------------------------- OpenChoreo's analysis

from valxel_sdlc.integrations.openchoreo_agents import StubAgents  # noqa: E402

CHANGED = {"api": "o/api", "web": "o/web"}


def report(*causes):
    return {"status": "completed", "report": {"summary": "s", "result": {"type": "root_cause_identified",
            "root_causes": [{"summary": summary, "confidence": conf,
                             "supporting_findings": [{"observation": "o", "component": c} for c in comps]}
                            for summary, conf, comps in causes]}}}


def rules(cause="unknown", confidence="low", repos=()):
    return {"cause": cause, "confidence": confidence, "evidence": ["rules said so"], "repos": list(repos),
            "route": "people"}


def test_the_analysis_placing_it_in_a_changed_component_makes_it_code_for_that_repo():
    t = tt.with_rca(rules(), report(("api's new query times out", "high", ["api"])), CHANGED)
    assert (t["cause"], t["confidence"], t["repos"], t["route"]) == ("code", "high", ["o/api"], "coders")
    assert t["evidence"][0].startswith("OpenChoreo's analysis (high): api's new query")


def test_two_changed_components_at_fault_point_at_the_design():
    t = tt.with_rca(rules(), report(("api sends v2, web reads v1", "medium", ["api", "web"])), CHANGED)
    assert (t["cause"], t["repos"], t["route"]) == ("design", ["o/api", "o/web"], "people")


def test_a_cause_outside_the_change_is_the_environment_with_high_confidence():
    t = tt.with_rca(rules(), report(("postgres-shared ran out of connections", "high", ["postgres-shared"])), CHANGED)
    assert (t["cause"], t["confidence"]) == ("environment", "high")


def test_alerts_and_analysis_disagreeing_go_to_people_with_both():
    t = tt.with_rca(rules("environment", "high"), report(("api's new query", "high", ["api"])), CHANGED)
    assert (t["cause"], t["confidence"], t["route"]) == ("environment", "low", "people")
    assert any("alerts point elsewhere" in e for e in t["evidence"])


def test_an_unsure_or_missing_report_leaves_the_rules_answer_and_says_so():
    unsure = tt.with_rca(rules(), report(("maybe api", "low", ["api"])), CHANGED)
    assert unsure["cause"] == "unknown" and "no root cause it was sure of" in unsure["evidence"][-1]
    late = tt.with_rca(rules(), {"status": "timed_out", "why": "no report after 10 minutes"}, CHANGED)
    assert late["cause"] == "unknown" and "no report after 10 minutes" in late["evidence"][-1]


def rca_services(allowed=True):
    agents = StubAgents()
    runtime = {"namespace": "ns", "openchoreo_project": "farm"}
    snap = SimpleNamespace(product=SimpleNamespace(max_loops=3, runtime=runtime),
                           remediation={"analysis": {"rca": {"allowed": allowed, "why_not": "" if allowed else "PHI",
                                                             "wait_minutes": {"sev3": 7}}}})
    return SimpleNamespace(cluster=MemoryCluster(), agents=agents, feature_snapshot=lambda s: snap)


def unclear():
    return res(results=[{"repo": "o/payments", "component": "payments", "state": "failed", "message": "boom"}])


def test_an_unclear_failure_asks_openchoreo_once_and_waits_for_its_report(monkeypatch):
    svc = rca_services()
    svc.agents.rca["payments"] = report(("api's new retry storm", "high", ["api"]))
    asked = []

    def answer(packet):
        asked.append(packet)
        rep = svc.agents.rca_report(packet["report_id"])
        return {"status": "success", "report_status": "completed", "report": rep["report"]}

    monkeypatch.setattr(merge_train, "interrupt", answer)
    st = state()
    cmd = merge_train.fix_or_ask(svc, st, "staging", unclear(), people(st, unclear()))
    assert [p["wait"] for p in asked] == ["analysis_report"]
    assert asked[0]["minutes"] == 7
    [req] = svc.agents.requests
    assert (req["component"], req["environment"], req["project"]) == ("payments", "staging", "farm")
    # The analysis placed it in o/api: only that repo's coders get it, with the findings untrusted.
    assert cmd.goto == "build" and cmd.update["rerun_repos"] == ["o/api"]
    assert '<untrusted source="openchoreo-rca">' in cmd.update["feedback"]["build"]
    # The node runs again when it resumes: no second request, the same answer.
    again = merge_train.fix_or_ask(svc, st, "staging", unclear(), people(st, unclear()))
    assert len(svc.agents.requests) == 1 and again.update["rerun_repos"] == ["o/api"]


def test_no_analysis_where_the_products_data_may_not_go_to_its_provider(monkeypatch):
    svc = rca_services(allowed=False)
    asked = []
    monkeypatch.setattr(merge_train, "interrupt",
                        lambda p: asked.append(p) or {"decision": "resolved", "approver": "ann"})
    st = state()
    merge_train.fix_or_ask(svc, st, "staging", unclear(), people(st, unclear()))
    assert svc.agents.requests == []
    assert [p["type"] for p in asked] == ["escalation"]
    assert any("PHI" in e for e in asked[0]["triage"]["evidence"])


def test_code_the_rules_are_sure_of_needs_no_analysis(monkeypatch):
    svc = rca_services()
    st = state()
    r = res(suite("unit", "failed"), results=[{"repo": "o/api", "state": "failed", "message": "expected 3 got 2"}])
    assert merge_train.fix_or_ask(svc, st, "staging", r, people(st, r)).goto == "build"
    assert svc.agents.requests == []
