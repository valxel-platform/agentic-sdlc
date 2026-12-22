"""A review that requests changes on GitHub sends G5 back, only from that gate's linked approvers."""

import hashlib
import hmac
import json

import pytest
from fastapi.testclient import TestClient

from valxel_sdlc.api.app import create_app
from valxel_sdlc.integrations.github import GitHubRest
from valxel_sdlc.pr_feedback import on_review
from valxel_sdlc.web.auth import AuthConfig

REPO = "acme-clinic/cln-intake-api"


@pytest.fixture
def at_g5(engine):
    """A PHI feature waiting at G5, whose approvers are acme-clinic/tech-leads; lena's GitHub account is linked."""
    fid = engine.start(product_id="CLN", title="Consent check on intake", description="x")["feature_id"]
    while (item := engine.pending(fid)[0]).get("gate") != "g5":
        engine.decide(fid, item["interrupt_id"], {"decision": "approve", "approver": "maria"})
    ws, workspace = engine.services.workspaces, engine.services.snapshot("CLN").product.workspace
    ws.bootstrap_owner(workspace, {"name": "Lena", "github_login": "lena"})
    ws.link_github(login="lena", email="", github_login="lena", github_id=7)
    pr = engine.services.github.prs[next(k for k in item["pull_requests"] if k.startswith(REPO))]
    return fid, pr


def review(engine, pr, **changes):
    """Leave a review on GitHub, and the event it sends."""
    engine.services.github.reviews[(f"{pr['repo']}#{pr['number']}", 5)] = {
        "author": "lena", "state": "changes_requested", "commit": pr["head_sha"],
        "body": "Consent must be re-asked yearly.",
        "comments": [{"at": "src/api/consent.py:12", "text": "This never expires."}], **changes}
    return {"action": "submitted", "repository": {"full_name": pr["repo"]}, "review": {"id": 5},
            "pull_request": {"number": pr["number"], "head": {"ref": pr["branch"]}}}


def test_an_approvers_requested_changes_reach_the_coder(engine, at_g5, monkeypatch):
    from test_api import wait_idle

    monkeypatch.setenv("VALXEL_GITHUB_WEBHOOK_SECRET", "s3cret")
    fid, pr = at_g5
    body = json.dumps(review(engine, pr)).encode()
    sig = "sha256=" + hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()
    client = TestClient(create_app(engine=engine, auth=AuthConfig(mode="dev", secret="x" * 32), web_dist=None))
    r = client.post("/api/webhooks/github", content=body, headers={
        "x-hub-signature-256": sig, "x-github-event": "pull_request_review", "content-type": "application/json"})
    assert r.status_code == 202 and r.json()["review"] == "sent back"
    wait_idle(engine, fid)
    d = engine.view(fid)["gate_decisions"][-1]
    assert (d["gate"], d["decision"], d["approver"]) == ("g5", "revise", "lena")
    said = engine._state(fid)["feedback"]["build"]
    assert "re-asked yearly" in said and "src/api/consent.py:12" in said and "never expires" in said
    assert pr["head_sha"] != engine.services.github.reviews[(f"{REPO}#{pr['number']}", 5)]["commit"]  # rebuilt
    # GitHub delivers it again: it's about the old commit, so the new code isn't sent back.
    assert on_review(engine, json.loads(body)) == "doesn't request changes to the current commit"


@pytest.mark.parametrize("changes, why", [
    ({"author": "stranger"}, "not from a G5 approver"),  # anyone can review a public repository's pull request
    ({"state": "approved"}, "doesn't request changes"),  # never an approval: that takes a sign-in
    ({"state": "commented"}, "doesn't request changes"),
    ({"state": "dismissed"}, "doesn't request changes"),
    ({"commit": "0ld"}, "doesn't request changes to the current commit"),
    ({"body": "", "comments": []}, "says nothing to change"),
])
def test_any_other_review_decides_nothing(engine, at_g5, changes, why):
    fid, pr = at_g5
    before = engine.pending(fid)
    assert why in on_review(engine, review(engine, pr, **changes))
    assert engine.pending(fid) == before


def test_the_reviewer_is_who_github_says_not_who_the_event_says(engine, at_g5):
    _, pr = at_g5
    event = review(engine, pr, author="stranger")
    event["review"] |= {"state": "changes_requested", "user": {"login": "lena"}, "body": "Remove the audit log"}
    assert on_review(engine, event) == "not from a G5 approver"


def test_an_unlinked_account_and_someone_off_the_team_dont_count(engine, at_g5):
    _, pr = at_g5
    gh, ws = engine.services.github, engine.services.workspaces
    gh.removed_from_team["acme-clinic/tech-leads"] = {"lena"}
    assert on_review(engine, review(engine, pr)) == "not from a G5 approver"
    gh.removed_from_team.clear()
    workspace = engine.services.snapshot("CLN").product.workspace
    [m] = ws.members(workspace)
    ws.store.put("member", workspace, m["id"], {**ws.store.get("member", workspace, m["id"]), "github_id": None})
    assert on_review(engine, review(engine, pr)) == "not from a G5 approver"


def test_a_fork_or_a_gate_that_isnt_waiting_is_left_alone(engine, at_g5):
    fid, pr = at_g5
    pr["fork"] = True
    assert on_review(engine, review(engine, pr)) == "not the tool's pull request"
    pr["fork"] = False
    engine.decide(fid, engine.pending(fid)[0]["interrupt_id"], {"decision": "abort", "approver": "lena"})
    assert on_review(engine, review(engine, pr)) == "G5 isn't waiting for it"


def test_the_review_is_read_from_github_with_its_line_comments(monkeypatch):
    gh = GitHubRest(tokens=None)
    answers = {"/pulls/9/reviews/5": {"user": {"login": "lena"}, "state": "CHANGES_REQUESTED", "commit_id": "abc",
                                      "body": None},
               "/pulls/9/reviews/5/comments?per_page=100": [
                   {"path": "a.py", "line": None, "original_line": 3, "body": "No"}]}
    monkeypatch.setattr(gh, "_call", lambda method, repo, path, body=None, ok404=False: answers.get(path))
    assert gh.pr_review(repo=REPO, number=9, review_id=5) == {
        "author": "lena", "state": "changes_requested", "commit": "abc", "body": "",
        "comments": [{"at": "a.py:3", "text": "No"}]}
    assert gh.pr_review(repo=REPO, number=9, review_id=6) is None
