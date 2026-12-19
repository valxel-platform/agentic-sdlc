"""A workspace's connections to its tools (the sign-in design, A5 and A6).

Each tool connects through the vendor's own consent screen, when a step first needs it, and only
an admin connects. A connection records what Valxel can reach, who connected it and when it last
worked; the connections page shows every tool, connected or not.

GitHub connects by installing Valxel's two GitHub Apps, one after the other: Delivery (code, pull
requests, checks, security alerts; no admin rights) and Provisioning (creating repos and setting
their rules, signed only by the provisioning worker). Several installations per workspace are fine
(an org and a founder's personal account). Valxel stores no GitHub secret: the Apps sign through
KMS or a key file, and a connection is just the installation's record.

An install is verified as the person who made it: GitHub hands back a code during installation
(the App's "Request user authorization (OAuth) during installation"), Valxel exchanges it for that
person's short-lived token, and the installation must be among the ones GitHub says they can see.
Otherwise anyone could pass another customer's installation id and attach it to their workspace.
The token is used for those two reads and dropped.

Health: every hour, one cheap read per connection (the Delivery App's view of its installation).
A failure turns the row to Needs attention and emails the workspace's admins once, in plain words.
A self-serve workspace's feature waits for its GitHub connection before work that needs the repos
("Waiting for: connect GitHub"), and carries on by itself once it's there.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import time
from dataclasses import dataclass
from typing import Callable
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, build_opener

log = logging.getLogger(__name__)

STATUSES = ("connected", "needs_attention", "not_connected")


@dataclass(frozen=True)
class Tool:
    id: str
    name: str
    asked_when: str
    grants: str
    revoke: str
    available: bool = False  # can be connected from the page today


TOOLS: tuple[Tool, ...] = (
    Tool("github", "GitHub", "Sign-up, before the first product",
         "Code, pull requests, checks and security alerts on the repos you choose; no admin rights",
         "Uninstall the Valxel App in GitHub (Settings, GitHub Apps), or Disconnect here", available=True),
    Tool("github-provisioning", "GitHub, repo creation", "Sign-up, right after GitHub",
         "Creating repos and setting their rules; used only by the provisioning worker, after a gate approves",
         "Uninstall it in GitHub; Valxel then lists the repos for you to create", available=True),
    Tool("aws", "AWS", "Go-live, in lite or full mode",
         "A role Valxel assumes with your workspace's external ID, scoped to the mode, and a read-only role for agents",
         "Delete the CloudFormation stack", available=True),
    Tool("gcp", "Google Cloud", "Go-live, in lite or full mode",
         "Two service accounts Valxel impersonates for 15 minutes at a time: one scoped to the mode, and a "
         "read-only one for agents, costs and inventory",
         "terraform destroy in the connect template's folder, or delete the valxel-* service accounts",
         available=True),
    Tool("azure", "Azure", "Go-live, in lite or full mode",
         "Two managed identities Valxel signs in as through a federated credential (no secrets): one with roles "
         "scoped to the mode, and a read-only one for agents, costs and inventory",
         "Delete the valxel resource group in the subscription (its identities and their role assignments go "
         "with it)", available=True),
    Tool("jira", "Jira", "Only if you pick Jira as the tracker",
         "Read and write issues on the Jira site you choose, as the person who connected it",
         "Remove Valxel under Connected apps in your Atlassian account, or Disconnect here", available=True),
    Tool("lucid", "Lucid", "Only if you want diagrams in Lucid", "Create and update diagrams, as the person who connected it",
         "Revoke Valxel under App integrations in Lucid, or Disconnect here", available=True),
    Tool("sentry", "Sentry", "First production release, if you use it", "Read errors in the organization you choose",
         "Uninstall Valxel under Settings, Integrations in Sentry, or Disconnect here", available=True),
    Tool("pagerduty", "PagerDuty", "First production release, if you use it", "Open and resolve incidents; read services",
         "Revoke Valxel under Integrations, OAuth Apps in PagerDuty, or Disconnect here", available=True),
)
CLOUD_TOOLS = ("aws", "gcp", "azure")
TOOL = {t.id: t for t in TOOLS}
OAUTH_TOOLS = ("jira", "lucid", "sentry", "pagerduty")  # valxel_sdlc.oauth_connections
# The Apps behind each GitHub tool (valxel_sdlc.signing names their settings).
GITHUB_APPS = {"github": "delivery", "github-provisioning": "provisioner"}
APP_ENV = {"delivery": "VALXEL_GITHUB_APP", "provisioner": "VALXEL_GITHUB_PROVISIONER_APP"}


class ConnectionError_(Exception):  # noqa: N801 - not the builtin ConnectionError
    """A connection couldn't be made or checked: the message says why in plain words."""


@dataclass
class GitHubAppSettings:
    """What the install flow needs of one App: its slug (for the install page), id, and OAuth client
    (for the code GitHub returns during installation). The private key isn't needed here."""

    slug: str
    app_id: str
    client_id: str
    client_secret: str

    @classmethod
    def from_env(cls, app: str, env=None) -> GitHubAppSettings | None:
        from .secret_ring import current

        env = env if env is not None else os.environ
        base = APP_ENV[app]
        got = cls(slug=env.get(f"{base}_SLUG", ""), app_id=env.get(f"{base}_ID", ""),
                  client_id=env.get(f"{base}_CLIENT_ID", ""), client_secret=current(f"{base}_CLIENT_SECRET", env) or "")
        return got if all((got.slug, got.app_id, got.client_id, got.client_secret)) else None


class GitHubInstalls:
    """GitHub's side of an install: the install page, and the installing person's view of it."""

    def __init__(self, apps: dict[str, GitHubAppSettings | None], *, api: str = "https://api.github.com",
                 web: str = "https://github.com", opener=None) -> None:
        self.apps, self.api, self.web = apps, api.rstrip("/"), web.rstrip("/")
        self.opener = opener or build_opener()

    def install_url(self, tool: str, state: str) -> str:
        app = self.apps.get(GITHUB_APPS[tool])
        if app is None:
            raise ConnectionError_(f"{TOOL[tool].name} isn't set up on this Valxel: its GitHub App settings are missing")
        return f"{self.web}/apps/{quote(app.slug)}/installations/new?{urlencode({'state': state})}"

    def _user_token(self, app: GitHubAppSettings, code: str) -> str:
        """The person's short-lived token for the code GitHub returned: used at once, never kept."""
        body = urlencode({"client_id": app.client_id, "client_secret": app.client_secret, "code": code}).encode()
        tok = self._json(Request(f"{self.web}/login/oauth/access_token", data=body, method="POST",
                                 headers={"Accept": "application/json", "User-Agent": "valxel-sdlc"}))
        return tok.get("access_token") or ""

    def _json(self, req: Request):
        try:
            with self.opener.open(req, timeout=15) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except HTTPError as exc:
            raise ConnectionError_(f"GitHub said {exc.code} to {req.get_method()} {req.full_url.split('?')[0]}") from exc

    def _get(self, path: str, token: str):
        return self._json(Request(f"{self.api}{path}", headers={
            "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "valxel-sdlc"}))

    def link_url(self, state: str, redirect_uri: str) -> str:
        """GitHub's consent page, as the Delivery App's OAuth client, for linking a person's own account
        (valxel_sdlc.workspaces.link_github). Its redirect must be one of the App's callback URLs."""
        app = self.apps.get("delivery")
        if app is None:
            raise ConnectionError_("Linking GitHub isn't set up on this Valxel: the Delivery App's settings are "
                                   "missing")
        return f"{self.web}/login/oauth/authorize?" + urlencode(
            {"client_id": app.client_id, "state": state, "redirect_uri": redirect_uri, "allow_signup": "false"})

    def who(self, code: str) -> dict:
        """The GitHub account that just consented: {login, id}. Its token is used for this one read and dropped."""
        app = self.apps.get("delivery")
        if app is None or not code:
            raise ConnectionError_("GitHub didn't confirm the account; link it again")
        token = self._user_token(app, code)
        if not token:
            raise ConnectionError_("GitHub didn't accept the link's confirmation; link it again")
        me = self._get("/user", token)
        return {"login": me.get("login", ""), "id": int(me.get("id") or 0)}

    def verify(self, tool: str, *, code: str, installation_id: int) -> dict:
        """The installation, as the person who made it sees it: account, repos and permissions.
        Raises when they can't see it (it isn't theirs) or it belongs to another App."""
        app = self.apps.get(GITHUB_APPS[tool])
        if app is None:
            raise ConnectionError_(f"{TOOL[tool].name} isn't set up on this Valxel")
        if not code:
            raise ConnectionError_("GitHub didn't confirm who installed the App. Turn on \"Request user authorization "
                                   "(OAuth) during installation\" in the App's settings, then install again")
        user_token = self._user_token(app, code)
        if not user_token:
            raise ConnectionError_("GitHub didn't accept the install's confirmation; install again")
        inst = None
        for page in range(1, 11):
            got = self._get(f"/user/installations?per_page=100&page={page}", user_token)
            items = got.get("installations") or []
            inst = next((i for i in items if int(i.get("id", 0)) == int(installation_id)), None)
            if inst or len(items) < 100:
                break
        if inst is None:
            raise ConnectionError_("That installation isn't one you can see in GitHub, so it can't join this workspace")
        if str(inst.get("app_id")) != str(app.app_id):
            raise ConnectionError_(f"That installation is of another GitHub App, not {TOOL[tool].name}'s")
        repos: list[str] = []
        if inst.get("repository_selection") != "all":
            for page in range(1, 11):
                got = self._get(f"/user/installations/{int(installation_id)}/repositories?per_page=100&page={page}",
                                user_token)
                items = got.get("repositories") or []
                repos += [r["full_name"] for r in items]
                if len(items) < 100:
                    break
        account = inst.get("account") or {}
        return {"installation_id": int(installation_id), "account": account.get("login", ""),
                "account_type": account.get("type", ""), "selection": inst.get("repository_selection", ""),
                "repos": sorted(repos), "permissions": inst.get("permissions") or {},
                "suspended": bool(inst.get("suspended_at"))}


# deploy/customer-stack.yaml's valxel:stack-version tag: 2 = trusts only the tool's role; 3 = data planes;
# 4 = the catalog's alarms and the plane's alarm routing; 5 = the platform's heartbeat alarms on planes;
# 6 = later versions applied by Valxel after the customer's approval in GitHub (valxel_sdlc.cloud_access).
STACK_VERSION = 6


class AwsConnect:
    """AWS's side: the console's quick-create page for the customer stack (deploy/customer-stack.yaml,
    hosted at `template_url`), and assuming its roles with the workspace's external ID. The roles
    trust one role in Valxel's account, the tool's own (`principal_arn`, ADR 0008 fix 3): any other
    principal there is refused even with the external ID. A session lasts 15 minutes."""

    def __init__(self, *, valxel_account: str, template_url: str, principal_arn: str,
                 assume: Callable[..., dict] | None = None, stack_version: Callable[..., int] | None = None) -> None:
        if f":iam::{valxel_account}:role/" not in principal_arn:
            raise RuntimeError(f"VALXEL_AWS_PRINCIPAL_ARN must be a role in Valxel's account {valxel_account}, "
                               f"not {principal_arn!r}")
        self.valxel_account, self.template_url, self.principal_arn = valxel_account, template_url, principal_arn
        self.grafana_arn = ""
        if assume is None or stack_version is None:
            from .cloud.aws.accounts import stack_version as read_version
            from .cloud.aws.accounts import sts_assume

            assume, stack_version = assume or sts_assume, stack_version or read_version
        self._assume: Callable[..., dict] = assume
        self._stack_version: Callable[..., int] = stack_version

    @classmethod
    def from_env(cls, env=None) -> AwsConnect | None:
        env = env if env is not None else os.environ
        acct, url = env.get("VALXEL_AWS_ACCOUNT_ID", ""), env.get("VALXEL_AWS_STACK_TEMPLATE_URL", "")
        if not (acct and url.startswith("https://")):
            return None
        principal = env.get("VALXEL_AWS_PRINCIPAL_ARN", "").strip()
        if not principal:
            raise RuntimeError("VALXEL_AWS_PRINCIPAL_ARN is not set: the connect stack's roles trust only the tool's "
                               "own role, so name it (arn:aws:iam::<Valxel account>:role/<the tool's role>)")
        made = cls(valxel_account=acct, template_url=url, principal_arn=principal)
        # The tools cluster's Grafana role, which the stack may let read products' metrics (optional).
        grafana = env.get("VALXEL_GRAFANA_AWS_ROLE_ARN", "").strip()
        if grafana and f":iam::{acct}:role/" not in grafana:
            raise RuntimeError(f"VALXEL_GRAFANA_AWS_ROLE_ARN must be a role in Valxel's account {acct}, "
                               f"not {grafana!r}")
        made.grafana_arn = grafana
        return made

    @staticmethod
    def roles(workspace: str, account: str) -> dict[str, str]:
        base = f"arn:aws:iam::{account}:role/valxel/valxel-{workspace}"
        return {"deploy": f"{base}-deploy", "agents": f"{base}-agents"}

    def launch_url(self, workspace: str, *, external_id: str, mode: str, region: str, cloud_access_repo: str = "",
                   cloud_access_env: str = "") -> str:
        q = urlencode({"templateURL": self.template_url, "stackName": f"valxel-{workspace}",
                       "param_ValxelAccountId": self.valxel_account, "param_ValxelPrincipalArn": self.principal_arn,
                       "param_ExternalId": external_id,
                       "param_WorkspaceId": workspace, "param_Mode": mode,
                       **({"param_GrafanaPrincipalArn": self.grafana_arn} if self.grafana_arn else {}),
                       # Where later versions come from (cloud_access_flow): set now, so no update is needed.
                       **({"param_CloudAccessRepo": cloud_access_repo,
                           "param_CloudAccessEnvironment": cloud_access_env} if cloud_access_repo else {})})
        return f"https://console.aws.amazon.com/cloudformation/home?region={quote(region)}#/stacks/quickcreate?{q}"

    def check(self, workspace: str, *, account: str, external_id: str) -> dict:
        roles = self.roles(workspace, account)
        for job, arn in roles.items():
            try:
                who = self._assume(arn, external_id=external_id, session=f"valxel-{workspace}-check")
            except Exception as exc:
                raise ConnectionError_(aws_reason(exc, job, account)) from exc
            if str(who.get("Account")) != account:
                raise ConnectionError_(f"The {job} role answered from account {who.get('Account')}, not {account}")
        return {"account_id": account, "deploy_role": roles["deploy"], "agents_role": roles["agents"]}

    def version(self, workspace: str, *, account: str, external_id: str) -> int:
        """The connect stack's version, from its deploy role's tags; 0 when it can't be read (a stack
        made before version 2, whose agents role can't list its tags)."""
        roles = self.roles(workspace, account)
        try:
            return int(self._stack_version(roles["agents"], external_id=external_id,
                                           session=f"valxel-{workspace}-version",
                                           role_name=roles["deploy"].rsplit("/", 1)[1]))
        except Exception:  # noqa: BLE001 - an old stack refuses iam:ListRoleTags; that is the answer
            return 0


def aws_reason(exc: Exception, job: str, account: str) -> str:
    text = str(exc)
    if "AccessDenied" in text or "not authorized" in text:
        return (f"Valxel can't assume the {job} role in {account}: the stack isn't there (still creating, failed or "
                "deleted), or it was made for another workspace. Open the stack in CloudFormation to see why")
    return f"Checking the {job} role in {account} failed: {text[:200]}"


def aws_health(conns: Connections) -> Callable[[dict], str]:
    """The stack's roles still assume: a deleted stack shows within the hour."""

    def check(c: dict) -> str:
        if conns.aws is None:
            return ""
        ext = conns.external_id(c["workspace"])
        try:
            conns.aws.check(c["workspace"], account=c["account"], external_id=ext)
        except ConnectionError_ as exc:
            return str(exc)
        version = conns.aws.version(c["workspace"], account=c["account"], external_id=ext)
        if version < 2:
            return ("Connect stack out of date: it lets any role in Valxel's account use your external ID. Update the "
                    f"valxel-{c['workspace']} stack from the connections page; until then it keeps working")
        if version < 5 and (c.get("reach") or {}).get("mode") == "full":
            return (f"Connect stack out of date: update the valxel-{c['workspace']} stack from the connections page "
                    "so Valxel can build your data planes in this account; everything else keeps working")
        if version < STACK_VERSION:
            return (f"Connect stack out of date: update the valxel-{c['workspace']} stack once more from the "
                    "connections page. From version 6, later versions arrive after your approval in GitHub, with no "
                    "update to run by hand; everything keeps working until then")
        return ""

    return check


class Connections:
    """A workspace's connections, kept beside its members and groups (valxel_sdlc.workspaces), with
    their changes in its audit log."""

    def __init__(self, workspaces, *, github: GitHubInstalls | None = None, aws: AwsConnect | None = None, notify=None,
                 health: dict[str, Callable[[dict], str]] | None = None, clock: Callable[[], float] = time.time,
                 oauth=None, gcp=None, azure=None) -> None:
        self.workspaces, self.github, self.aws, self.notify, self.clock = workspaces, github, aws, notify, clock
        self.gcp = gcp  # valxel_sdlc.cloud.gcp.accounts.GcpConnect, on an installation on Google Cloud
        self.azure = azure  # valxel_sdlc.cloud.azure.accounts.AzureConnect, on an installation on Azure
        self.oauth = oauth  # valxel_sdlc.oauth_connections.OAuthTools: Jira, Lucid, Sentry, PagerDuty
        self.billing = None  # valxel_sdlc.billing.BillingProvider: going live may wait for a card
        # tool -> check(record): "" when it works, otherwise what's wrong in plain words
        self.health_checks = dict(health or {})

    @property
    def store(self):
        return self.workspaces.store

    # ------------------------------------------------------------------ records
    def list(self, workspace: str) -> list[dict]:
        return sorted(self.store.list("connection", workspace), key=lambda c: (c["tool"], c["account"]))

    def of(self, workspace: str, tool: str) -> list[dict]:
        return [c for c in self.list(workspace) if c["tool"] == tool]

    def page(self, workspace: str) -> list[dict]:
        """Every tool, connected or not: what the connections page shows."""
        out = []
        cloud = self._cloud()
        for t in TOOLS:
            if t.id in CLOUD_TOOLS and t.id != cloud:
                continue  # one cloud per installation (ADR 0010): only its own is offered
            rows = self.of(workspace, t.id)
            status = ("needs_attention" if any(c["status"] == "needs_attention" for c in rows)
                      else "connected" if rows else "not_connected")
            out.append({"tool": t.id, "name": t.name, "asked_when": t.asked_when, "grants": t.grants,
                        "revoke": t.revoke, "available": t.available and self._can_connect(t.id),
                        "status": status, "connections": rows})
        return out

    @staticmethod
    def _cloud() -> str:
        from .cloud import UnknownCloud, provider

        try:
            return provider()
        except UnknownCloud:
            return ""

    def _can_connect(self, tool: str) -> bool:
        if tool == "aws":
            return self.aws is not None
        if tool == "gcp":
            return self.gcp is not None
        if tool == "azure":
            return self.azure is not None
        if self.oauth is not None and self.oauth.available(tool):
            return True
        return tool in GITHUB_APPS and bool(self.github and self.github.apps.get(GITHUB_APPS[tool]))

    def record(self, workspace: str, tool: str, account: str, *, actor: str, reach: dict) -> dict:
        key = f"{tool}:{account.lower()}"
        old = self.store.get("connection", workspace, key)
        now = self.clock()
        rec = {"workspace": workspace, "tool": tool, "account": account, "status": "connected",
               "connected_by": actor, "connected_at": now, "last_ok": now, "last_error": "", "reach": reach}
        self.store.put("connection", workspace, key, rec)
        self.store.audit(workspace, actor, "connection.reconnect" if old else "connection.add",
                         {"tool": tool, "account": account})
        return rec

    def disconnect(self, workspace: str, tool: str, account: str, *, actor: str) -> dict:
        key = f"{tool}:{account.lower()}"
        rec = self.store.get("connection", workspace, key)
        if not rec:
            raise KeyError(f"No {tool} connection for {account}")
        self.store.delete("connection", workspace, key)
        at_vendor = ""
        if self.oauth is not None and tool in OAUTH_TOOLS:
            # Revoke first, then delete (fix 7): a leaked refresh token dies with the connection.
            try:
                at_vendor = self.oauth.revoke_at_vendor(workspace, tool, rec["account"])
            except Exception:  # never blocks the disconnect
                log.exception("Couldn't revoke the %s grant for %s", tool, workspace)
                at_vendor = "failed"
            try:
                self.oauth.forget(workspace, tool, rec["account"])
            except Exception:
                log.exception("Couldn't delete the %s tokens for %s", tool, workspace)
        self.store.audit(workspace, actor, "connection.remove",
                         {"tool": tool, "account": account, **({"revoked_at_vendor": at_vendor} if at_vendor else {})})
        out = {"removed": rec, "revoke": TOOL[tool].revoke}
        if at_vendor:
            out["revoked_at_vendor"] = at_vendor == "revoked"
            if at_vendor == "revoked":
                out["revoke"] = ""  # nothing left to do by hand
        return out

    # ------------------------------------------------------------------ GitHub
    def github_state(self, signer, *, workspace: str, tool: str, actor: str, back: str = "") -> str:
        """The signed state an install carries through GitHub and back: which workspace, which
        App, who started it, where to return (a local page, e.g. the sign-up wizard), for 30 minutes."""
        if tool not in GITHUB_APPS:
            raise ConnectionError_(f"{tool} isn't a GitHub App")
        return signer.dumps({"ws": workspace, "tool": tool, "by": actor, "n": secrets.token_urlsafe(8),
                             "exp": int(self.clock()) + 1800, **({"back": back} if back else {})})

    def github_installed(self, signer, *, state: str, code: str, installation_id: str, actor: str) -> dict:
        """GitHub's redirect after an install: check it, then record the installation."""
        st = signer.loads(state)
        if not st or st.get("tool") not in GITHUB_APPS:
            raise ConnectionError_("This install link expired or was started elsewhere; start it again from the "
                                   "connections page")
        if st.get("by") != actor:
            raise ConnectionError_("Someone else started this install; start your own from the connections page")
        if self.github is None:
            raise ConnectionError_("GitHub installs aren't set up on this Valxel")
        try:
            iid = int(installation_id)
        except (TypeError, ValueError):
            raise ConnectionError_("GitHub didn't say which installation was made; install again") from None
        got = self.github.verify(st["tool"], code=code, installation_id=iid)
        if got["suspended"]:
            raise ConnectionError_(f"The installation on {got['account']} is suspended in GitHub; unsuspend it first")
        rec = self.record(st["ws"], st["tool"], got["account"], actor=actor, reach=got)
        return {**rec, "workspace": st["ws"]}

    def github_missing(self, workspace: str, orgs: list[str], repos: list[str] = ()) -> list[str]:
        """What GitHub access a product lacks, in plain words: an org with no Delivery installation,
        or a repo the installation was given no access to."""
        installs = {c["account"].lower(): c for c in self.of(workspace, "github") if c["status"] == "connected"}
        out = []
        for org in sorted({o for o in orgs if o}):
            inst = installs.get(org.lower())
            if inst is None:
                out.append(f"the Valxel GitHub App isn't installed on {org}")
                continue
            reach = inst.get("reach") or {}
            if reach.get("selection") != "all":
                given = {r.lower() for r in reach.get("repos") or []}
                out += [f"{r} isn't in the GitHub App's repos" for r in repos
                        if r.split("/", 1)[0].lower() == org.lower() and r.lower() not in given]
        return out

    # ------------------------------------------------------------------ OAuth tools
    def oauth_start(self, signer, *, workspace: str, tool: str, actor: str) -> tuple[str, str]:
        """(the vendor's consent screen, the signed state for the cookie)."""
        if self.oauth is None or not self.oauth.available(tool):
            raise ConnectionError_(f"{TOOL[tool].name if tool in TOOL else tool} isn't set up on this Valxel")
        from .oauth_connections import OAuthError

        try:
            return self.oauth.start(signer, workspace=workspace, tool=tool, actor=actor)
        except OAuthError as exc:
            raise ConnectionError_(str(exc)) from exc

    def oauth_finished(self, signer, *, state: str, cookie_state: str, code: str, actor: str,
                       installation: str = "", org: str = "") -> dict:
        if self.oauth is None:
            raise ConnectionError_("OAuth connections aren't set up on this Valxel")
        from .oauth_connections import OAuthError

        try:
            got = self.oauth.finish(signer, state=state, cookie_state=cookie_state, code=code, actor=actor,
                                    installation=installation, org=org)
        except OAuthError as exc:
            raise ConnectionError_(str(exc)) from exc
        rec = self.record(got["workspace"], got["tool"], got["account"], actor=actor, reach=got["reach"])
        return {**rec, "workspace": got["workspace"]}

    # ------------------------------------------------------------------ AWS
    def external_id(self, workspace: str, actor: str = "valxel") -> str:
        """The workspace's external ID: made once, unguessable, and sent with every role assumption, so
        a request about one customer can't use another's roles (the confused deputy)."""
        ws = self.workspaces.get(workspace) or self.workspaces.ensure(workspace, actor) or self.workspaces.get(workspace)
        if not ws.get("aws_external_id"):
            ws = {**ws, "aws_external_id": f"valxel-{workspace}-{secrets.token_urlsafe(24)}"}
            self.store.put("workspace", workspace, "", ws)
        return ws["aws_external_id"]

    def aws_launch(self, workspace: str, *, mode: str, region: str, actor: str, account: str = "",
                   environment: str = "nonprod") -> str:
        if self.aws is None:
            raise ConnectionError_("AWS connections aren't set up on this Valxel")
        if self.billing is not None:
            from .billing import blocks_go_live

            why = blocks_go_live(self.workspaces.get(workspace) or {"id": workspace}, self.billing)
            if why:
                raise ConnectionError_(why)
        if mode not in ("lite", "full"):
            raise ConnectionError_("Choose lite or full mode")
        if environment not in ("nonprod", "prod"):
            raise ConnectionError_("Is this the non-production account or the production one?")
        # The workspace's cloud-access repository, in its GitHub org (valxel_sdlc.cloud_access_flow.repo_of).
        org = next((c["account"] for c in self.store.list("connection", workspace)
                    if c["tool"] == "github" and c["status"] == "connected"), "")
        url = self.aws.launch_url(workspace, external_id=self.external_id(workspace, actor), mode=mode, region=region,
                                  cloud_access_repo=f"{org}/{workspace}-cloud-access" if org else "",
                                  cloud_access_env=f"cloud-access-{environment}")
        self.store.audit(workspace, actor, "connection.aws_stack_opened", {"mode": mode, "region": region})
        self._expect(workspace, "aws", account, mode=mode, actor=actor)
        return url

    def aws_check(self, workspace: str, *, account: str, mode: str, actor: str) -> dict:
        """Assume the stack's roles with the workspace's external ID; record the account when both work."""
        if self.aws is None:
            raise ConnectionError_("AWS connections aren't set up on this Valxel")
        account = account.strip().replace("-", "")
        if not (account.isdigit() and len(account) == 12):
            raise ConnectionError_("An AWS account ID is 12 digits")
        reach = self.aws.check(workspace, account=account, external_id=self.external_id(workspace, actor))
        return self.record(workspace, "aws", account, actor=actor, reach={**reach, "mode": mode})

    # ------------------------------------------------------------------ Google Cloud
    def _go_live_allowed(self, workspace: str) -> None:
        if self.billing is not None:
            from .billing import blocks_go_live

            why = blocks_go_live(self.workspaces.get(workspace) or {"id": workspace}, self.billing)
            if why:
                raise ConnectionError_(why)

    def gcp_launch(self, workspace: str, *, mode: str, region: str, actor: str, account: str = "") -> dict:
        """Cloud Shell with the connect template, and the command to run there for this workspace."""
        if self.gcp is None:
            raise ConnectionError_("Google Cloud connections aren't set up on this Valxel")
        self._go_live_allowed(workspace)
        if mode not in ("lite", "full"):
            raise ConnectionError_("Choose lite or full mode")
        ext = self.external_id(workspace, actor)
        self.gcp.ensure_account(workspace)  # the workspace's own Google account, which the template trusts
        out = {"url": self.gcp.launch_url(workspace, external_id=ext, mode=mode, region=region),
               "command": self.gcp.command(workspace, external_id=ext, mode=mode, region=region,
                                           project=account.strip().lower())}
        self.store.audit(workspace, actor, "connection.gcp_template_opened", {"mode": mode, "region": region})
        self._expect(workspace, "gcp", account, mode=mode, actor=actor)
        return out

    def gcp_check(self, workspace: str, *, project: str, mode: str, actor: str) -> dict:
        """Act as each of the template's service accounts, and check they were made for this workspace."""
        if self.gcp is None:
            raise ConnectionError_("Google Cloud connections aren't set up on this Valxel")
        project = project.strip().lower()
        reach = self.gcp.check(workspace, account=project, external_id=self.external_id(workspace, actor))
        return self.record(workspace, "gcp", project, actor=actor, reach={**reach, "mode": mode})

    def azure_launch(self, workspace: str, *, mode: str, region: str, actor: str, account: str = "",
                     base_url: str = "") -> dict:
        """Azure Cloud Shell, and the command that deploys the connect template there for this workspace."""
        if self.azure is None:
            raise ConnectionError_("Azure connections aren't set up on this Valxel")
        self._go_live_allowed(workspace)
        if mode not in ("lite", "full"):
            raise ConnectionError_("Choose lite or full mode")
        ext = self.external_id(workspace, actor)
        out = {"url": self.azure.launch_url(workspace, external_id=ext, mode=mode, region=region),
               "command": self.azure.command(workspace, external_id=ext, mode=mode, region=region,
                                             subscription=account.strip().lower(),
                                             callback=self._callback(workspace, account, mode=mode, actor=actor,
                                                                     base_url=base_url))}
        self.store.audit(workspace, actor, "connection.azure_template_opened", {"mode": mode, "region": region})
        self._expect(workspace, "azure", account, mode=mode, actor=actor)
        return out

    def azure_check(self, workspace: str, *, subscription: str, deploy_client_id: str, agents_client_id: str,
                    tenant: str = "", grafana_client_id: str = "", mode: str, actor: str) -> dict:
        """Sign in as each of the template's identities, and check they were made for this workspace."""
        if self.azure is None:
            raise ConnectionError_("Azure connections aren't set up on this Valxel")
        subscription = subscription.strip().lower()
        reach = self.azure.check(workspace, account=subscription, external_id=self.external_id(workspace, actor),
                                 deploy_client_id=deploy_client_id, agents_client_id=agents_client_id, tenant=tenant,
                                 grafana_client_id=grafana_client_id)
        return self.record(workspace, "azure", subscription, actor=actor, reach={**reach, "mode": mode})

    # ------------------------------------------------------------------ one account, start to finish
    CODE_TTL = 3 * 3600  # the Azure callback's one-time code: the template takes minutes, not hours

    def _expect(self, workspace: str, tool: str, account: str, *, mode: str, actor: str) -> None:
        """A launch for one known account: poll() checks it until it connects."""
        if account.strip():
            self.store.put("connect_pending", workspace, f"{tool}:{account.strip().lower()}",
                           {"tool": tool, "account": account.strip().lower(), "mode": mode, "actor": actor,
                            "at": int(time.time())})

    def _callback(self, workspace: str, account: str, *, mode: str, actor: str, base_url: str) -> str:
        """A one-time URL the Azure command posts its output to: only the code finds the workspace."""
        if not (base_url and account.strip()):
            return ""
        code = secrets.token_urlsafe(24)
        self.store.put("connect_code", "", code, {"workspace": workspace, "tool": "azure",
                                                  "account": account.strip().lower(), "mode": mode,
                                                  "actor": actor, "expires": int(time.time()) + self.CODE_TTL})
        return f"{base_url.rstrip('/')}/api/connect/azure/{code}"

    def azure_callback(self, code: str, body: dict) -> dict:
        """The Azure command's output, sent back with its one-time code: checked like a pasted one, by
        signing in as both identities. The code works once, for the subscription it was made for."""
        got = self.store.get("connect_code", "", code) if code else None
        if not got or got.get("expires", 0) < int(time.time()):
            raise ConnectionError_("This connect link has expired: open Connect again in Valxel")
        self.store.delete("connect_code", "", code)
        sub = str(body.get("subscription") or "").strip().lower()
        if sub != got["account"]:
            raise ConnectionError_(f"This link is for subscription {got['account']}, not {sub or 'none'}: run "
                                   f"az account set --subscription {got['account']} and open Connect again")
        rec = self.azure_check(got["workspace"], subscription=sub,
                               deploy_client_id=str(body.get("deployClientId") or ""),
                               agents_client_id=str(body.get("agentsClientId") or ""),
                               tenant=str(body.get("tenant") or ""),
                               grafana_client_id=str(body.get("grafanaClientId") or ""),
                               mode=got["mode"], actor=got["actor"])
        self.store.delete("connect_pending", got["workspace"], f"azure:{sub}")
        return {"connected": rec["account"], "workspace": got["workspace"]}

    def poll(self, workspace: str, tool: str, account: str, *, actor: str) -> dict:
        """Is this account connected yet? For AWS and Google Cloud, Valxel tries the check itself (the
        template's roles have known names); Azure's connects when its command sends its output back."""
        account = account.strip().lower().replace("-", "") if tool == "aws" else account.strip().lower()
        done = [c for c in self.store.list("connection", workspace)
                if c.get("tool") == tool and str(c.get("account", "")).lower() == account]
        if done:
            return {"status": done[0]["status"], "connection": done[0]}
        pending = self.store.get("connect_pending", workspace, f"{tool}:{account}") or {}
        mode = pending.get("mode") or (self.workspaces.get(workspace) or {}).get("plan", "lite")
        if tool == "azure":
            return {"status": "waiting", "why": "waiting for the Cloud Shell command to finish"}
        try:
            rec = (self.aws_check(workspace, account=account, mode=mode, actor=actor) if tool == "aws"
                   else self.gcp_check(workspace, project=account, mode=mode, actor=actor))
        except ConnectionError_ as exc:
            return {"status": "waiting", "why": str(exc)}
        self.store.delete("connect_pending", workspace, f"{tool}:{account}")
        return {"status": rec["status"], "connection": rec}

    def azure_reach(self, subscription: str) -> dict:
        """A connected subscription's tenant and client IDs, whichever workspace connected it."""
        for c in self.store.list("connection"):
            if c.get("tool") == "azure" and str(c.get("account", "")).lower() == subscription.lower():
                return dict(c.get("reach") or {})
        return {}

    # ------------------------------------------------------------------ health
    def check(self, workspace: str) -> list[dict]:
        """One cheap read per connection; a failure turns it to Needs attention and emails the
        admins once. Returns the connections that changed."""
        changed = []
        for c in self.list(workspace):
            fn = self.health_checks.get(c["tool"])
            if fn is None:
                continue
            try:
                problem = fn(c)
            except Exception as exc:  # the check itself failing is a problem with the connection
                problem = f"couldn't be checked ({type(exc).__name__})"
            key = f"{c['tool']}:{c['account'].lower()}"
            if problem:
                if c["status"] != "needs_attention" or c.get("last_error") != problem:
                    c.update(status="needs_attention", last_error=problem, failed_at=self.clock())
                    self.store.put("connection", workspace, key, c)
                    self.store.audit(workspace, "valxel", "connection.failed", {"tool": c["tool"], "account": c["account"],
                                                                                "why": problem})
                    self._tell_admins(workspace, c)
                    changed.append(c)
            else:
                was = c["status"]
                c.update(status="connected", last_error="", last_ok=self.clock())
                self.store.put("connection", workspace, key, c)
                if was != "connected":
                    self.store.audit(workspace, "valxel", "connection.recovered", {"tool": c["tool"], "account": c["account"]})
                    changed.append(c)
        return changed

    def check_all(self) -> int:
        n = 0
        for ws in {w["id"] for w in self.store.list("workspace")}:
            n += len(self.check(ws))
        return n

    def _tell_admins(self, workspace: str, c: dict) -> None:
        if self.notify is None:
            return
        admins = [m["email"] for m in self.workspaces.members(workspace)
                  if m.get("status") == "active" and m.get("role") in ("owner", "admin") and m.get("email")]
        name = TOOL.get(c["tool"]).name if c["tool"] in TOOL else c["tool"]
        for to in admins:
            try:
                self.notify(to, f"{name} needs attention in Valxel",
                            f"Valxel's {name} connection for {c['account']} stopped working: {c['last_error']}.\n\n"
                            "Features that need it will wait until it's fixed. Reconnect it from the workspace's "
                            "connections page.")
            except Exception:
                log.exception("Couldn't email %s about %s", to, c["tool"])


def gcp_health(conns: Connections) -> Callable[[dict], str]:
    """The template's service accounts still answer for this workspace."""

    def check(c: dict) -> str:
        if conns.gcp is None:
            return "Google Cloud connections aren't set up on this Valxel any more"
        try:
            got = conns.gcp.check(c["workspace"], account=c["account"],
                                  external_id=conns.external_id(c["workspace"]))
        except ConnectionError_ as exc:
            return str(exc)
        if got.get("legacy"):
            return ("Connect template out of date: it lets Valxel's own account act in this project for any "
                    "workspace. Apply it again from the connections page; until then it keeps working")
        return ""

    return check


def azure_health(conns: Connections) -> Callable[[dict], str]:
    """The template's identities still answer for this workspace."""

    def check(c: dict) -> str:
        if conns.azure is None:
            return "Azure connections aren't set up on this Valxel any more"
        reach = c.get("reach") or {}
        try:
            conns.azure.check(c["workspace"], account=c["account"], external_id=conns.external_id(c["workspace"]),
                              deploy_client_id=reach.get("deploy_client_id", ""),
                              agents_client_id=reach.get("agents_client_id", ""), tenant=reach.get("tenant", ""),
                              grafana_client_id=reach.get("grafana_client_id", ""))
        except ConnectionError_ as exc:
            return str(exc)
        return ""

    return check


def delivery_health(tokens) -> Callable[[dict], str]:
    """The Delivery App's own view of an installation: gone or suspended means Needs attention."""

    def check(c: dict) -> str:
        iid = (c.get("reach") or {}).get("installation_id")
        if not iid:
            return ""
        try:
            inst = tokens._call("GET", f"/app/installations/{int(iid)}", tokens._jwt())
        except Exception as exc:
            if "404" in str(exc):
                return f"the GitHub App was uninstalled from {c['account']}"
            raise
        if inst.get("suspended_at"):
            return f"the GitHub App is suspended on {c['account']}"
        return ""

    return check


def connection_wait(services, state: dict) -> dict | None:
    """What a self-serve workspace's feature is missing before it touches the repos, as an
    external wait's packet, or None. Workspaces set up before connections (an existing deployment,
    with its Apps installed by hand) never wait."""
    conns = getattr(services, "connections", None)
    wss = getattr(services, "workspaces", None)
    if conns is None or wss is None:
        return None
    snap = services.snapshot(state["product_id"], state.get("governance"))
    ws = wss.get(snap.product.workspace) or {}
    if not ws.get("self_serve"):
        return None
    repos = [r.name for r in snap.product.repos]
    missing = conns.github_missing(snap.product.workspace, [snap.product.org], repos)
    if not missing:
        return None
    return {"type": "external", "wait": "connection", "tool": "github", "workspace": snap.product.workspace,
            "product_id": state["product_id"], "feature_id": state["feature_id"],
            "orgs": [snap.product.org], "repos": repos,
            "label": "Waiting for: connect GitHub (" + "; ".join(missing) + ")"}
