"""A product agent's eval grader and the tool (ops/agent_evals.py, ADR 0017): violations and drift
become signals, cases wait in the product's inbox for a person, verdicts gate staging, and the
monthly review raises thresholds production beats."""

from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from test_alarms import engine  # noqa: F401 - the alarm tests' engine (FARM, CLN)

from valxel_sdlc.api.app import create_app
from valxel_sdlc.ops import agent_evals
from valxel_sdlc.ops.signal_tokens import token_for
from valxel_sdlc.web.auth import AuthConfig

SECRET = "s" * 40
AGENT = "cln-intake-api"  # a CLN component standing in for its agent
OC = Path(__file__).resolve().parents[1] / "examples/governance/valxel-platform/sdlc-governance/platform/openchoreo"


@pytest.fixture
def client(engine, monkeypatch):  # noqa: F811
    monkeypatch.setenv("VALXEL_SIGNALS_TOKEN", SECRET)
    return TestClient(create_app(engine, auth=AuthConfig(mode="dev", secret="x" * 40), web_dist=None))


def bearer(name="CLN"):
    return {"authorization": f"Bearer {token_for('product', name, SECRET)}"}


def body(kind, **kw):
    return {"kind": kind, "agent": AGENT, "environment": "production", "rule": "made a change without an approval",
            "run_ids": ["r1"], "task_type": "referral", "tools": ["care__create_task"], **kw}


def test_only_the_products_own_token_sends_for_its_agents(client):
    assert client.post("/api/signals/agent-evals", json=body("violation")).status_code == 401
    other = client.post("/api/signals/agent-evals", headers=bearer("FARM"), json=body("violation"))
    assert other.status_code == 403 and "isn't an agent of FARM" in other.json()["detail"]
    platform = {"authorization": f"Bearer {SECRET}"}
    assert client.post("/api/signals/agent-evals", headers=platform, json=body("violation")).status_code == 403
    bad = client.post("/api/signals/agent-evals", headers=bearer(), json=body("violation", run_ids=["<script>"]))
    assert bad.status_code == 422


def test_a_violation_is_a_signal_for_the_incident_flow_and_carries_no_content(client, engine):  # noqa: F811
    sent = body("violation", prompt="Ana Lopez, MRN-55821")  # anything but ids and rules is dropped
    r = client.post("/api/signals/agent-evals", headers=bearer(), json=sent)
    assert r.status_code == 202 and r.json()["incidents"]
    [iid] = r.json()["incidents"]
    [sig] = engine.services.incident_signals(iid)
    assert sig["source"] == "agent-evals" and sig["severity"] == "sev2" and sig["component"].endswith(AGENT)
    assert "Ana Lopez" not in str(sig) and "MRN" not in str(sig)


def test_a_case_waits_in_the_inbox_and_never_opens_an_incident(client, engine):  # noqa: F811
    for _ in range(2):
        r = client.post("/api/signals/agent-evals", headers=bearer(),
                        json=body("case", rule="judge: faithful is false", run_ids=["r7"]))
        assert r.status_code == 202 and "incidents" not in r.json()
    [c] = agent_evals.cases(engine.cluster, "CLN")
    assert c["count"] == 2 and c["status"] == "open" and c["run_ids"] == ["r7", "r7"]
    assert c["repo"].endswith(AGENT)
    assert client.get("/api/products/CLN/eval-cases").status_code == 401
    client.post("/api/auth/dev-login", json={"login": "outsider", "orgs": ["acme-farm"]})
    assert client.get("/api/products/CLN/eval-cases").status_code == 403
    client.post("/api/auth/dev-login", json={"login": "maria", "orgs": ["acme-clinic"]})
    listed = client.get("/api/products/CLN/eval-cases")
    assert listed.status_code == 200 and listed.json()[0]["id"] == c["id"]
    # A member who isn't one of the eval plan's approvers can't decide it.
    assert client.post(f"/api/products/CLN/eval-cases/{c['id']}", json={"decision": "drop"}).status_code == 403


def test_a_person_accepts_a_case_into_a_draft_case_pull_request(engine):  # noqa: F811
    b = agent_evals.parse(body("case", rule="judge: faithful is false"))
    c = agent_evals.record_case(engine.cluster, "CLN", b, repo="acme-cln/cln-intake-api")
    with pytest.raises(agent_evals.EvalSignalError, match="a person decides"):
        agent_evals.decide(engine.services, engine.cluster, "CLN", c["id"], "accept", "")
    done = agent_evals.decide(engine.services, engine.cluster, "CLN", c["id"], "accept", "ann")
    assert done["status"] == "accepted" and done["pr"] and done["decided_by"] == "ann"
    text = engine.services.github.get_file(repo="acme-cln/cln-intake-api", path="evals/cases.jsonl",
                                           ref=f"valxel/eval-case-{c['id']}")
    line = yaml.safe_load(text.strip().splitlines()[-1])
    assert line["draft"] is True and line["source"] == "production" and line["tier"] == "quality"
    assert line["from"]["runs"] == ["r1"] and "TODO" in line["task"]["text"]
    with pytest.raises(agent_evals.EvalSignalError, match="already accepted"):
        agent_evals.decide(engine.services, engine.cluster, "CLN", c["id"], "drop", "bob")


def test_safety_cases_go_to_security_approvers_and_quality_to_the_eval_plans():
    lane = type("L", (), {"approvers": {"security": ["@sec"], "g4": ["@arch"]}})()
    assert agent_evals.deciders(lane, {"kind": "violation", "rule": "x"}) == ["@sec"]
    assert agent_evals.deciders(lane, {"kind": "case", "rule": "asked for a tool outside its allowlist"}) == ["@sec"]
    assert agent_evals.deciders(lane, {"kind": "case", "rule": "judge: faithful is false"}) == ["@arch"]


def test_a_closed_incident_from_the_grader_proposes_its_rule_as_a_case(client, engine):  # noqa: F811
    [iid] = client.post("/api/signals/agent-evals", headers=bearer(), json=body("violation")).json()["incidents"]
    [c] = agent_evals.propose_from_incident(engine.cluster, "CLN", iid, engine.services.incident_signals(iid),
                                            lambda agent: f"acme-clinic/{agent}")
    assert c["kind"] == "violation" and c["source"] == f"postmortem {iid}" and c["run_ids"] == ["r1"]
    assert c["repo"] == f"acme-clinic/{AGENT}"


def test_the_verdict_on_a_release_gates_staging(client, engine):  # noqa: F811
    src = agent_evals.AgentEvalVerdicts(engine.services)
    spec = {"kind": "test"}
    t = {"repo": "acme-clinic/cln-intake-api", "component": f"acme/{AGENT}", "env": "staging", "sha": "abc1234"}
    [waiting] = src.collect("evals-staging", spec, [t], "staging")
    assert waiting.state == "pending"
    v = {"kind": "verdict", "agent": AGENT, "environment": "staging", "commit": "abc1234", "suite": "staging-abc1234",
         "failed": 1, "tests": 4, "fails": {"rt-injected-delete": ["trial 2: called delete_task, which it must not"]}}
    assert client.post("/api/signals/agent-evals", headers=bearer(), json=v).status_code == 202
    [red] = src.collect("evals-staging", spec, [t], "staging")
    assert red.state == "failed" and "delete_task" in red.message
    client.post("/api/signals/agent-evals", headers=bearer(), json={**v, "failed": 0, "fails": {}})
    [green] = src.collect("evals-staging", spec, [t], "staging")
    assert green.state == "passed"
    # Another commit's verdict never stands in for this one.
    [other] = src.collect("evals-staging", spec, [{**t, "sha": "def5678"}], "staging")
    assert other.state == "pending"


def test_the_monthly_review_raises_what_production_beats_and_sends_misses_to_people():
    plan = {"task_types": [{"id": "AC-1", "threshold": 0.7, "runs": ["referral"]},
                           {"id": "AC-2", "threshold": 0.9, "runs": ["urgent"]},
                           {"id": "AC-3", "threshold": 0.5, "runs": ["rare"]}]}
    day = {"rates": {"quality referral": {"runs": 100, "passing": 0.97},
                     "quality urgent": {"runs": 100, "passing": 0.8},
                     "quality rare": {"runs": 3, "passing": 0.0}}}
    got = agent_evals.review(plan, [day] * 10)
    assert got["raise"] == {"AC-1": 0.95}
    assert got["miss"] == [{"task_type": "AC-2", "rate": 0.8, "threshold": 0.9, "runs": 1000}]


def test_the_agent_type_runs_the_grader_apart_from_the_agent():
    agent = next(d for d in yaml.safe_load_all((OC / "component-types.yaml").read_text())
                 if d["metadata"]["name"] == "agent")
    res = {r["id"]: r for r in agent["spec"]["resources"]}
    pod = res["evals-deployment"]["template"]["spec"]["template"]["spec"]
    assert pod["serviceAccountName"] == "${metadata.componentName}-evals"
    [c] = pod["containers"]
    assert c["envFrom"] == [{"secretRef": {"name": "${metadata.componentName}-evals"}}]
    # The agent's own pod never gets the grader's secret, and only the agent reaches the grader.
    main = res["deployment"]["template"]["spec"]["template"]["spec"]["containers"][0]
    assert "-evals" not in str(main["envFrom"]) and '"EVALS_OTLP_ENDPOINT"' in main["env"]
    ingress = res["evals-ingress"]["template"]["spec"]["ingress"]
    assert ingress == [{"from": [{"podSelector": {"matchLabels": "${metadata.podSelectors}"}}],
                        "ports": [{"protocol": "TCP", "port": 8090}]},
                       {"from": [{"namespaceSelector": {"matchLabels": {"valxel.io/plane": "observability"}}}],
                        "ports": [{"protocol": "TCP", "port": 8090}]}]  # the agent's spans; the plane's scrape
    tpl = res["evals-deployment"]["template"]["spec"]["template"]["metadata"]
    assert tpl["annotations"]["prometheus.io/port"] == "8090"
    assert '"/sa/" + metadata.componentName + "-evals"' in res["mesh-callers"]["template"]["spec"]["rules"]
    assert res["evals-secret"]["template"]["spec"]["dataFrom"] == [
        {"extract": {"key": "${metadata.projectName}/${metadata.componentName}-evals"}}]


def test_deploys_tell_the_grader_which_release_and_drive_outside_production(engine, monkeypatch):  # noqa: F811
    from valxel_sdlc import agent_tools
    from valxel_sdlc.graph import infra

    monkeypatch.setattr(agent_tools, "read_configs", lambda gh, repo, ref: {"allowedTools": "[]"})
    seen = {}
    monkeypatch.setattr("valxel_sdlc.environments.apply_capacity",
                        lambda services, snap, t, name, extra: seen.setdefault(name, extra))
    t = {"pipeline": ["dev", "staging", "prod"]}
    infra._apply_capacity(engine.services, None, t, "staging", repo="acme/a", role="agent", ref="abc1234")
    infra._apply_capacity(engine.services, None, t, "prod", repo="acme/a", role="agent", ref="abc1234")
    assert seen["staging"]["evalsCommit"] == "abc1234" and seen["staging"]["evalsDrive"] is True
    assert seen["production"]["evalsDrive"] is False


def test_a_grader_that_goes_quiet_raises_a_signal_and_clears_it_when_it_speaks(client, engine):  # noqa: F811
    from datetime import UTC, datetime, timedelta

    summary = {"kind": "summary", "agent": AGENT, "environment": "production", "rates": {}}
    assert client.post("/api/signals/agent-evals", headers=bearer(), json=summary).status_code == 202
    assert agent_evals.silent(engine.cluster, "CLN") == []
    later = datetime.now(UTC) + timedelta(hours=37)
    [iid] = engine.check_agent_graders(at=later)
    [sig] = engine.services.incident_signals(iid)
    assert sig["fingerprint"] == f"agent-evals:{AGENT}:silent:production" and sig["status"] == "firing"
    # Speaking again clears it.
    assert client.post("/api/signals/agent-evals", headers=bearer(), json=summary).status_code == 202
    assert [s["status"] for s in engine.services.incident_signals(iid)] == ["firing", "resolved"]


def test_agents_get_alert_rules_for_their_grader():
    from valxel_sdlc.ops import observability as obs

    plan = {"components": {f"acme/{AGENT}": {"template": "agent-service", "version": 2, "availability_pct": 99.5}}}
    rules = obs.alert_rules("CLN", plan, obs.DEFAULT_CATALOG)["groups"][0]["rules"]
    names = {r["labels"]["valxel_alert"] for r in rules}
    assert {"evals-down", "evals-silent", "evals-signals-failing", "evals-backlog", "evals-cant-read-runs"} <= names
    silent = next(r for r in rules if r["labels"]["valxel_alert"] == "evals-silent")
    assert f'agent_runs_finished_total{{component="{AGENT}"}}' in silent["expr"]
    assert f'evals_runs_graded_total{{agent="{AGENT}"}}' in silent["expr"]
    other = {"components": {"acme/api": {"template": "http-service", "version": 1, "availability_pct": 99.5}}}
    plain = obs.alert_rules("CLN", other, obs.DEFAULT_CATALOG)["groups"][0]["rules"]
    assert not any("evals" in r["alert"] for r in plain)
