"""A design's AWS actions through the pipeline (valxel_sdlc.cloud_access_flow): the workspace's
cloud-access repository set up behind an approved G4, the change proposed and merged, each account
applied only after the gate's approver approves its run in GitHub."""

import hashlib
from types import SimpleNamespace

import pytest
from test_cloud_access import BASE, STACK, VALUES, FakeStack

from valxel_sdlc import cloud_access as ca
from valxel_sdlc import cloud_access_flow as flow
from valxel_sdlc.integrations.github import StubGitHub
from valxel_sdlc.workspaces import InMemoryWorkspaceStore, Workspaces

WS, ORG, REPO = "acme", "acme", "acme/acme-cloud-access"
NONPROD, PROD, REGION = "111122223333", "444455556666", "us-east-2"
HLD = """## Resources
- product-search: new opensearch
    writes: shp-search-worker
    iam: es:CreateDomain, es:AddTags, es:DescribeDomain, es:UpdateDomainConfig, es:DeleteDomain, es:ESHttpGet
"""


def copy(env):
    return ca.render(STACK, {**VALUES, "CloudAccessRepo": REPO, "CloudAccessEnvironment": env})


class Stacks:
    """Each account's updater role, as FakeStack."""

    def __init__(self, ready=True):
        self.by = {}
        for acct, env in ((NONPROD, "cloud-access-nonprod"), (PROD, "cloud-access-prod")):
            s = FakeStack(STACK, STACK)
            s.params = {**VALUES, "CloudAccessRepo": REPO if ready else "", "CloudAccessEnvironment": env,
                        "ExternalId": "****"}
            s.parameters = lambda stack, s=s: dict(s.params)
            self.by[acct] = s

    def __call__(self, workspace, account, region):
        return self.by[account]


def services(stacks=None):
    gh = StubGitHub()
    ws = Workspaces(InMemoryWorkspaceStore(), {})
    ws.create(WS, name="Acme", actor="valxel", owner={"name": "Asha", "email": "asha@acme.test"})
    ws.link_github(login="asha@acme.test", email="asha@acme.test", github_login="asha", github_id=7)
    gh.account_ids = {"asha": 7, "acme/release": 99}
    product = SimpleNamespace(org=ORG, workspace=WS, approvers={"g4": ["asha"], "g6": ["acme/release"]},
                              runtime={"cloud": {"provider": "aws", "region": REGION,
                                                 "accounts": {"dev": NONPROD, "staging": NONPROD,
                                                              "production": PROD}}})
    svc = SimpleNamespace(github=gh, workspaces=ws, provisioner=None, stack_client=stacks or Stacks(),
                          snapshot=lambda pid, gov=None: SimpleNamespace(product=product))
    ws.approvers = lambda pid: {}
    return svc


STATE = {"product_id": "SHP", "feature_id": "SHP-FEAT-7", "title": "Search", "artifacts": {"HLD": "hld"}}


def test_the_design_names_its_actions_and_g4_sees_the_data_reading_ones():
    [view] = flow.g4_view(HLD)
    assert view["service"] == "product-search" and view["careful"] == ["es:ESHttpGet"]


def test_a_grant_creates_only_with_the_workspaces_tag_and_changes_only_what_carries_it():
    [e] = flow.needs(HLD)
    text = flow.grant(BASE, e)
    assert flow.grant(text, e) == text  # granted once
    infra = {s["Sid"]: s for pol in ca.load(text)["Resources"]["ProductInfraRole"]["Properties"]["Policies"]
             for s in pol["PolicyDocument"]["Statement"]}
    assert infra["SvcProductSearchCreate"]["Action"] == ["es:CreateDomain", "es:AddTags"]
    assert infra["SvcProductSearchCreate"]["Condition"] == {
        "StringEquals": {"aws:RequestTag/valxel:workspace": "WorkspaceId"}}
    assert infra["SvcProductSearchLook"]["Action"] == ["es:DescribeDomain"] and "Condition" not in infra[
        "SvcProductSearchLook"]
    assert infra["SvcProductSearchChange"]["Condition"] == {
        "StringEquals": {"aws:ResourceTag/valxel:workspace": "WorkspaceId"}}
    found = ca.review(BASE, text)
    [careful] = [f for f in found if f.careful]  # only the data read needs a careful look
    assert "es:ESHttpGet" in careful.what and "reads data" in careful.why


def test_the_repository_is_set_up_with_each_accounts_copy_locked_and_the_gates_approvers_as_reviewers():
    svc = services()
    got = flow.setup(svc, STATE, svc.snapshot("SHP"), svc.snapshot("SHP").product.runtime["cloud"])
    assert got["request"] == {"result": "created"}
    files = {p: c for (r, b, p), c in svc.github.files.items() if r == REPO and b == "main"}
    assert ca.locked_values(files["aws/prod.yaml"])["CloudAccessEnvironment"] == "cloud-access-prod"
    assert files[".github/workflows/cloud-access.yml"] == flow.WORKFLOW_TEXT.read_text()
    envs = svc.github.repos[REPO]["environments"]
    assert envs["cloud-access-nonprod"]["reviewers"] == [{"type": "User", "id": 7}]
    assert envs["cloud-access-prod"]["reviewers"] == [{"type": "Team", "id": 99}]
    assert envs["cloud-access-prod"]["variables"]["UPLOAD_ROLE_ARN"] == \
        f"arn:aws:iam::{PROD}:role/valxel/valxel-acme-upload"


def test_a_stack_without_the_repository_set_waits_for_a_person():
    svc = services(Stacks(ready=False))
    got = flow.setup(svc, STATE, svc.snapshot("SHP"), svc.snapshot("SHP").product.runtime["cloud"])
    assert any(f"CloudAccessRepo={REPO} and CloudAccessEnvironment=cloud-access-prod" in w for w in got["waiting"])
    assert REPO not in svc.github.repos


def test_the_worker_creates_only_the_repository_an_approved_g4_stands_behind():
    svc = services()
    p = {"workspace": WS, "repo": REPO, "product_id": "SHP", "backed_by": "SHP-FEAT-7",
         "files": {"aws/nonprod.yaml": copy("cloud-access-nonprod"), "aws/prod.yaml": copy("cloud-access-prod"),
                   ".github/workflows/cloud-access.yml": flow.WORKFLOW_TEXT.read_text()}}
    approved = {**STATE, "gate_decisions": [{"gate": "g4", "decision": "approve"}]}
    engine = SimpleNamespace(services=svc, _state=lambda tid: approved if tid == "SHP-FEAT-7" else None)
    assert flow.why_not(engine, p) == ""
    assert "no approved G4" in flow.why_not(engine, {**p, "backed_by": "SHP-FEAT-8"})
    assert "isn't acme's cloud-access repository" in flow.why_not(engine, {**p, "repo": "acme/other"})
    extra = {**p, "files": {**p["files"], ".github/workflows/evil.yml": "on: push"}}
    assert "nothing else" in flow.why_not(engine, extra)
    tampered = {**p, "files": {**p["files"], ".github/workflows/cloud-access.yml": "name: cloud-access\n"}}
    assert "isn't the platform's" in flow.why_not(engine, tampered)
    swapped = {**p, "files": {**p["files"], "aws/prod.yaml": copy("cloud-access-nonprod")}}
    assert "isn't locked" in flow.why_not(engine, swapped)


def test_the_change_is_proposed_once_with_its_review_and_merged_after_g4():
    svc = services()
    for env, path in (("cloud-access-nonprod", "aws/nonprod.yaml"), ("cloud-access-prod", "aws/prod.yaml")):
        svc.github.files[(REPO, "main", path)] = copy(env)
    snap = svc.snapshot("SHP")
    svc.artifacts = SimpleNamespace(load=lambda ref: HLD)
    got = flow.propose(svc, STATE, snap, HLD)
    assert got["status"] == "proposed" and "**1 change(s) need a careful look**" in got["review"]
    assert flow.propose(svc, STATE, snap, HLD)["number"] == got["number"]  # the same pull request
    state = {**STATE, "gate_decisions": [{"gate": "g4", "decision": "approve", "approver": "asha"}]}
    (node, _), _ = flow.make_node(svc, "nonprod", "provision")
    cmd = node(state)
    assert cmd.goto == "cloud_access_nonprod_wait"
    packet = cmd.update["cloud_access"]["wait"]
    assert (packet["wait"], packet["step"], packet["environment"]) == ("cloud_access", "apply", "cloud-access-nonprod")
    assert svc.github.prs[f"{REPO}#{got['number']}"]["merged_by"] == "asha"
    assert flow.propose(svc, STATE, snap, HLD)["status"] == "granted"  # main has it now
    assert flow.propose(svc, STATE, snap, "## Resources\n")["status"] == "none"


def test_nothing_to_do_or_not_aws_goes_straight_on():
    svc = services()
    svc.artifacts = SimpleNamespace(load=lambda ref: "## Resources\n")
    (node, _), _ = flow.make_node(svc, "nonprod", "provision")
    assert node(STATE).goto == "provision" and node(STATE).update["cloud_access"]["nonprod"] == "none"
    (prod, _), _ = flow.make_node(svc, "prod", "production_wait")
    assert prod(STATE).update["cloud_access"]["prod"] == "skipped"  # non-prod granted nothing for this feature


def _run(svc, run_id, *, event, status="completed", conclusion="success", title=""):
    run = {"id": run_id, "name": "cloud-access", "event": event, "status": status, "conclusion": conclusion,
           "display_title": title}
    return run


def test_the_watcher_applies_a_run_only_once_github_says_it_was_approved_and_finished():
    stacks = Stacks()
    svc = services(stacks)
    new = flow.grant(copy("cloud-access-nonprod"), flow.needs(HLD)[0])
    svc.github.files[(REPO, "abc123", "aws/nonprod.yaml")] = new
    svc.github.get_file = lambda repo, path, ref: svc.github.files.get((repo, ref or "main", path))
    np = stacks.by[NONPROD]
    np.applied, np.uploaded = copy("cloud-access-nonprod"), new
    np.changes = [{"logical_id": "ProductInfraRole", "action": "Modify", "replacement": "False"}]
    packet = {"wait": "cloud_access", "step": "apply", "product_id": "SHP", "feature_id": "SHP-FEAT-7",
              "environment": "cloud-access-nonprod", "repo": REPO, "commit": "abc123"}
    assert flow.check(svc, packet) is None  # no run yet
    svc.github.actions[(REPO, "abc123")] = [_run(svc, 5, event="push", status="waiting", conclusion="")]
    assert flow.check(svc, packet) is None  # waiting for the approval in GitHub
    svc.github.actions[(REPO, "abc123")] = [_run(svc, 5, event="push", conclusion="failure")]
    assert flow.check(svc, packet)["status"] == "failure"
    svc.github.actions[(REPO, "abc123")] = [_run(svc, 5, event="push")]
    svc.github.approvals[(REPO, 5)] = {"head_sha": "abc123", "head_branch": "main",
                                       "approvals": [{"login": "asha", "state": "approved",
                                                      "environments": ["cloud-access-nonprod"]}]}
    assert flow.check(svc, packet) == {"status": "success", "applied": "applied"}
    assert [a["action"] for a in svc.workspaces.store.audit_log(WS)[:2]] == ["cloud_access.applied",
                                                                             "cloud_access.apply"]
    assert any(s["context"] == "cloud-access / nonprod" and s["sha"] == "abc123" for s in svc.github.statuses)


def test_an_approval_by_someone_not_a_linked_approver_applies_nothing():
    stacks = Stacks()
    svc = services(stacks)
    svc.github.files[(REPO, "abc123", "aws/nonprod.yaml")] = copy("cloud-access-nonprod")
    svc.github.get_file = lambda repo, path, ref: svc.github.files.get((repo, ref or "main", path))
    svc.github.actions[(REPO, "abc123")] = [_run(svc, 5, event="push")]
    svc.github.approvals[(REPO, 5)] = {"head_sha": "abc123", "head_branch": "main",
                                       "approvals": [{"login": "mallory", "state": "approved",
                                                      "environments": ["cloud-access-nonprod"]}]}
    got = flow.check(svc, {"wait": "cloud_access", "step": "apply", "product_id": "SHP", "feature_id": "SHP-FEAT-7",
                           "environment": "cloud-access-nonprod", "repo": REPO, "commit": "abc123"})
    assert got["status"] == "failure" and "isn't a linked G4 approver" in got["reason"]
    assert not [c for c in stacks.by[NONPROD].calls if c[0] == "execute"]


def test_g6_starts_the_prod_run_once_for_the_commit_non_prod_applied():
    svc = services()
    state = {**STATE, "cloud_access": {"nonprod": "applied", "commit": "c" * 40}}
    (node, _), _ = flow.make_node(svc, "prod", "production_wait")
    cmd = node(state)
    assert cmd.goto == "cloud_access_prod_wait"
    assert svc.github.workflow_dispatches == [{"repo": REPO, "workflow": "cloud-access.yml", "ref": "main",
                                               "inputs": {"commit": "c" * 40}}]
    svc.github.actions[(REPO, "workflow_dispatch")] = [
        _run(svc, 9, event="workflow_dispatch", status="waiting", title=f"cloud-access {'c' * 40}")]
    node(state)
    assert len(svc.github.workflow_dispatches) == 1  # already started: not again
    assert node({**state, "cloud_access": {**state["cloud_access"], "prod": "applied"}}).goto == "production_wait"


@pytest.mark.parametrize("got,goto,status", [({"status": "success"}, "production_wait", "applied"),
                                              ({"status": "failure", "reason": "no"}, "cloud_access_prod", None)])
def test_the_wait_node_moves_on_only_after_an_apply(monkeypatch, got, goto, status):
    monkeypatch.setattr(flow, "interrupt", lambda packet: got)
    _, (wait, _) = flow.make_node(services(), "prod", "production_wait")
    cmd = wait({**STATE, "cloud_access": {"nonprod": "applied", "wait": {"step": "apply"}}})
    assert cmd.goto == goto and cmd.update["cloud_access"].get("prod") == status


def test_sha():  # the runner names versions by content
    assert hashlib.sha256(b"x").hexdigest() == ca.Version("w", "a", "r", "cloud-access-nonprod", "c", "x", "").sha256
