"""Reaching a customer's Google Cloud project (CloudAccounts; tracker CP-202).

The connect template (deploy/gcp-connect) makes two service accounts in the customer's project,
`valxel-deploy` and `valxel-agents`, and lets Valxel's own service account (VALXEL_GCP_SERVICE_ACCOUNT,
the identity the tool runs as through GKE Workload Identity, or Workload Identity Federation from
elsewhere) impersonate each, for 15 minutes at a time, for one job.

Google Cloud has no external ID, so the template writes the workspace and a fingerprint of its
external ID (`connect_label`) into each account's description, and `check` reads them back through
the account itself: a project set up for one workspace can't be claimed by another (the confused
deputy), because the other workspace's fingerprint doesn't match.

ADR 0014 (fix 9): each workspace has its own service account, `vx-ws-<hash>` in a project that holds
only those (VALXEL_GCP_WORKSPACE_PROJECT), and the customer's template grants the token creator role
to that account alone. The tool reaches a customer's account in two hops, in one call: its own
identity, then the workspace's account (`delegates`), then the customer's. Google checks each link,
so a call made for workspace B into workspace A's project is refused by Google, whatever the tool's
code does. Choosing the workspace is the caller's: it is never derived from the project.

Connections made before (the template granted the tool's own account) keep working through the old
path until the customer applies the template again; the hourly check says they're out of date.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

JOBS = ("deploy", "agents")
SCOPES = ["https://www.googleapis.com/auth/cloud-platform"]
PROJECT = re.compile(r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")
REPO = "https://github.com/valxel-platform/agentic-sdlc"


def connect_label(external_id: str) -> str:
    """What the template writes for the workspace's external ID: a fingerprint, not the ID."""
    return hashlib.sha256(external_id.encode()).hexdigest()[:40]


def description(workspace: str, external_id: str) -> str:
    return f"valxel workspace={workspace} connect={connect_label(external_id)}"


def workspace_account(workspace: str, project: str) -> str:
    """The workspace's own service account (ADR 0014): its name from the workspace id alone, so no
    caller ever names one. 18 characters, as Google's 6-30 allow."""
    if not workspace:
        raise ValueError("a Google Cloud token needs the workspace it's for")
    return f"vx-ws-{hashlib.sha256(workspace.encode()).hexdigest()[:12]}@{project}.iam.gserviceaccount.com"


def impersonated_token(source_account: str, target: str, lifetime: int = 900,
                       delegates: tuple[str, ...] = ()) -> str:
    """An access token for `target`, made by the tool's own credentials (the 'gcp' extra), through
    `delegates` in order: Google checks that each may create tokens for the next."""
    import google.auth
    import google.auth.transport.requests
    from google.auth import impersonated_credentials

    source, _ = google.auth.default(scopes=SCOPES)
    creds = impersonated_credentials.Credentials(source_credentials=source, target_principal=target,
                                                 target_scopes=SCOPES, lifetime=lifetime,
                                                 delegates=list(delegates) or None)
    creds.refresh(google.auth.transport.requests.Request())  # type: ignore[no-untyped-call]
    return str(creds.token)


def create_account(project: str, account_id: str, workspace: str, token: str) -> dict:
    """Make the workspace's account in the workspaces project; 409 when it exists already."""
    url = f"https://iam.googleapis.com/v1/projects/{quote(project)}/serviceAccounts"
    body = {"accountId": account_id, "serviceAccount": {"displayName": f"valxel {workspace}"[:100],
                                                        "description": f"valxel workspace={workspace}"}}
    req = Request(url, data=json.dumps(body).encode(), method="POST",
                  headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    with urlopen(req, timeout=15) as resp:  # noqa: S310 - iam.googleapis.com
        return json.loads(resp.read())


def own_token() -> str:
    """The tool's own access token (the 'gcp' extra), for the workspaces project."""
    import google.auth
    import google.auth.transport.requests

    creds, _ = google.auth.default(scopes=SCOPES)
    creds.refresh(google.auth.transport.requests.Request())  # type: ignore[no-untyped-call]
    return str(creds.token)


def read_account(email: str, token: str) -> dict:
    """The service account's own record, read with its own token."""
    url = f"https://iam.googleapis.com/v1/projects/-/serviceAccounts/{quote(email)}"
    with urlopen(Request(url, headers={"Authorization": f"Bearer {token}"}), timeout=15) as resp:
        return json.loads(resp.read())


def gcp_reason(exc: Exception, job: str, project: str) -> str:
    text = str(exc)
    if "403" in text or "PERMISSION_DENIED" in text or "iam.serviceAccounts.getAccessToken" in text:
        return (f"Valxel can't act as the {job} account in {project}: the connect template hasn't been applied "
                "there (or was removed), or it named another Valxel. Run it again from the connections page")
    if "404" in text or "NOT_FOUND" in text:
        return f"There is no valxel-{job} service account in {project}: apply the connect template there first"
    return f"Checking the {job} account in {project} failed: {text[:200]}"


class GcpConnect:
    """Google Cloud's side of a workspace connection, the counterpart of AwsConnect."""

    def __init__(self, *, valxel_service_account: str, repo: str = REPO, workspace_project: str = "",
                 impersonate: Callable[..., str] | None = None,
                 read: Callable[[str, str], dict] | None = None,
                 create: Callable[[str, str, str, str], dict] | None = None,
                 own: Callable[[], str] | None = None) -> None:
        self.valxel_service_account, self.repo = valxel_service_account, repo
        self.grafana_service_account = ""  # the tools cluster's Grafana, which may read metrics (optional)
        # Where the workspaces' own accounts live (ADR 0014); "" = not yet: the old single-account path.
        self.workspace_project = workspace_project
        self._impersonate = impersonate or impersonated_token
        self._read = read or read_account
        self._create = create or create_account
        self._own = own or own_token

    @classmethod
    def from_env(cls, env: Any = None) -> GcpConnect | None:
        env = env if env is not None else os.environ
        sa = env.get("VALXEL_GCP_SERVICE_ACCOUNT", "")
        if not sa:
            return None
        made = cls(valxel_service_account=sa, repo=env.get("VALXEL_GCP_CONNECT_REPO") or REPO,
                   workspace_project=env.get("VALXEL_GCP_WORKSPACE_PROJECT", "").strip())
        made.grafana_service_account = env.get("VALXEL_GRAFANA_GCP_SERVICE_ACCOUNT", "").strip()
        return made
        
    @staticmethod
    def roles(workspace: str, account: str) -> dict[str, str]:
        return {job: f"valxel-{job}@{account}.iam.gserviceaccount.com" for job in JOBS}

    def for_workspace(self, workspace: str) -> str:
        """The account the customer's template trusts for this workspace: its own (ADR 0014), or,
        before the workspaces project is set up, the tool's."""
        if not self.workspace_project:
            return self.valxel_service_account
        return workspace_account(workspace, self.workspace_project)

    def ensure_account(self, workspace: str) -> str:
        """Make the workspace's account if it isn't there, in the workspaces project, which holds
        nothing else: the tool may create accounts and tokens there and nowhere else (ADR 0014)."""
        email = self.for_workspace(workspace)
        if not self.workspace_project:
            return email
        account_id = email.split("@", 1)[0]
        try:
            self._create(self.workspace_project, account_id, workspace, self._own())
        except Exception as exc:  # 409: there already; anything else: say so on the connections page
            if getattr(exc, "code", 0) != 409:
                from ...connections import ConnectionError_

                raise ConnectionError_(f"Couldn't make {workspace}'s Google service account ({type(exc).__name__}): "
                                       "try again, or ask Valxel's operators") from exc
        return email

    def launch_url(self, workspace: str, *, external_id: str, mode: str, region: str) -> str:
        """Cloud Shell, with the connect template open and its walkthrough beside it."""
        q = urlencode({"cloudshell_git_repo": self.repo, "cloudshell_workspace": "deploy/gcp-connect",
                       "cloudshell_tutorial": "TUTORIAL.md", "show": "ide,terminal"})
        return f"https://shell.cloud.google.com/cloudshell/editor?{q}"

    def command(self, workspace: str, *, external_id: str, mode: str, region: str,
                project: str = "") -> str:
        """What to run in that shell: the template, with this workspace's values (and the project, when
        Valxel knows which one: a new product's, from inception). The account it trusts is the
        workspace's own."""
        args = {"project": project or "YOUR_PROJECT_ID", "workspace": workspace,
                "connect_label": connect_label(external_id),
                "mode": mode, "region": region, "valxel_service_account": self.for_workspace(workspace)}
        if self.grafana_service_account:
            args["valxel_grafana_service_account"] = self.grafana_service_account
        return "terraform init && terraform apply " + " ".join(f"-var {k}={v}" for k, v in args.items())

    def _token_for(self, workspace: str, target: str) -> tuple[str, bool]:
        """A token for `target` through the workspace's account; (token, legacy) where legacy means
        the project still trusts the tool's own account (made before ADR 0014)."""
        via = self.for_workspace(workspace)
        if via == self.valxel_service_account:
            return self._impersonate(self.valxel_service_account, target), False
        try:
            return self._impersonate(self.valxel_service_account, target, delegates=(via,)), False
        except Exception as exc:
            if not _denied(exc):
                raise
            # An old connection: the customer's template still trusts the tool's account.
            return self._impersonate(self.valxel_service_account, target), True

    def token(self, account: str, job: str, *, workspace: str) -> str:
        """A 15-minute token for one job in the project, for `workspace`'s work: the caller says which
        workspace, from the person's sign-in, the session or the product's registry entry, never
        from the project."""
        return self._token_for(workspace, self.roles("", account)[job])[0]

    def check(self, workspace: str, *, account: str, external_id: str) -> dict:
        from ...connections import ConnectionError_

        if not PROJECT.match(account or ""):
            raise ConnectionError_("A Google Cloud project ID is 6 to 30 lowercase letters, digits and hyphens")
        want = description(workspace, external_id)
        legacy = False
        for job, email in self.roles(workspace, account).items():
            try:
                token, old = self._token_for(workspace, email)
                got = self._read(email, token)
            except Exception as exc:
                raise ConnectionError_(gcp_reason(exc, job, account)) from exc
            legacy = legacy or old
            if str(got.get("description") or "").strip() != want:
                raise ConnectionError_(f"The {job} account in {account} was set up for another workspace, or with "
                                       "an old link: apply the connect template again from this workspace's page")
        roles = self.roles(workspace, account)
        return {"account_id": account, "deploy_role": roles["deploy"], "agents_role": roles["agents"],
                **({"legacy": True} if legacy else {})}


def _denied(exc: Exception) -> bool:
    text = str(exc)
    return "403" in text or "PERMISSION_DENIED" in text or "getAccessToken" in text
