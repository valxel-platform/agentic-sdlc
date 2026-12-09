"""The tool keeps every managed repo on the standards itself (standards_upkeep): drift is put back by
the provisioning side, and the managed-files pull requests merge without a person only when they
are exactly the platform's copy."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from test_repo_standards import existing

from valxel_sdlc import repo_standards as rs
from valxel_sdlc import standards_upkeep as su
from valxel_sdlc.config import load_settings
from valxel_sdlc.engine import FeatureEngine
from valxel_sdlc.integrations.github import StubGitHub
from valxel_sdlc.provision_queue import run_one
from valxel_sdlc.provisioning import RepoProvisioner
from valxel_sdlc.services import build_services

ROOT = Path(__file__).resolve().parents[1]
LANE = "acme-clinic/cln-intake-api"


def make_engine(tmp_path, monkeypatch, *, queue: bool = False) -> FeatureEngine:
    monkeypatch.setenv("VALXEL_PROVISIONING", "queue" if queue else "inline")
    monkeypatch.delenv("VALXEL_GITHUB_PROVISIONER_APP_SLUG", raising=False)
    monkeypatch.delenv("VALXEL_GITHUB_APP_SLUG", raising=False)
    monkeypatch.delenv("VALXEL_MANAGED_FILES_AUTO_MERGE", raising=False)
    root = tmp_path / "governance"
    shutil.copytree(ROOT / "examples" / "governance", root)
    svc = build_services(load_settings(mode="stub", database_url="", artifact_dir=tmp_path / "a",
                                       governance_source="local", governance_root=root))
    svc.github = StubGitHub()
    eng = FeatureEngine(svc, InMemorySaver())
    eng.signals_seen = []
    monkeypatch.setattr(eng, "ingest", lambda sigs, background=False: eng.signals_seen.extend(sigs) or [])
    su._posted.clear()
    return eng


@pytest.fixture
def engine(tmp_path, monkeypatch):
    return make_engine(tmp_path, monkeypatch)


def audit(eng, action: str) -> list[dict]:
    return [e["data"] for e in eng.services.audit.outbox.events() if e["data"]["action"] == action]


def on_standard(gh: StubGitHub, eng, repo: str) -> None:
    """The repo as the standards want it, then the managed workflows trimmed (someone edited them)."""
    existing(gh, repo)
    su.reconcile_repo(eng, gh, su.target_for(eng.services, repo), trigger="setup")
    for pr in [p for p in gh.prs.values() if p["repo"] == repo]:
        gh.merge(repo=repo, number=pr["number"], actor="setup")
    eng.signals_seen.clear()


def test_a_removed_ruleset_is_put_back_alerted_and_recorded(engine):
    eng, gh = engine, engine.services.github
    on_standard(gh, eng, LANE)
    gh.repos[LANE]["state"]["rulesets"] = {}  # someone with admin rights deleted it
    t = su.target_for(eng.services, LANE)
    assert any(d.area == "ruleset" for d in rs.reconcile(gh, t, apply=False).drift)

    out = su.request(eng, LANE, trigger="repository_ruleset.deleted", key="t1")
    assert out["status"] == "done" and "ruleset" in out["result"]["applied"]
    assert not [d for d in rs.reconcile(gh, t, apply=False).drift if d.area == "ruleset"]
    rec = audit(eng, "repo.standards_restored")[-1]  # (the first is the setup's)
    assert rec["actor"] == {"id": "valxel-standards", "type": "service"} and rec["resource"]["ids"] == [LANE]
    assert "ruleset" in rec["details"]["applied"] and rec["reason"] == "repository_ruleset.deleted"
    [sig] = eng.signals_seen
    assert sig["status"] == "firing" and sig["severity"] == "sev2" and sig["product_id"] == "CLN"
    assert "restored" in sig["title"] and "audit-log" in sig["detail"]

    # The next check finds it on standard: the alert resolves.
    eng.signals_seen.clear()
    su.request(eng, LANE, trigger="daily", key="t2")
    assert [s["status"] for s in eng.signals_seen] == ["resolved"]


def test_visibility_is_reported_for_a_person_never_changed(engine):
    eng, gh = engine, engine.services.github
    on_standard(gh, eng, LANE)
    gh.repos[LANE]["state"]["visibility"] = "private"
    su.request(eng, LANE, trigger="daily", key="v")
    assert gh.repos[LANE]["state"]["visibility"] == "private"
    [sig] = eng.signals_seen
    assert "needs a person" in sig["title"] and "visibility" in sig["detail"]


def test_queued_requests_name_only_the_repo_and_the_worker_refuses_unmanaged_ones(tmp_path, monkeypatch):
    eng = make_engine(tmp_path, monkeypatch, queue=True)
    gh = eng.services.github
    on_standard(gh, eng, LANE)
    gh.repos[LANE]["state"]["rulesets"] = {}
    req = su.request(eng, LANE, trigger="daily", key="q")
    assert req["kind"] == "reconcile" and req["payload"] == {"repo": LANE, "trigger": "daily"}
    assert gh.repos[LANE]["state"]["rulesets"] == {}  # the API process changed nothing
    ran = run_one(eng, eng.services.provision_queue, RepoProvisioner(gh, eng.services.openchoreo), gh)
    assert ran["status"] == "done" and "ruleset" in ran["result"]["applied"]

    eng.services.provision_queue.submit(kind="reconcile", key="x", payload={"repo": "someone/else"})
    ran = run_one(eng, eng.services.provision_queue, RepoProvisioner(gh, eng.services.openchoreo), gh)
    assert ran["status"] == "refused" and "isn't a managed repo" in ran["why"]
    assert su.request(eng, "someone/else", trigger="t", key="k")["status"] == "queued"  # asked; the worker says no


def test_events_only_trigger_a_check_of_a_managed_repo(engine):
    eng, gh = engine, engine.services.github
    on_standard(gh, eng, LANE)
    edited = {"action": "edited", "repository": {"full_name": LANE}}
    assert su.on_event(eng, "repository_ruleset", edited)["status"] == "done"
    assert su.on_event(eng, "repository", {"repository": {"full_name": "someone/else"}}) is None
    assert su.on_event(eng, "push", {"repository": {"full_name": LANE}}) is None


def managed_pr(gh: StubGitHub, eng) -> dict:
    """Someone trimmed security.yml; the reconcile opens the pull request that brings it back."""
    gh.files[(LANE, "main", ".github/workflows/security.yml")] = "name: security\njobs: {}\n"
    su.request(eng, LANE, trigger="daily", key="m")
    [pr] = [p for p in gh.prs.values() if p["repo"] == LANE and p["state"] == "open"
            and p["branch"].startswith(su.BRANCH)]
    return pr


def gates(gh: StubGitHub, pr: dict) -> list[str]:
    return [s["state"] for s in gh.statuses if s["sha"] == pr["head_sha"] and s["context"] == "valxel/gates"]


def test_the_platforms_exact_files_merge_by_themselves_and_are_recorded(engine):
    eng, gh = engine, engine.services.github
    on_standard(gh, eng, LANE)
    pr = managed_pr(gh, eng)
    assert su.managed_prs(eng) == [f"{LANE}#{pr['number']}"]
    assert gates(gh, pr) == ["success"] and pr["state"] == "merged" and pr["merged_by"] == "valxel-standards"
    assert gh.files[(LANE, "main", ".github/workflows/security.yml")] == rs.standard_file("security.yml")
    [rec] = audit(eng, "repo.managed_files_merged")
    assert rec["details"]["sha"] == pr["head_sha"] and rec["details"]["files"] == [".github/workflows/security.yml"]
    assert rec["details"]["tool_version"]


def test_waits_for_ci_before_merging(engine):
    eng, gh = engine, engine.services.github
    on_standard(gh, eng, LANE)
    pr = managed_pr(gh, eng)
    gh.ci[(LANE, pr["head_sha"])] = "pending"
    assert su.managed_prs(eng) == [] and su.managed_prs(eng) == []
    assert gates(gh, pr) == ["pending"] and pr["state"] == "open"  # posted once, not every tick
    gh.ci[(LANE, pr["head_sha"])] = "success"
    assert su.managed_prs(eng) and pr["state"] == "merged"


@pytest.mark.parametrize("tamper", ["content", "extra file", "branch", "author"])
def test_anything_but_the_platforms_exact_files_waits_for_a_person(engine, monkeypatch, tamper):
    eng, gh = engine, engine.services.github
    on_standard(gh, eng, LANE)
    pr = managed_pr(gh, eng)
    if tamper == "content":  # a push changed the managed file
        gh.files[(LANE, pr["branch"], ".github/workflows/security.yml")] += "\n# and something else\n"
    elif tamper == "extra file":
        gh.files[(LANE, pr["branch"], "src/app.py")] = "print('hi')\n"
        pr["files"].append("src/app.py")
    elif tamper == "branch":
        pr["branch"] = "feature/not-managed"
    else:
        monkeypatch.setenv("VALXEL_GITHUB_APP_SLUG", "valxel-delivery")
        pr["author"] = "mallory"
    assert su.managed_prs(eng) == [] and pr["state"] == "open"
    if tamper != "branch":
        assert gates(gh, pr) == ["failure"]
    assert not audit(eng, "repo.managed_files_merged")


def test_auto_merge_can_be_paused(engine, monkeypatch):
    eng, gh = engine, engine.services.github
    on_standard(gh, eng, LANE)
    pr = managed_pr(gh, eng)
    monkeypatch.setenv("VALXEL_MANAGED_FILES_AUTO_MERGE", "off")
    assert su.managed_prs(eng) == [] and pr["state"] == "open"


def test_the_worker_checks_again_and_merges_only_the_commit_that_was_checked(tmp_path, monkeypatch):
    eng = make_engine(tmp_path, monkeypatch, queue=True)
    gh = eng.services.github
    queue = eng.services.provision_queue
    worker = lambda: run_one(eng, queue, RepoProvisioner(gh, eng.services.openchoreo), gh)  # noqa: E731
    existing(gh, LANE)
    worker_ran = su.request(eng, LANE, trigger="setup", key="s")
    assert worker_ran["kind"] == "reconcile" and worker()["status"] == "done"
    for p in [p for p in gh.prs.values() if p["repo"] == LANE]:
        gh.merge(repo=LANE, number=p["number"], actor="setup")
    gh.files[(LANE, "main", ".github/workflows/security.yml")] = "trimmed\n"
    su.request(eng, LANE, trigger="daily", key="d")
    assert worker()["status"] == "done"
    [pr] = [p for p in gh.prs.values() if p["repo"] == LANE and p["state"] == "open"]

    assert su.managed_prs(eng) == [f"{LANE}#{pr['number']}"] and pr["state"] == "open"  # asked, not merged
    checked = pr["head_sha"]
    gh.open_pr(repo=LANE, branch=pr["branch"], title=pr["title"], body=pr["body"] + " pushed again",
               files=pr["files"], labels=[])  # someone pushed after the check: the head moved
    ran = worker()
    assert ran["kind"] == "merge_managed" and ran["status"] == "refused" and "moved on" in ran["why"]
    assert pr["state"] == "open" and pr["head_sha"] != checked

    su._posted.clear()
    assert su.managed_prs(eng)  # the new commit is checked on its own
    assert worker()["status"] == "done" and pr["state"] == "merged"


def test_a_workspace_can_keep_the_merges_for_a_person(engine, monkeypatch):
    from types import SimpleNamespace

    from valxel_sdlc.upkeep import effective

    problems: list[str] = []
    pol = effective(None, "general", {"managed_files": {"auto_merge": False}}, problems)
    assert problems == [] and pol["managed_files"] == {"auto_merge": False}
    effective(None, "general", {"managed_files": {"auto_merge": "yes"}}, problems)
    assert problems == ["upkeep.managed_files.auto_merge must be true or false"]
    eng, gh = engine, engine.services.github
    on_standard(gh, eng, LANE)
    pr = managed_pr(gh, eng)
    real = eng.services.snapshot
    monkeypatch.setattr(eng.services, "snapshot", lambda pid: SimpleNamespace(
        product=SimpleNamespace(**{**vars(real(pid).product), "upkeep": pol})) if pid == "CLN" else real(pid))
    assert su.managed_prs(eng) == [] and pr["state"] == "open"
