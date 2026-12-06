"""Delivery: GitHub pull requests and CI, OpenChoreo builds and deployments, and the waits that
pause the pipeline on them. Adapters are exercised against a fake GitHub REST API and a fake
OpenChoreo control-plane MCP server."""

import base64
import hashlib
import hmac
import json
import re
import shutil
import time
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver
from mcp.server import MCPServer

from valxel_sdlc.api.app import create_app
from valxel_sdlc.config import load_settings
from valxel_sdlc.engine import FeatureEngine
from valxel_sdlc.governance import GovernanceError
from valxel_sdlc.integrations.github import GitHubRest
from valxel_sdlc.integrations.mcp_client import McpHttp
from valxel_sdlc.integrations.openchoreo import OpenChoreoMcp
from valxel_sdlc.services import DeliveryConfigError, build_services, default_delivery
from valxel_sdlc.waits import WaitChecker
from valxel_sdlc.web.auth import AuthConfig

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "governance"


@pytest.fixture
def gov_root(tmp_path):
    root = tmp_path / "governance"
    shutil.copytree(EXAMPLES, root)
    return root


@pytest.fixture
def services(tmp_path, gov_root):
    s = load_settings(mode="stub", database_url="", artifact_dir=tmp_path / "artifacts",
                      governance_source="local", governance_root=gov_root)
    return build_services(s)


@pytest.fixture
def engine(services):
    return FeatureEngine(services, InMemorySaver())


def wait_idle(engine, fid, timeout=20.0):
    end = time.time() + timeout
    time.sleep(0.05)
    while fid in engine.running and time.time() < end:
        time.sleep(0.05)
    assert fid not in engine.running


def external(engine, fid):
    return [p for p in engine.pending(fid) if p["type"] == "external"]


def to_build(engine, product="FARM", title="Offline crop log"):
    """Start a feature and approve gates until it waits on something other than a gate."""
    v = engine.start(product_id=product, title=title, description="Record observations offline")
    fid = v["feature_id"]
    while True:
        gates = [p for p in engine.pending(fid) if p["type"] == "gate"]
        if not gates or any(p["type"] != "gate" for p in engine.pending(fid)):
            return engine.view(fid)
        engine.decide(fid, gates[0]["interrupt_id"], {"decision": "approve", "approver": "maria"})


# --------------------------------------------------------------------------- waits in the pipeline


def test_red_ci_holds_the_feature_without_bothering_people(engine, services):
    services.github.ci_default = "pending"
    v = to_build(engine)
    fid = v["feature_id"]
    (wait,) = external(engine, fid)
    assert wait["wait"] == "ci" and {t["repo"] for t in wait["targets"]} == {
        "acme-farm/farm-field-api", "acme-farm/farm-mobile"}
    assert engine.inbox() == []  # nothing for a person to decide
    assert next(s for s in v["rail"] if s["key"] == "build")["state"] == "current"
    with pytest.raises(RuntimeError, match="waiting on CI checks"):
        engine.decide(fid, wait["interrupt_id"], {"decision": "approve"})
    assert engine.poke(fid) is False  # still pending

    services.github.ci_default = "success"
    assert engine.poke(fid) is True
    wait_idle(engine, fid)
    v = engine.auto_drive(fid, approver="maria")
    assert v["status"] == "done" and v["delivery"]["ci"]["status"] == "success"


def test_failed_ci_goes_back_to_people_who_can_let_agents_retry(engine, services):
    services.github.ci_default = "failure"
    v = to_build(engine)
    fid = v["feature_id"]
    (esc,) = engine.pending(fid)
    # The same checks failed after the agents' fix: stopped then, not at the retry limit.
    assert esc["type"] == "escalation" and esc["phase"] == "build"
    assert esc["reason"].startswith("No progress after 2 tries (repeating, build and CI)")
    services.github.ci_default = "success"  # the agents' next attempt fixes it
    engine.decide(fid, esc["interrupt_id"], {"decision": "retry", "approver": "lead", "feedback": "fix the test"})
    v = engine.auto_drive(fid)
    assert v["status"] == "done"


def test_a_person_can_vouch_for_ci(engine, services):
    services.github.ci_default = "failure"
    v = to_build(engine)
    (esc,) = engine.pending(v["feature_id"])
    engine.decide(v["feature_id"], esc["interrupt_id"], {"decision": "resolved", "approver": "lead",
                                                         "feedback": "flaky check, known issue"})
    v = engine.auto_drive(v["feature_id"])
    assert v["status"] == "done"


def test_builds_run_on_the_merge_commit_and_report_back_to_github(engine, services):
    v = engine.auto_drive(to_build(engine)["feature_id"])
    runs = v["runs"]
    assert set(runs) == {"acme-farm/farm-field-api", "acme-farm/farm-mobile"}
    for repo, run in runs.items():
        pr = next(p for p in v["pull_requests"].values() if p["repo"] == repo)
        assert run["sha"] == pr["merge_sha"] and run["project"] == "farm" and run["state"] == "success"
    contexts = {(s["repo"], s["context"]) for s in services.github.statuses}
    assert ("acme-farm/farm-mobile", "openchoreo/build") in contexts
    assert ("acme-farm/farm-mobile", "openchoreo/production") in contexts
    files = [f[2] for f in services.github.files]
    assert ".valxel/changes/FARM-FEAT-1/TASK-1.md" in files


def test_failed_build_asks_release_managers_and_retry_rebuilds(engine, services, tmp_path, monkeypatch):
    from valxel_sdlc import changeset_env

    monkeypatch.setitem(changeset_env.DEFAULTS, "enabled", False)  # the merge commit's build, not the change set's
    services.openchoreo.run_results["acme-farm/farm-mobile"] = "failed"
    v = to_build(engine)
    fid = v["feature_id"]
    (esc,) = engine.pending(fid)
    assert esc["type"] == "escalation" and esc["phase"] == "delivery" and esc["wait"] == "build"
    assert "farm-mobile" in esc["reason"]
    runs_before = len(services.openchoreo.runs)
    services.openchoreo.run_results.clear()
    engine.decide(fid, esc["interrupt_id"], {"decision": "retry", "approver": "rm"})
    assert len(services.openchoreo.runs) == runs_before + 1  # only the failed component rebuilt
    v = engine.auto_drive(fid)
    assert v["status"] == "done"
    assert any(g["gate"] == "escalation:delivery:build" for g in v["gate_decisions"])


def test_staging_rollout_waits_until_ready(engine, services):
    services.openchoreo.deploy_results[("acme-farm/farm-field-api", "staging")] = "progressing"
    v = to_build(engine)
    fid = v["feature_id"]
    (wait,) = external(engine, fid)
    assert wait["wait"] == "staging"
    assert next(s for s in v["rail"] if s["key"] == "release")["state"] == "current"
    services.openchoreo.deploy_results.clear()
    assert engine.poke(fid)
    wait_idle(engine, fid)
    v = engine.view(fid)
    assert v["pending"][0]["gate"] == "g6"
    assert {d["env"] for d in v["deployments"].values()} == {"staging"}
    release = engine.artifact(fid, "REL")["content"]
    assert "acme-farm/farm-mobile: staging, release farm-mobile-r1" in release


def test_production_is_bound_for_the_human_approver(engine, services):
    v = to_build(engine)  # maria approves every gate, G6 included
    prod = [p for p in services.openchoreo.promotions if p["env"] == "production"]
    assert {p["actor"] for p in prod} == {"maria"} and {p["actor_type"] for p in prod} == {"human"}
    assert {p["actor_type"] for p in services.openchoreo.promotions if p["env"] != "production"} == {"agent"}
    assert {d["env"] for d in v["deployments"].values()} == {"production"}


def test_waits_time_out_into_a_failure():
    class Slow:
        class github:
            @staticmethod
            def checks(repo, sha):
                return {"state": "pending", "checks": []}

    res = WaitChecker(Slow()).check({"wait": "ci", "since": "2020-01-01T00:00:00+00:00", "timeout_s": 60,
                                     "targets": [{"repo": "o/r", "number": 1, "sha": "abc"}]})
    assert res["status"] == "failure" and "not done after 1 minutes" in res["reason"]


def test_shared_lane_publishes_packages_and_is_not_deployed(engine, services):
    v = engine.start(product_id="FARM", title="Audit trail for field edits",
                     description="Record who changed a field, with the shared audit framework")
    v = engine.auto_drive(v["feature_id"])
    assert v["status"] == "done"
    assert "acme-shared/ss-audit-framework" not in v["runs"]
    assert "acme-shared/ss-audit-framework" not in v["deployments"]


# --------------------------------------------------------------------------- GitHub REST adapter


class FakeResp(BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeGitHubApi:
    """Just enough of the GitHub REST API for the delivery adapter."""

    def __init__(self):
        self.refs = {("o/r", "main"): "base000"}
        self.files: dict[tuple[str, str, str], tuple[str, str]] = {}
        self.pulls: dict[int, dict] = {}
        self.statuses: list[dict] = []
        self.check_runs: dict[str, list[dict]] = {}
        self.calls: list[tuple[str, str]] = []
        self.rules: dict[str, list[dict]] = {}  # branch -> its active rules

    def open(self, req, timeout=None):
        method, url = req.get_method(), req.full_url
        path = url.split("https://api.github.com", 1)[1]
        body = json.loads(req.data.decode()) if req.data else None
        self.calls.append((method, path))
        status, out = self.route(method, path, body)
        if status >= 400:
            raise HTTPError(url, status, "err", {}, BytesIO(json.dumps({"message": out}).encode()))
        return FakeResp(json.dumps(out).encode())

    def route(self, m, p, b):
        repo = "o/r"
        p = p.replace(f"/repos/{repo}", "", 1)
        if m == "GET" and p == "":
            return 200, {"default_branch": "main"}
        if mt := re.fullmatch(r"/git/ref/heads/(.+)", p):
            sha = self.refs.get((repo, mt.group(1).replace("%2F", "/")))
            return (200, {"object": {"sha": sha}}) if sha else (404, "Not Found")
        if m == "POST" and p == "/git/refs":
            self.refs[(repo, b["ref"].removeprefix("refs/heads/"))] = b["sha"]
            return 201, {}
        if mt := re.fullmatch(r"/contents/(.+?)(\?ref=(.+))?", p):
            path = mt.group(1).replace("%2F", "/")
            if m == "GET":
                hit = self.files.get((repo, mt.group(3).replace("%2F", "/"), path))
                return (200, {"sha": hit[1], "content": base64.b64encode(hit[0].encode()).decode()}) if hit \
                    else (404, "Not Found")
            text = base64.b64decode(b["content"]).decode()
            sha = hashlib.sha1(text.encode()).hexdigest()
            self.files[(repo, b["branch"], path)] = (text, sha)
            self.refs[(repo, b["branch"])] = sha
            return 200, {"commit": {"sha": sha}}
        if m == "GET" and p.startswith("/pulls?"):
            head = p.split("head=o:", 1)[1].replace("%2F", "/")
            return 200, [pr for pr in self.pulls.values() if pr["head"]["ref"] == head]
        if m == "POST" and p == "/pulls":
            n = 100 + len(self.pulls)
            self.pulls[n] = {"number": n, "title": b["title"], "body": b["body"], "state": "open", "merged": False,
                             "merged_at": None, "labels": [], "html_url": f"https://github.com/o/r/pull/{n}",
                             "head": {"ref": b["head"], "sha": self.refs[(repo, b["head"])]},
                             "merge_commit_sha": None}
            return 201, self.pulls[n]
        if mt := re.fullmatch(r"/pulls/(\d+)", p):
            pr = self.pulls[int(mt.group(1))]
            if m == "PATCH":
                pr.update(b)
            return 200, pr
        if mt := re.fullmatch(r"/issues/(\d+)/labels", p):
            self.pulls[int(mt.group(1))]["labels"] = [{"name": n} for n in b["labels"]]
            return 200, []
        if mt := re.fullmatch(r"/pulls/(\d+)/merge", p):
            pr = self.pulls[int(mt.group(1))]
            if b["sha"] != pr["head"]["sha"]:
                return 409, "Head branch was modified"
            pr.update(merged=True, merged_at="now", state="closed", merge_commit_sha="m3rge")
            return 200, {"merged": True}
        if mt := re.fullmatch(r"/commits/(\w+)/check-runs\?per_page=100", p):
            return 200, {"check_runs": self.check_runs.get(mt.group(1), [])}
        if mt := re.fullmatch(r"/commits/(\w+)/status", p):
            return 200, {"statuses": [s for s in self.statuses if s["sha"] == mt.group(1)]}
        if mt := re.fullmatch(r"/rules/branches/(.+)", p):
            return 200, self.rules.get(mt.group(1).replace("%2F", "/"), [])
        if mt := re.fullmatch(r"/statuses/(\w+)", p):
            self.statuses.append({"sha": mt.group(1), **b})
            return 201, {}
        return 404, f"no route {m} {p}"


class Tokens:
    def token(self, org):
        assert org == "o"
        return "t0k"


def test_github_adapter_branch_note_pr_checks_and_merge():
    api = FakeGitHubApi()
    gh = GitHubRest(Tokens(), opener=api)
    first = gh.put_file(repo="o/r", branch="feature/X-1", path=".valxel/changes/X-1/TASK-1.md",
                        content="note", message="m")
    assert api.refs[("o/r", "feature/X-1")] == first["sha"]
    assert gh.put_file(repo="o/r", branch="feature/X-1", path=".valxel/changes/X-1/TASK-1.md",
                       content="note", message="m")["unchanged"]

    pr = gh.open_pr(repo="o/r", branch="feature/X-1", title="X-1 TASK-1", body="b", files=[], labels=["product:FARM"])
    again = gh.open_pr(repo="o/r", branch="feature/X-1", title="X-1 TASK-1", body="b", files=[], labels=["product:FARM"])
    assert pr["number"] == again["number"] and len(api.pulls) == 1  # found by head branch, not duplicated
    assert pr["head_sha"] == first["sha"] and again["labels"] == ["product:FARM"]

    sha = pr["head_sha"]
    assert gh.checks(repo="o/r", sha=sha)["state"] == "success"  # no CI configured
    api.check_runs[sha] = [{"name": "test", "status": "in_progress", "conclusion": None, "html_url": "u"}]
    assert gh.checks(repo="o/r", sha=sha)["state"] == "pending"
    api.check_runs[sha] = [{"name": "test", "status": "completed", "conclusion": "failure", "html_url": "u"}]
    assert gh.checks(repo="o/r", sha=sha)["state"] == "failure"
    api.check_runs[sha] = [{"name": "test", "status": "completed", "conclusion": "success", "html_url": "u"}]
    gh.set_status(repo="o/r", sha=sha, context="openchoreo/build", state="failure", description="x")
    assert gh.checks(repo="o/r", sha=sha)["state"] == "success"  # our own statuses are not CI

    merged = gh.merge(repo="o/r", number=pr["number"], actor="maria")
    assert merged["state"] == "merged" and merged["merge_sha"] == "m3rge"
    assert gh.merge(repo="o/r", number=pr["number"], actor="maria")["state"] == "merged"
    assert [c for c in api.calls if c[1].endswith("/merge")] == [("PUT", f"/repos/o/r/pulls/{pr['number']}/merge")]


# --------------------------------------------------------------------------- OpenChoreo MCP adapter


def fake_openchoreo():
    server = MCPServer("openchoreo")
    st = {"runs": {}, "bindings": {}, "latest": None, "calls": []}

    @server.tool()
    def trigger_workflow_run(namespace_name: str, project_name: str, component_name: str, commit: str = "") -> dict:
        st["calls"].append(("trigger", namespace_name, project_name, component_name, commit))
        name = f"{component_name}-run-{len(st['runs']) + 1}"
        st["runs"][name] = "Running"
        return {"name": name}

    @server.tool()
    def get_workflow_run_status(namespace_name: str, run_name: str) -> dict:
        phase = st["runs"][run_name]
        conds = [{"type": "WorkflowSucceeded", "status": "True"}] if phase == "Succeeded" else (
            [{"type": "WorkflowFailed", "status": "True"}] if phase == "Failed" else [])
        tasks = [{"name": "build", "phase": "Failed", "message": "image build failed"}] if phase == "Failed" else []
        return {"status": {"conditions": conds, "tasks": tasks}}

    @server.tool()
    def get_component(namespace_name: str, project_name: str, component_name: str) -> dict:
        return {"status": {"latestRelease": {"name": st["latest"]}} if st["latest"] else {}}

    @server.tool()
    def list_release_bindings(namespace_name: str, project_name: str, component_name: str) -> dict:
        return {"items": [b for b in st["bindings"].values() if b["component"] == component_name]}

    @server.tool()
    def create_release_binding(namespace_name: str, project_name: str, component_name: str, environment: str,
                               release_name: str) -> dict:
        st["calls"].append(("bind", component_name, environment, release_name))
        st["bindings"][(component_name, environment)] = {
            "name": f"{component_name}-{environment}", "component": component_name, "environment": environment,
            "releaseName": release_name, "status": {"conditions": [{"type": "Ready", "status": "False"}]}}
        return st["bindings"][(component_name, environment)]

    @server.tool()
    def update_release_binding(namespace_name: str, binding_name: str, release_name: str,
                               release_state: str = "Active") -> dict:
        st["calls"].append(("rebind", binding_name, release_name, release_state))
        b = next(x for x in st["bindings"].values() if x["name"] == binding_name)
        b["releaseName"] = release_name
        return b

    return server, st


def test_openchoreo_adapter_builds_deploys_and_promotes():
    server, st = fake_openchoreo()
    oc = OpenChoreoMcp(McpHttp("openchoreo", server), default_namespace="valxel")
    run = oc.run_workflow(component="acme-farm/farm-field-api", ref="m3rge", kind="main", project="farm")
    assert st["calls"][0] == ("trigger", "valxel", "farm", "farm-field-api", "m3rge")
    scope = {"component": "acme-farm/farm-field-api", "project": "farm"}
    assert oc.run_status(run_id=run["run_id"], **scope)["status"] == "running"
    st["runs"][run["run_id"]] = "Failed"
    failed = oc.run_status(run_id=run["run_id"], **scope)
    assert failed["status"] == "failed" and "image build failed" in failed["message"]
    st["runs"][run["run_id"]] = "Succeeded"
    assert oc.run_status(run_id=run["run_id"], **scope)["status"] == "succeeded"

    st["latest"] = "farm-field-api-7f3a"
    oc.promote(env="dev", actor="agent:dev", actor_type="agent", **scope)
    assert oc.deployment(env="dev", **scope)["state"] == "progressing"
    st["bindings"][("farm-field-api", "dev")]["status"]["conditions"][0]["status"] = "True"
    assert oc.deployment(env="dev", **scope) == {"state": "ready", "release": "farm-field-api-7f3a", "url": ""}
    assert oc.deployment(env="staging", **scope)["state"] == "absent"

    rec = oc.promote(env="staging", actor="agent:staging", actor_type="agent", **scope)
    assert rec["release"] == "farm-field-api-7f3a"  # the release dev runs, not a rebuild
    with pytest.raises(PermissionError):
        oc.promote(env="production", actor="agent:x", actor_type="agent", **scope)
    oc.promote(env="production", actor="rm", actor_type="human", **scope)
    assert ("bind", "farm-field-api", "production", "farm-field-api-7f3a") in st["calls"]

    st["latest"] = "farm-field-api-9b21"  # a later build redeploys dev by updating its binding
    oc.promote(env="dev", actor="agent:dev", actor_type="agent", **scope)
    assert ("rebind", "farm-field-api-dev", "farm-field-api-9b21", "Active") in st["calls"]


# --------------------------------------------------------------------------- wiring


def test_runtime_component_names_are_validated(tmp_path, gov_root):
    path = gov_root / "acme-farm" / "farm-governance" / "product.yaml"
    path.write_text(path.read_text().replace(
        "  pipeline: [dev, staging, production]",
        "  pipeline: [dev, staging, production]\n  namespace: valxel\n  components:\n"
        "    acme-farm/farm-mobile: field-app\n    acme-clinic/cln-web: nope"))
    s = load_settings(mode="stub", database_url="", artifact_dir=tmp_path / "a",
                      governance_source="local", governance_root=gov_root)
    with pytest.raises(GovernanceError, match="acme-clinic/cln-web, which is not one of this product's repos"):
        build_services(s).snapshot("FARM")


def test_component_mapping_and_namespace_reach_openchoreo(tmp_path, gov_root):
    path = gov_root / "acme-farm" / "farm-governance" / "product.yaml"
    path.write_text(path.read_text().replace(
        "  pipeline: [dev, staging, production]",
        "  pipeline: [dev, staging, production]\n  namespace: valxel\n  components:\n"
        "    acme-farm/farm-mobile: field-app"))
    s = load_settings(mode="stub", database_url="", artifact_dir=tmp_path / "a",
                      governance_source="local", governance_root=gov_root)
    eng = FeatureEngine(build_services(s), InMemorySaver())
    v = eng.auto_drive(to_build(eng)["feature_id"])
    run = v["runs"]["acme-farm/farm-mobile"]
    assert run["component"] == "field-app" and run["namespace"] == "valxel"


def test_live_delivery_lists_what_is_missing(monkeypatch, tmp_path, gov_root):
    monkeypatch.setenv("VALXEL_DELIVERY", "live")
    for v in ("VALXEL_GITHUB_APP_ID", "VALXEL_OPENCHOREO_MCP_URL", "VALXEL_OPENCHOREO_CLIENT_SECRET"):
        monkeypatch.delenv(v, raising=False)
    s = load_settings(mode="stub", database_url="", artifact_dir=tmp_path / "a",
                      governance_source="local", governance_root=gov_root)
    with pytest.raises(DeliveryConfigError, match="VALXEL_GITHUB_APP_ID.*VALXEL_OPENCHOREO_MCP_URL"):
        default_delivery(s)


def test_github_webhook_is_verified_and_resumes_the_feature(monkeypatch, engine, services):
    monkeypatch.setenv("VALXEL_GITHUB_WEBHOOK_SECRET", "s3cret")
    auth = AuthConfig(mode="dev", secret="x" * 32)
    client = TestClient(create_app(engine=engine, auth=auth, web_dist=None))
    services.github.ci_default = "pending"
    fid = to_build(engine)["feature_id"]
    body = json.dumps({"check_suite": {"head_branch": f"feature/{fid}"}}).encode()
    bad = client.post("/api/webhooks/github", content=body, headers={"x-hub-signature-256": "sha256=0"})
    assert bad.status_code == 401
    services.github.ci_default = "success"
    sig = "sha256=" + hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()
    ok = client.post("/api/webhooks/github", content=body,
                     headers={"x-hub-signature-256": sig, "x-github-event": "check_suite",
                              "content-type": "application/json"})
    assert ok.status_code == 202 and ok.json()["resumed"] == [fid]
    wait_idle(engine, fid)
    assert not external(engine, fid)


def test_ready_deployments_start_each_repos_post_deploy_suite(engine, services):
    v = to_build(engine)
    sent = [(d["repo"], d["payload"]["stage"]) for d in services.github.dispatches]
    for repo in ("acme-farm/farm-field-api", "acme-farm/farm-mobile"):
        assert {(repo, "change_set"), (repo, "dev"), (repo, "staging"), (repo, "production")} <= set(sent)
    pre, d = services.github.dispatches[0], next(x for x in services.github.dispatches if x["payload"]["stage"] == "dev")
    heads = {pr["repo"]: pr["head_sha"] for pr in v["pull_requests"].values()}
    assert pre["payload"]["stage"] == "change_set" and pre["payload"]["sha"] == heads[pre["repo"]]  # before the merge
    assert pre["payload"]["base_url"].endswith(".cs-farm-feat-1.example.internal")
    assert d["event_type"] == "valxel-deployed" and d["payload"]["sha"] == v["runs"][d["repo"]]["sha"]
    assert len(sent) == len(set(sent))  # once per stage and repo


def test_red_ci_goes_back_to_the_agents_first_and_only_the_failing_repo_is_redone(engine, services):
    services.github.ci_fail_once = {"acme-farm/farm-mobile"}
    v = to_build(engine)
    fid = v["feature_id"]
    v = engine.auto_drive(fid, approver="maria")
    assert v["status"] == "done"
    assert not [g for g in v["gate_decisions"] if g["gate"].startswith("escalation")]  # nobody was asked
    retry = [e for e in v["events"] if e["node"] == "ci_wait" and e["kind"] == "retry"]
    assert len(retry) == 1 and "acme-farm/farm-mobile" in retry[0]["detail"] and "try 1 of 3" in retry[0]["detail"]
    mobile = next(p for p in v["pull_requests"].values() if p["repo"] == "acme-farm/farm-mobile")
    api = next(p for p in v["pull_requests"].values() if p["repo"] == "acme-farm/farm-field-api")
    assert services.github.prs[f"{mobile['repo']}#{mobile['number']}"].get("pushes") == 1  # redone
    assert not services.github.prs[f"{api['repo']}#{api['number']}"].get("pushes")  # left alone
    assert v["change_set"]["merge_order"] == ["acme-farm/farm-field-api", "acme-farm/farm-mobile"]


def test_people_see_red_ci_only_when_the_agents_retries_run_out(engine, services):
    services.github.ci_default = "failure"
    v = to_build(engine)
    (esc,) = engine.pending(v["feature_id"])
    assert esc["type"] == "escalation" and esc["phase"] == "build"
    events = engine.view(v["feature_id"])["events"]
    # One retry; the same failures came back, so people see it then (valxel_sdlc.loops).
    assert [e["detail"].split("(")[-1] for e in events if e["node"] == "ci_wait" and e["kind"] == "retry"] == [
        "try 1 of 3)"]
    [stopped] = [e for e in events if e["node"] == "ci_wait" and e["kind"] == "failed"]
    assert stopped["stall"]["pattern"] == "repeating"


def test_github_adapter_reads_required_checks_from_the_branch_rules():
    api = FakeGitHubApi()
    gh = GitHubRest(Tokens(), opener=api)
    api.rules["main"] = [{"type": "pull_request", "parameters": {}},
                         {"type": "required_status_checks", "parameters": {"required_status_checks": [
                             {"context": "unit"}, {"context": "CodeQL", "integration_id": 1}]}}]
    assert gh.required_checks(repo="o/r", branch="main") == ["unit", "CodeQL"]
    assert gh.required_check_apps(repo="o/r", branch="main") == {"unit": 0, "CodeQL": 1}
    api.rules["bare"] = [{"type": "pull_request", "parameters": {}}]
    assert gh.required_check_apps(repo="o/r", branch="bare") == {}  # requires no checks: not "unknown"
    assert gh.required_checks(repo="o/r", branch="dependabot/npm/x") is None  # no rules: the caller falls back
    assert ("GET", "/repos/o/r/rules/branches/dependabot%2Fnpm%2Fx") in api.calls
