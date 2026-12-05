"""ADR 0014 (fix 9): on Google Cloud the tool reaches a workspace's projects as that workspace's own
service account, so Google refuses a call made for workspace B into workspace A's project, even
when the tool's code names the wrong project. Choosing the workspace is the caller's; the account's
name comes from the workspace id alone."""

import re
from pathlib import Path

import pytest

from valxel_sdlc.cloud.gcp import accounts as gcp_accounts
from valxel_sdlc.cloud.gcp.accounts import GcpConnect, description, workspace_account
from valxel_sdlc.connections import ConnectionError_

TOOL = "valxel-sdlc@valxel-tools.iam.gserviceaccount.com"
WS_PROJECT = "valxel-workspaces"
SRC = Path(gcp_accounts.__file__).resolve().parents[2]


class Google:
    """IAM as Google answers it: each customer account lists who may make its tokens; each
    workspace account in the workspaces project lets the tool make its tokens (project-wide)."""

    def __init__(self):
        self.trusts: dict[str, str] = {}  # customer account -> the account it trusts
        self.descriptions: dict[str, str] = {}
        self.created: list[str] = []
        self.calls: list[tuple] = []

    def connect(self, workspace, project, ext, trusts):
        for email in GcpConnect.roles(workspace, project).values():
            self.trusts[email], self.descriptions[email] = trusts, description(workspace, ext)

    def impersonate(self, source, target, delegates=()):
        self.calls.append((source, target, tuple(delegates)))
        assert source == TOOL
        chain = [*delegates]
        for hop in chain:  # the tool may make tokens for any account in the workspaces project
            if not hop.endswith(f"@{WS_PROJECT}.iam.gserviceaccount.com") or hop.split("@")[0] not in self.created:
                raise RuntimeError("403 PERMISSION_DENIED: iam.serviceAccounts.getAccessToken")
        caller = chain[-1] if chain else source
        if self.trusts.get(target) != caller:
            raise RuntimeError("403 PERMISSION_DENIED: iam.serviceAccounts.getAccessToken")
        return f"token:{caller}>{target}"

    def read(self, email, token):
        return {"email": email, "description": self.descriptions[email]}

    def create(self, project, account_id, workspace, token):
        assert project == WS_PROJECT and token == "own"
        if account_id in self.created:
            raise type("HTTPError", (Exception,), {"code": 409})("409 already exists")
        self.created.append(account_id)
        return {"email": f"{account_id}@{project}.iam.gserviceaccount.com"}


@pytest.fixture
def google():
    return Google()


def connect(google, **kw):
    return GcpConnect(valxel_service_account=TOOL, workspace_project=WS_PROJECT, impersonate=google.impersonate,
                      read=google.read, create=google.create, own=lambda: "own", **kw)


def test_the_account_is_named_from_the_workspace_alone():
    a = workspace_account("acme", WS_PROJECT)
    assert a == workspace_account("acme", WS_PROJECT) != workspace_account("other", WS_PROJECT)
    assert re.fullmatch(r"vx-ws-[0-9a-f]{12}@valxel-workspaces\.iam\.gserviceaccount\.com", a)
    assert 6 <= len(a.split("@")[0]) <= 30
    with pytest.raises(ValueError):
        workspace_account("", WS_PROJECT)


def test_the_template_trusts_the_workspaces_own_account(google):
    gc = connect(google)
    email = gc.ensure_account("acme")
    assert email == workspace_account("acme", WS_PROJECT) and google.created == [email.split("@")[0]]
    assert gc.ensure_account("acme") == email  # already there: fine
    cmd = gc.command("acme", external_id="ext-a", mode="lite", region="us-east1", project="acme-prod")
    assert f"-var valxel_service_account={email}" in cmd and TOOL not in cmd


def test_google_refuses_workspace_b_in_workspace_as_project(google):
    gc = connect(google)
    a_acct, b_acct = gc.ensure_account("acme"), gc.ensure_account("bravo")
    google.connect("acme", "acme-prod", "ext-a", trusts=a_acct)
    google.connect("bravo", "bravo-prod", "ext-b", trusts=b_acct)
    assert gc.token("acme-prod", "deploy", workspace="acme").startswith(f"token:{a_acct}>")
    # The tool's code names acme's project while working for bravo: Google says no.
    with pytest.raises(RuntimeError, match="PERMISSION_DENIED"):
        gc.token("acme-prod", "deploy", workspace="bravo")
    assert any(c[2] == (b_acct,) for c in google.calls)  # it went as bravo's account first


def test_a_token_always_names_its_workspace(google):
    gc = connect(google)
    with pytest.raises(TypeError):
        gc.token("acme-prod", "deploy")  # type: ignore[call-arg]
    with pytest.raises(ValueError):
        gc.token("acme-prod", "deploy", workspace="")


def test_an_old_connection_keeps_working_and_is_flagged(google):
    gc = connect(google)
    gc.ensure_account("acme")
    google.connect("acme", "acme-prod", "ext-a", trusts=TOOL)  # applied before ADR 0014
    got = gc.check("acme", account="acme-prod", external_id="ext-a")
    assert got["legacy"] is True
    agents = "valxel-agents@acme-prod.iam.gserviceaccount.com"
    assert gc.token("acme-prod", "agents", workspace="acme") == f"token:{TOOL}>{agents}"


def test_a_new_connection_checks_out_without_the_flag(google):
    gc = connect(google)
    google.connect("acme", "acme-prod", "ext-a", trusts=gc.ensure_account("acme"))
    got = gc.check("acme", account="acme-prod", external_id="ext-a")
    assert "legacy" not in got and got["deploy_role"] == "valxel-deploy@acme-prod.iam.gserviceaccount.com"
    with pytest.raises(ConnectionError_, match="another workspace"):
        gc.check("acme", account="acme-prod", external_id="someone-elses")


def test_a_failure_making_the_account_is_said_plainly(google):
    def broken(*a):
        raise RuntimeError("500 backend error")

    gc = connect(google)
    gc._create = broken
    with pytest.raises(ConnectionError_, match="Couldn't make acme's Google service account"):
        gc.ensure_account("acme")


def test_before_the_workspaces_project_is_set_up_the_old_path_holds(google):
    gc = GcpConnect(valxel_service_account=TOOL, impersonate=google.impersonate, read=google.read)
    assert gc.for_workspace("acme") == TOOL and gc.ensure_account("acme") == TOOL
    assert GcpConnect.from_env({"VALXEL_GCP_SERVICE_ACCOUNT": TOOL,
                                "VALXEL_GCP_WORKSPACE_PROJECT": WS_PROJECT}).workspace_project == WS_PROJECT


def test_no_other_code_names_a_workspace_account():
    """Check 3 of ADR 0014: one function names the account."""
    for path in SRC.rglob("*.py"):
        if path.name == "accounts.py" and path.parent.name == "gcp":
            continue
        text = path.read_text()
        assert "vx-ws-" not in text, f"{path} names a workspace account: use GcpConnect.for_workspace"
        assert "delegates=" not in text or path.name == "accounts.py", path
