"""Break-glass: one pull request merges past its rules only with two people, the provisioning side
merges exactly the commit they saw, and the rules come back as the standards say."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from test_repo_standards import existing
from test_upkeep import API, SEC, gov_root, make  # noqa: F401 - gov_root is a fixture

from valxel_sdlc import break_glass as bg
from valxel_sdlc import standards_upkeep as su
from valxel_sdlc.api.app import create_app
from valxel_sdlc.integrations.github import ruleset_body
from valxel_sdlc.provision_queue import run_one
from valxel_sdlc.provisioning import RepoProvisioner
from valxel_sdlc.web.auth import AuthConfig

DEV = {"login": "dev-1", "teams": ["acme-farm/product-owners"], "orgs": ["acme-farm"]}


@pytest.fixture
def farm(tmp_path, gov_root, monkeypatch):  # noqa: F811
    monkeypatch.setenv("VALXEL_PROVISIONING", "inline")
    monkeypatch.setenv("VALXEL_GITHUB_APP_ID", "77")
    eng, svc = make(tmp_path, gov_root)
    eng.signals_seen = []
    monkeypatch.setattr(eng, "ingest", lambda sigs, background=False: eng.signals_seen.extend(sigs) or [])
    gh = svc.github
    existing(gh, API)
    su.reconcile_repo(eng, gh, su.target_for(svc, API), trigger="setup")
    pr = gh.open_pr(repo=API, branch="fix/outage", title="Fix the outage", body="b", files=["a.py"], labels=[])
    gh.ci[(API, pr["head_sha"])] = "failure"  # the check can't pass: its runner is down
    eng.signals_seen.clear()
    return eng, pr


def bypass_apps(gh, repo: str) -> set[int]:
    body = gh.repos[repo]["state"]["rulesets"]["valxel-default-branch"]
    return {a["actor_id"] for a in body["bypass_actors"] if a["actor_type"] == "Integration"}


def test_two_people_merge_the_commit_they_saw_and_the_rules_come_back(farm):
    eng, pr = farm
    gh = eng.services.github
    before = gh.repos[API]["state"]["rulesets"]["valxel-default-branch"]
    rec = bg.ask(eng, API, pr["number"], requester="dev-1", reason="the CI runner is down and prod is broken")
    assert rec["status"] == "asked" and rec["sha"] == pr["head_sha"]
    with pytest.raises(bg.BreakGlassError, match="other than the asker"):
        bg.approve(eng, rec["id"], approver="dev-1")
    done = bg.approve(eng, rec["id"], approver="sec-1")
    assert done["status"] == "merged" and gh.prs[f"{API}#{pr['number']}"]["state"] == "merged"
    assert gh.repos[API]["state"]["rulesets"]["valxel-default-branch"] == before  # nothing stays changed
    actions = [e["data"]["action"] for e in eng.services.audit.outbox.events() if "break_glass" in e["data"]["action"]]
    assert actions == ["break_glass.asked", "break_glass.approved", "break_glass.merged"]
    [sig] = eng.signals_seen
    assert sig["severity"] == "sev2" and "dev-1" in sig["detail"] and "sec-1" in sig["detail"]


def test_a_push_after_the_ask_or_a_stale_approval_is_refused(farm):
    eng, pr = farm
    gh = eng.services.github
    rec = bg.ask(eng, API, pr["number"], requester="dev-1", reason="the CI runner is down and prod is broken")
    gh.open_pr(repo=API, branch="fix/outage", title="Fix", body="b and more", files=["a.py"], labels=[])
    out = bg.approve(eng, rec["id"], approver="sec-1")
    assert out["status"] == "refused" and "moved on" in out["result"]
    assert gh.prs[f"{API}#{pr['number']}"]["state"] == "open"

    rec = bg.ask(eng, API, pr["number"], requester="dev-1", reason="the CI runner is down and prod is broken")
    rec["status"], rec["approved_by"] = "approved", "sec-1"
    rec["approved_at"] = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
    bg._save(eng, rec)
    assert "over an hour old" in bg.run(eng, gh, rec["id"])["result"]


def test_the_author_cant_approve_and_unmanaged_repos_cant_ask(farm):
    eng, pr = farm
    gh = eng.services.github
    gh.prs[f"{API}#{pr['number']}"]["author"] = "sec-1"
    rec = bg.ask(eng, API, pr["number"], requester="dev-1", reason="the CI runner is down and prod is broken")
    with pytest.raises(bg.BreakGlassError, match="author"):
        bg.approve(eng, rec["id"], approver="sec-1")
    with pytest.raises(bg.BreakGlassError, match="isn't a managed repo"):
        bg.ask(eng, "someone/else", 1, requester="dev-1", reason="please please please")
    with pytest.raises(bg.BreakGlassError, match="Say why"):
        bg.ask(eng, API, pr["number"], requester="dev-1", reason="now")


def test_queued_the_worker_merges_with_its_own_app_for_the_moment(farm, monkeypatch):
    eng, pr = farm
    gh = eng.services.github
    monkeypatch.setenv("VALXEL_PROVISIONING", "queue")
    monkeypatch.setenv("VALXEL_GITHUB_PROVISIONER_APP_ID", "88")
    rec = bg.ask(eng, API, pr["number"], requester="dev-1", reason="the CI runner is down and prod is broken")
    assert bg.approve(eng, rec["id"], approver="sec-1")["status"] == "approved"
    assert gh.prs[f"{API}#{pr['number']}"]["state"] == "open"  # the API process merged nothing
    seen = []
    real = gh.merge
    monkeypatch.setattr(gh, "merge", lambda **kw: seen.append(bypass_apps(gh, API)) or real(**kw))
    ran = run_one(eng, eng.services.provision_queue, RepoProvisioner(gh, eng.services.openchoreo), gh)
    assert ran["kind"] == "break_glass" and ran["status"] == "done"
    assert seen == [{77, 88}]  # the provisioning App could bypass while it merged
    assert bypass_apps(gh, API) == {77}  # and not after


def test_the_temporary_bypass_never_replaces_the_gates_pin():
    spec = {"name": "valxel-default-branch", "required_checks": ["ci"], "gates_check": "valxel/gates",
            "bypass_app_id": "77", "extra_bypass_app_ids": [88, 77]}
    body = ruleset_body(spec)
    rules = {r["type"]: r.get("parameters") for r in body["rules"]}
    pinned = rules["required_status_checks"]["required_status_checks"]
    assert {"context": "valxel/gates", "integration_id": 77} in pinned
    assert sorted(a["actor_id"] for a in body["bypass_actors"] if a["actor_type"] == "Integration") == [77, 88]


def test_the_api_takes_a_member_to_ask_and_a_security_approver_to_approve(farm):
    eng, pr = farm
    client = TestClient(create_app(engine=eng, auth=AuthConfig(mode="dev", secret="x" * 32), web_dist=None))
    client.post("/api/auth/dev-login", json=DEV)
    asked = client.post("/api/break-glass", json={"repo": API, "number": pr["number"],
                                                  "reason": "the CI runner is down and prod is broken"})
    assert asked.status_code == 200
    rid = asked.json()["id"]
    assert client.post(f"/api/break-glass/{rid}/approve", json={}).status_code == 403  # not a security approver
    other = {"repo": "someone/else", "number": 1, "reason": "x" * 20}
    assert client.post("/api/break-glass", json=other).status_code == 404
    client.post("/api/auth/dev-login", json={"login": "out-1", "teams": ["other-org/people"], "orgs": ["other-org"]})
    assert client.get("/api/break-glass", params={"product_id": "FARM"}).status_code == 403  # another workspace
    client.post("/api/auth/dev-login", json={"login": "sec-1", "teams": [SEC], "orgs": ["acme-farm"]})
    assert [r["id"] for r in client.get("/api/break-glass", params={"product_id": "FARM"}).json()] == [rid]
    done = client.post(f"/api/break-glass/{rid}/approve", json={})
    assert done.status_code == 200 and done.json()["status"] == "merged"


def test_the_months_automatic_merges_are_reported_and_signed_off(farm, monkeypatch):
    eng, _ = farm
    gh = eng.services.github
    for p in [p for p in gh.prs.values() if p["repo"] == API and p["state"] == "open"]:
        p["state"] = "closed"
    gh.files[(API, "main", ".github/workflows/security.yml")] = "trimmed\n"
    su.request(eng, API, trigger="daily", key="m")
    assert su.managed_prs(eng)
    month = datetime.now(UTC).strftime("%Y-%m")
    rep = su.merges_report(eng, "FARM", month)
    assert [m["repo"] for m in rep["merges"]] == [API] and rep["signed_off"] is None

    client = TestClient(create_app(engine=eng, auth=AuthConfig(mode="dev", secret="x" * 32), web_dist=None))
    client.post("/api/auth/dev-login", json=DEV)
    assert client.get("/api/standards/merges", params={"product_id": "FARM", "month": month}).json()["merges"]
    sign = {"product_id": "FARM", "month": month}
    assert client.post("/api/standards/merges/sign-off", json=sign).status_code == 403
    client.post("/api/auth/dev-login", json={"login": "sec-1", "teams": [SEC], "orgs": ["acme-farm"]})
    ok = client.post("/api/standards/merges/sign-off", json={"product_id": "FARM", "month": month, "note": "looked"})
    assert ok.status_code == 200 and ok.json()["signed_off"]["by"] == "sec-1"
    assert client.post("/api/standards/merges/sign-off", json=sign).status_code == 400
    assert any(e["data"]["action"] == "repo.managed_merges_signed_off" for e in eng.services.audit.outbox.events())


def test_a_platform_repo_can_turn_admin_bypass_off():
    from pathlib import Path

    from valxel_sdlc.repo_policy import _platform_plan, load_standards

    std = load_standards(Path(__file__).parent.parent / "config" / "repos.yaml")
    p = _platform_plan(std, "valxel-platform/x", {"kind": "tool", "admin_bypass": "none"})
    assert not [a for a in ruleset_body(p["ruleset"])["bypass_actors"] if a["actor_type"] == "RepositoryRole"]
