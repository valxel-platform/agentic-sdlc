"""Connect stack versions after the first click (valxel_sdlc.cloud_access, ADR 0008 "Connect stack
versions"): a version is written in the customer's cloud-access repository, approved in GitHub by the
gate's approver, uploaded only by that repository's environment, and applied by Valxel only from the
account's own bucket. Valxel can't write a version, approve one, or apply one from anywhere else."""

import shutil
import subprocess
from pathlib import Path

import pytest

from valxel_sdlc import cloud_access as ca
from valxel_sdlc.integrations.github import StubGitHub
from valxel_sdlc.workspaces import InMemoryWorkspaceStore, WorkspaceError, Workspaces

STACK = (Path(__file__).resolve().parents[1] / "deploy" / "customer-stack.yaml").read_text()
WS, ACCOUNT, REGION = "acme", "111122223333", "us-east-2"
VALUES = {"ValxelAccountId": "999999999999", "ValxelPrincipalArn": "arn:aws:iam::999999999999:role/valxel-tool",
          "WorkspaceId": WS, "Mode": "full", "GrafanaPrincipalArn": "", "CloudAccessRepo": "acme/acme-cloud-access",
          "CloudAccessEnvironment": "cloud-access-nonprod", "GitHubOidcProviderArn": "", "AccessAnalyzerArn": ""}


def res():
    return ca.load(STACK)["Resources"]


def stmts(name):
    p = res()[name]["Properties"]
    return {s.get("Sid"): s for pol in p.get("Policies") or [] for s in pol["PolicyDocument"]["Statement"]}


# ------------------------------------------------------------------------------------ the stack

def test_valxel_applies_versions_only_from_the_bucket_only_as_the_execution_role_only_to_this_stack():
    s = stmts("UpdaterRole")
    create = s["ChangeSetsFromTheBucketOnly"]
    assert create["Action"] == "cloudformation:CreateChangeSet"
    assert create["Resource"].endswith(":stack/${AWS::StackName}/*")
    # No TemplateUrl (a template sent inline) fails StringLike, so it's refused.
    assert create["Condition"]["StringLike"] == {
        "cloudformation:TemplateUrl": "https://${CloudAccessBucket}.s3.${AWS::Region}.amazonaws.com/stacks/*"}
    assert create["Condition"]["StringEquals"] == {"cloudformation:RoleArn": "ExecutionRole.Arn"}
    assert "cloudformation:UpdateStack" not in str(s) and "s3:PutObject" not in str(s)
    assert s["PassOnlyTheExecutionRole"]["Condition"] == {
        "StringEquals": {"iam:PassedToService": "cloudformation.amazonaws.com"}}
    [trust] = res()["UpdaterRole"]["Properties"]["AssumeRolePolicyDocument"]["Statement"]
    assert trust["Condition"] == {"StringEquals": {"sts:ExternalId": "ExternalId",
                                                   "aws:PrincipalArn": "ValxelPrincipalArn"}}


def test_the_execution_role_is_cloudformations_alone_and_reaches_only_this_workspaces_resources():
    [trust] = res()["ExecutionRole"]["Properties"]["AssumeRolePolicyDocument"]["Statement"]
    assert trust["Principal"] == {"Service": "cloudformation.amazonaws.com"}
    for sid, s in stmts("ExecutionRole").items():
        resources = s["Resource"] if isinstance(s["Resource"], list) else [s["Resource"]]
        assert all("${WorkspaceId}" in r or "token.actions" in r or r == "CloudAccessBucket.Arn" for r in resources) \
            or s.get("Condition"), sid


def test_only_the_repositorys_one_environment_uploads_and_nobody_rewrites_a_version():
    r = res()["UploadRole"]
    assert r["Condition"] == "CloudAccess"
    [trust] = r["Properties"]["AssumeRolePolicyDocument"]["Statement"]
    assert trust["Action"] == "sts:AssumeRoleWithWebIdentity"
    assert trust["Condition"]["StringEquals"] == {
        "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
        "token.actions.githubusercontent.com:sub": "repo:${CloudAccessRepo}:environment:${CloudAccessEnvironment}"}
    assert stmts("UploadRole")["VersionsOnly"]["Action"] == "s3:PutObject"
    policy = {s["Sid"]: s for s in res()["CloudAccessBucketPolicy"]["Properties"]["PolicyDocument"]["Statement"]}
    assert policy["OnlyTheUploadRoleWrites"]["Effect"] == "Deny"
    assert "valxel-${WorkspaceId}-upload" in str(policy["OnlyTheUploadRoleWrites"]["Condition"])
    assert policy["VersionsAreKept"]["Effect"] == "Deny" and "Condition" not in policy["VersionsAreKept"]


def test_the_analyzer_and_the_product_infra_role():
    assert res()["AccessAnalyzer"]["Properties"]["Type"] == "ACCOUNT"
    assert "access-analyzer:ListFindings" in str(ca.load(STACK)["Resources"]["AgentsRole"])
    infra = res()["ProductInfraRole"]
    assert infra["Condition"] == "Full"
    principals = [s["Principal"] for s in infra["Properties"]["AssumeRolePolicyDocument"]["Statement"]]
    assert principals == [{"Service": "pods.eks.amazonaws.com"}]
    assert set(stmts("ProductInfraRole")) == {"Look"}  # services arrive in approved versions
    assert "ProductInfraRole.Arn" in stmts("DeployRoleFull")["PassOnlyThisStacksRoles"]["Resource"]


@pytest.mark.skipif(not shutil.which("cfn-lint"), reason="cfn-lint isn't installed")
def test_the_stack_and_a_rendered_copy_pass_cfn_lint(tmp_path):
    copy = tmp_path / "copy.yaml"
    copy.write_text(ca.render(STACK, VALUES))
    for f in (Path(__file__).resolve().parents[1] / "deploy" / "customer-stack.yaml", copy):
        got = subprocess.run(["cfn-lint", str(f)], capture_output=True, text=True, check=False)
        assert got.returncode == 0, got.stdout + got.stderr


# ----------------------------------------------------------------------------------- the copy

def test_a_rendered_copy_locks_the_accounts_settings_in_cloudformation():
    copy = ca.render(STACK, VALUES)
    assert ca.locked_values(copy) == VALUES
    assert "ExternalId" not in ca.locked_values(copy)  # only Valxel's tool role can use it anyway
    with pytest.raises(ca.CloudAccessError, match="characters"):
        ca.render(STACK, {**VALUES, "WorkspaceId": 'acme"]\n  Evil: x'})
    with pytest.raises(ca.CloudAccessError, match="Which Mode"):
        ca.render(STACK, {k: v for k, v in VALUES.items() if k != "Mode"})
    with pytest.raises(ca.CloudAccessError, match="Rules already"):
        ca.render(copy, VALUES)


# ------------------------------------------------------------------------------------- review

def _with(old: str, find: str, replace: str) -> str:
    assert find in old, find
    return old.replace(find, replace, 1)


BASE = ca.render(STACK, VALUES)
CREATE = "Action: [rds:CreateDBInstance, rds:CreateDBSubnetGroup,"


def adding(action: str) -> str:
    return _with(BASE, CREATE, f"Action: [{action}, rds:CreateDBInstance, rds:CreateDBSubnetGroup,")


def test_adding_tag_scoped_actions_is_plain_and_a_new_trust_or_data_read_needs_a_careful_look():
    plain = ca.review(BASE, adding("es:CreateDomain"))
    assert [(f.resource, f.careful) for f in plain] == [("CrossplaneRole", False)]
    assert "es:CreateDomain" in plain[0].what

    data = ca.review(BASE, adding("s3:GetObject"))
    assert data[0].careful and "reads data" in data[0].why

    power = ca.review(BASE, adding("iam:CreateUser"))
    assert power[0].careful and "IAM" in power[0].why

    trust = ca.review(BASE, _with(BASE, "{ Effect: Allow, Principal: { Service: pods.eks.amazonaws.com }, Action: "
                                        '["sts:AssumeRole", "sts:TagSession"] }',
                                  '{ Effect: Allow, Principal: { AWS: "arn:aws:iam::444455556666:root" }, Action: '
                                  '["sts:AssumeRole"] }'))
    assert any(f.careful and "who may use it" in f.what and "444455556666" in f.what for f in trust)


def test_a_limit_removed_or_a_locked_setting_moved_needs_a_careful_look():
    no_limit = ca.review(BASE, _with(BASE, '''          - Sid: VersionsAreKept
            Effect: Deny
            Principal: "*"
            Action: [s3:DeleteObject, s3:DeleteObjectVersion]
            Resource: !Sub "${CloudAccessBucket.Arn}/*"
''', ""))
    assert [(f.resource, f.careful) for f in no_limit] == [("CloudAccessBucketPolicy", True)]
    moved = ca.review(BASE, _with(BASE, '"arn:aws:iam::999999999999:role/valxel-tool"]',
                                  '"arn:aws:iam::999999999999:role/someone-else"]'))
    assert moved[0].resource == "Settings" and moved[0].careful
    assert ca.review(BASE, BASE) == [] and ca.summary([]).startswith("No change")
    assert ca.summary(no_limit).startswith("**1 change(s) need a careful look**")


# --------------------------------------------------------------------------------- who approved

def test_only_a_linked_approver_of_the_gate_counts():
    linked = [{"id": "m1", "github_login": "asha", "github_id": 7}]
    ok = lambda approvers, **kw: ca.approver_ok("Asha", approvers, linked=kw.get("linked", linked),  # noqa: E731
                                                groups=kw.get("groups", []), in_team=kw.get("team", lambda t, u: False))
    assert ok(["asha"])
    assert ok(["group:acme/architects"], groups=["acme/architects"])
    assert ok(["acme/platform"], team=lambda t, u: t == "acme/platform" and u == "asha")
    assert not ok(["idp:architects"])  # can't be checked against a GitHub account
    assert not ok(["ravi"])
    # Typed in, never confirmed by GitHub: doesn't count.
    assert not ok(["asha"], linked=[{"id": "m1", "github_login": "asha"}])
    assert not ok(["asha"], linked=[])


def test_a_run_must_be_on_main_and_approved_for_its_environment():
    gh = StubGitHub()
    gh.files[("acme/acme-cloud-access", "abc123", "aws/nonprod.yaml")] = BASE
    gh.approvals[("acme/acme-cloud-access", 5)] = {"head_sha": "abc123", "head_branch": "main", "approvals": [
        {"login": "asha", "state": "approved", "environments": ["cloud-access-prod"]}]}
    kw = dict(repo="acme/acme-cloud-access", run_id=5, path="aws/nonprod.yaml", environment="cloud-access-nonprod",
              workspace=WS, account=ACCOUNT, region=REGION)
    with pytest.raises(ca.CloudAccessError, match="Nobody has approved cloud-access-nonprod"):
        ca.from_run(gh, **kw)
    gh.approvals[("acme/acme-cloud-access", 5)]["approvals"][0]["environments"] = ["cloud-access-nonprod"]
    gh.get_file = lambda repo, path, ref: gh.files.get((repo, ref, path))
    v = ca.from_run(gh, **kw)
    assert (v.approved_by, v.commit, v.text) == ("asha", "abc123", BASE)
    assert v.url("b") == f"https://b.s3.{REGION}.amazonaws.com/stacks/{v.sha256}.yaml"
    # A prod run started at G6 names the commit non-prod applied; that's the file read.
    commit = "f" * 40
    gh.files[("acme/acme-cloud-access", commit, "aws/nonprod.yaml")] = NEW
    gh.approvals[("acme/acme-cloud-access", 5)]["display_title"] = f"cloud-access {commit}"
    assert ca.from_run(gh, **kw).text == NEW
    gh.approvals[("acme/acme-cloud-access", 5)]["head_branch"] = "evil"
    with pytest.raises(ca.CloudAccessError, match="not main"):
        ca.from_run(gh, **kw)


# ---------------------------------------------------------------------------------------- apply

class FakeStack:
    def __init__(self, applied: str, uploaded: str):
        self.applied, self.uploaded, self.calls = applied, uploaded, []
        self.changes: list[dict] | None = None
        self.final = "UPDATE_COMPLETE"
        self.reason = ""
        self.bucket_name = "valxel-acme-cloudaccessbucket-1a2b3c"

    def bucket(self, stack):
        return self.bucket_name

    def object_sha256(self, bucket, key):
        import hashlib

        self.calls.append(("read", bucket, key))
        return hashlib.sha256(self.uploaded.encode()).hexdigest()

    def current_template(self, stack):
        return self.applied

    def current_parameters(self, stack):
        return [*VALUES, "ExternalId"]

    def create_change_set(self, stack, name, url, params, role_arn):
        self.calls.append(("create", stack, url, role_arn, tuple(p["ParameterKey"] for p in params)))

    def describe_change_set(self, stack, name):
        if self.reason:
            return {"status": "FAILED", "reason": self.reason, "changes": []}
        return {"status": "CREATE_COMPLETE", "reason": "", "changes": self.changes or []}

    def execute_change_set(self, stack, name):
        self.calls.append(("execute", name))

    def delete_change_set(self, stack, name):
        self.calls.append(("delete", name))

    def stack_status(self, stack):
        return self.final


NEW = adding("es:CreateDomain")


def version(text=NEW, by="asha"):
    return ca.Version(workspace=WS, account=ACCOUNT, region=REGION, environment="cloud-access-nonprod",
                      commit="abc123def456", text=text, approved_by=by)


def test_an_approved_version_is_applied_from_the_bucket_as_the_execution_role():
    stack = FakeStack(BASE, NEW)
    stack.changes = [{"logical_id": "CrossplaneRole", "action": "Modify", "replacement": "False"}]
    got = ca.apply(stack, version(), approver_allowed=True, sleep=lambda s: None)
    assert got["status"] == "applied"
    create = next(c for c in stack.calls if c[0] == "create")
    assert create[2] == f"https://{stack.bucket_name}.s3.{REGION}.amazonaws.com/stacks/{version().sha256}.yaml"
    assert create[3] == f"arn:aws:iam::{ACCOUNT}:role/valxel/valxel-acme-cloudformation"
    assert "ExternalId" in create[4]  # every setting keeps its value; the copy's Rules check the locked ones
    assert ("execute", got["change_set"]) in stack.calls


@pytest.mark.parametrize("setup,why", [
    (lambda s, kw: kw.update(approver_allowed=False), "isn't a linked G4 approver"),
    (lambda s, kw: setattr(s, "uploaded", BASE + "\n# something else\n"), "isn't the approved commit's"),
    (lambda s, kw: setattr(s, "changes", [{"logical_id": "CrossplaneRole", "action": "Modify", "replacement": "True"}]),
     "would be replaced"),
    (lambda s, kw: setattr(s, "changes", [{"logical_id": "WorkloadBoundary", "action": "Modify",
                                           "replacement": "False"}]),
     "doesn't say so"),
    (lambda s, kw: setattr(s, "changes", [{"logical_id": "StateBucket", "action": "Remove", "replacement": ""}]),
     "would be removed"),
    (lambda s, kw: setattr(s, "reason", "Rules: LockedSettings failed"), "refused the version"),
    (lambda s, kw: setattr(s, "bucket_name", ""), "older than version 6"),
])
def test_anything_unexpected_applies_nothing(setup, why):
    stack = FakeStack(BASE, NEW)
    kw = {"approver_allowed": True}
    setup(stack, kw)
    with pytest.raises(ca.CloudAccessError, match=why):
        ca.apply(stack, version(), sleep=lambda s: None, **kw)
    assert not [c for c in stack.calls if c[0] == "execute"]


def test_a_failed_update_says_cloudformation_put_it_back_and_nothing_to_do_is_fine():
    stack = FakeStack(BASE, NEW)
    stack.changes = [{"logical_id": "CrossplaneRole", "action": "Modify", "replacement": "False"}]
    stack.final = "UPDATE_ROLLBACK_COMPLETE"
    with pytest.raises(ca.CloudAccessError, match="put the stack back"):
        ca.apply(stack, version(), approver_allowed=True, sleep=lambda s: None)
    same = FakeStack(BASE, BASE)
    assert ca.apply(same, version(BASE), approver_allowed=True, sleep=lambda s: None)["status"] == "unchanged"


# --------------------------------------------------------------------------------- linking GitHub

def test_a_person_links_their_own_github_account_once_and_cant_take_anothers():
    ws = Workspaces(InMemoryWorkspaceStore(), {})
    ws.create(WS, name="Acme", actor="valxel", owner={"name": "Asha", "email": "asha@acme.test"})
    ws.create("globex", name="Globex", actor="valxel", owner={"name": "Asha", "email": "asha@acme.test"})
    [got, _] = ws.link_github(login="asha@acme.test", email="asha@acme.test", github_login="asha-gh", github_id=7)
    assert (got["github_login"], got["github_id"]) == ("asha-gh", 7)
    assert {m["workspace"] for m in ws.memberships("asha-gh")} == {WS, "globex"}
    assert ws.store.audit_log(WS)[0]["action"] == "member.link_github"
    ws.invite(WS, {"email": "ravi@acme.test"}, role="member", actor="asha")
    ravi = next(m for m in ws.members(WS) if m["email"] == "ravi@acme.test")
    ws.store.put("member", WS, ravi["id"], {**ws.store.get("member", WS, ravi["id"]), "status": "active"})
    with pytest.raises(WorkspaceError, match="already another member's"):
        ws.link_github(login="ravi@acme.test", email="ravi@acme.test", github_login="asha-gh", github_id=7)
    with pytest.raises(WorkspaceError, match="didn't say which account"):
        ws.link_github(login="ravi@acme.test", email="ravi@acme.test", github_login="", github_id=0)
