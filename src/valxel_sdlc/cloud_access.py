"""Changes to a workspace's connect stack after the first click (connect stack version 6 on).

The first click makes the stack. Each later version of it is a file in the workspace's cloud-access
repository, one copy per AWS account (non-prod, prod), with that account's settings written in and
locked (`render`). Changing it goes:

1. The change is proposed as a pull request; `review` lists what it does in plain words, and marks
   what needs a careful look: who may use a role, IAM itself, the boundary, reading data, anything
   not limited to the workspace's tag.
2. Merged, the repository's workflow uploads it to the account's cloud-access bucket, but only after
   the approval its GitHub environment requires, given in GitHub, where the person sees the commit.
   Non-prod's environment wants the feature's G4 approver; prod's, the G6 approver. Valxel can start
   that workflow but can't approve it, and can't write to the bucket.
3. `apply` (the provisioning worker, never an agent) checks who approved in GitHub, that the file in
   the bucket is the one approved, then makes a CloudFormation change set from the bucket (the only
   place the stack's updater role may use), refuses one that replaces or deletes what it shouldn't,
   and runs it as the stack's execution role. CloudFormation rolls back by itself if a step fails.

The threat model is ADR 0008 ("Connect stack versions"): a hijacked tool can start a run and apply
an approved version, but can't write a version, approve one, or apply one from anywhere else.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

import yaml

# Settings an applied version may not change: a version applied with other values fails in
# CloudFormation itself (its Rules). The external ID isn't locked: only Valxel's tool role can use it.
LOCKED = ("ValxelAccountId", "ValxelPrincipalArn", "WorkspaceId", "Mode", "GrafanaPrincipalArn", "CloudAccessRepo",
          "CloudAccessEnvironment", "GitHubOidcProviderArn", "AccessAnalyzerArn")
# Which gate's approver lets each environment upload.
GATES = {"cloud-access-nonprod": "g4", "cloud-access-prod": "g6"}
# Actions that read data or use keys: worth a careful look even limited to the workspace's tag.
DATA = ("s3:GetObject*", "s3:*Object", "dynamodb:GetItem", "dynamodb:BatchGetItem", "dynamodb:Query", "dynamodb:Scan",
        "dynamodb:ExportTableToPointInTime", "sqs:ReceiveMessage", "kinesis:GetRecords", "kinesis:GetShardIterator",
        "secretsmanager:GetSecretValue", "ssm:GetParameter*", "kms:Decrypt", "kms:ReEncrypt*", "kms:CreateGrant",
        "rds:CreateDBSnapshot", "rds:CopyDBSnapshot", "rds:ModifyDBSnapshotAttribute", "rds:StartExportTask",
        "rds-data:*", "rds-db:connect", "logs:GetLogEvents", "logs:FilterLogEvents", "es:ESHttpGet", "es:ESHttpPost",
        "athena:GetQueryResults", "elasticache:Connect", "ec2:CreateSnapshot", "ec2:GetConsoleOutput")
# Never in a role this stack makes for Valxel, unless the version says why in its own words.
POWER = ("iam:*", "sts:*", "organizations:*", "account:*", "aws-portal:*", "billing:*", "cloudtrail:*", "config:*",
         "guardduty:*", "securityhub:*", "access-analyzer:*")


class CloudAccessError(Exception):
    """Something to refuse, in plain words."""


# ---------------------------------------------------------------------------------- reading templates

class _CfnLoader(yaml.SafeLoader):
    pass


def _tagged(loader, node):
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node, deep=True)
    return loader.construct_scalar(node)


for _tag in ("!Ref", "!Sub", "!GetAtt", "!If", "!Equals", "!Not", "!And", "!Or", "!Join", "!Condition", "!Select",
             "!Split", "!FindInMap", "!ImportValue", "!Base64", "!GetAZs", "!Cidr"):
    _CfnLoader.add_constructor(_tag, _tagged)


def load(text: str) -> dict:
    """A CloudFormation template as plain data: !Ref X reads as "X", !Sub "a${B}" as "a${B}"."""
    got = yaml.load(text, Loader=_CfnLoader)  # noqa: S506 - SafeLoader plus CloudFormation's tags
    if not isinstance(got, dict) or "Resources" not in got:
        raise CloudAccessError("That isn't a CloudFormation template (no Resources)")
    return got


# ------------------------------------------------------------------------------- this account's copy

_VALUE = re.compile(r"^[A-Za-z0-9+=,.@:/_-]{0,256}$")


def render(template: str, values: dict[str, str]) -> str:
    """This account's copy of the connect template: each locked setting asserted equal to its value
    (CloudFormation Rules), so applying the copy with any other value fails in CloudFormation."""
    params = load(template).get("Parameters") or {}
    if "Rules" in load(template):
        raise CloudAccessError("The template has Rules already; render the plain connect template")
    lines = ["", "# This account's settings: a version applied with any other value fails (valxel_sdlc.cloud_access).",
             "Rules:", "  LockedSettings:", "    Assertions:"]
    for key in LOCKED:
        if key not in params:
            continue
        if key not in values:
            raise CloudAccessError(f"Which {key} does this account use?")
        value = str(values[key])
        if not _VALUE.match(value):
            raise CloudAccessError(f"{key}: {value!r} has characters a setting can't have")
        lines += [f"      - Assert: !Equals [!Ref {key}, {json.dumps(value)}]",
                  f"        AssertDescription: {json.dumps(f'{key} stays {value or chr(34) * 2} in this account')}"]
    return template.rstrip("\n") + "\n" + "\n".join(lines) + "\n"


def locked_values(text: str) -> dict[str, str]:
    """The settings a rendered copy locks, read back from its Rules."""
    rules = (load(text).get("Rules") or {}).get("LockedSettings", {}).get("Assertions", [])
    return {a["Assert"][0]: a["Assert"][1] for a in rules
            if isinstance(a.get("Assert"), list) and len(a["Assert"]) == 2}


# ------------------------------------------------------------------------------------------ review

@dataclass
class Finding:
    resource: str
    what: str
    careful: bool  # needs a careful look, said in `why`
    why: str = ""

    def line(self) -> str:
        mark = "⚠️ " if self.careful else ""
        return f"- {mark}**{self.resource}**: {self.what}" + (f" ({self.why})" if self.why else "")


def _actions(stmt: dict) -> list[str]:
    a = stmt.get("Action") or stmt.get("NotAction") or []
    return [a] if isinstance(a, str) else list(a)


def _matches(action: str, patterns: tuple[str, ...]) -> bool:
    a = action.lower()
    return any(fnmatch.fnmatchcase(a, p.lower()) or fnmatch.fnmatchcase(p.lower(), a) for p in patterns)


def _statements(props: dict) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for pol in props.get("Policies") or []:
        for i, s in enumerate((pol.get("PolicyDocument") or {}).get("Statement") or []):
            out[f"{pol.get('PolicyName')}/{s.get('Sid') or i}"] = s
    doc = props.get("PolicyDocument")  # a managed policy or a bucket policy
    for i, s in enumerate((doc or {}).get("Statement") or []):
        out[str(s.get("Sid") or i)] = s
    return out


def _statement_findings(name: str, sid: str, s: dict, was: dict | None) -> list[Finding]:
    verb = "adds" if was is None else "changes"
    acts = _actions(s)
    if s.get("Effect") == "Deny" or (was or {}).get("Effect") == "Deny":
        return [Finding(name, f"{verb} the limit {sid}", True, "a Deny keeps Valxel inside a boundary")]
    if "NotAction" in s or "NotResource" in s:
        return [Finding(name, f"{verb} {sid} with NotAction or NotResource", True, "allows everything not named")]
    new = [a for a in acts if a not in _actions(was or {})]
    out = []
    power = [a for a in new if _matches(a, POWER) and a not in ("iam:PassRole", "iam:CreateServiceLinkedRole")]
    if power:
        out.append(Finding(name, f"{verb} {sid}: {', '.join(power)}", True, "IAM or account-wide power"))
    data = [a for a in new if _matches(a, DATA) and a not in power]
    if data:
        out.append(Finding(name, f"{verb} {sid}: {', '.join(data)}", True, "reads data or uses keys"))
    rest = [a for a in new if a not in power and a not in data]
    cond = json.dumps(s.get("Condition") or {})
    scoped = "valxel:workspace" in cond or s.get("Resource") not in ("*", ["*"], None)
    if rest:
        out.append(Finding(name, f"{verb} {sid}: {', '.join(rest)}", not scoped,
                           "" if scoped else "not limited to the workspace's tag or named resources"))
    if not new and was is not None and s != was:
        out.append(Finding(name, f"changes where {sid} applies", not scoped,
                           "" if scoped else "not limited to the workspace's tag or named resources"))
    return out


def _resource_findings(name: str, new: dict | None, old: dict | None) -> list[Finding]:
    if new is None:
        careful = (old or {}).get("Type") in ("AWS::S3::Bucket", "AWS::IAM::ManagedPolicy", "AWS::S3::BucketPolicy")
        return [Finding(name, f"removes the {old.get('Type') if old else 'resource'}", careful,
                        "a bucket's data, or a limit" if careful else "")]
    kind, props, oprops = new.get("Type", ""), new.get("Properties") or {}, (old or {}).get("Properties") or {}
    out = _kind_findings(name, kind, old)
    if kind == "AWS::IAM::Role" and props.get("AssumeRolePolicyDocument") != oprops.get("AssumeRolePolicyDocument"):
        who = json.dumps([st.get("Principal") for st in (props.get("AssumeRolePolicyDocument") or {})
                          .get("Statement") or []])
        out.append(Finding(name, f"{'sets' if old is None else 'changes'} who may use it: {who}", True,
                           "who may use a role decides who reaches your account"))
    if kind == "AWS::IAM::Role" and props.get("PermissionsBoundary") != oprops.get("PermissionsBoundary"):
        out.append(Finding(name, "changes its permissions boundary", True, "the boundary is the limit"))
    if kind == "AWS::IAM::ManagedPolicy" and old is not None and props != oprops:
        out.append(Finding(name, "changes a managed policy", True, "it may be a boundary other roles depend on"))
        return out
    if kind == "AWS::S3::BucketPolicy" and old is not None and props != oprops:
        out.append(Finding(name, "changes who may read or write a bucket", True, "a bucket policy"))
        return out
    return out + _policy_findings(name, props, oprops)


_WAYS_IN = ("AWS::IAM::ManagedPolicy", "AWS::IAM::OIDCProvider")


def _kind_findings(name: str, kind: str, old: dict | None) -> list[Finding]:
    if old is None:
        return [Finding(name, f"adds a {kind}", kind in _WAYS_IN, "a new limit or a new way in" if kind in _WAYS_IN
                        else "")]
    if old.get("Type") != kind:
        return [Finding(name, f"turns a {old.get('Type')} into a {kind}", True, "replaces it")]
    return []


def _policy_findings(name: str, props: dict, oprops: dict) -> list[Finding]:
    out: list[Finding] = []
    olds = _statements(oprops)
    for sid, s in _statements(props).items():
        if s != olds.get(sid):
            out += _statement_findings(name, sid, s, olds.get(sid))
    for sid in olds.keys() - _statements(props).keys():
        careful = olds[sid].get("Effect") == "Deny"
        out.append(Finding(name, f"removes {sid}", careful, "a limit goes" if careful else ""))
    if not out and props != oprops:
        keys = sorted(k for k in props.keys() | oprops.keys() if props.get(k) != oprops.get(k))
        out.append(Finding(name, f"changes its settings ({', '.join(keys)})", False))
    return out


def review(old_text: str, new_text: str) -> list[Finding]:
    """What a new version of the connect template changes, resource by resource, each marked when it
    needs a careful look. Nothing changed: an empty list."""
    old, new = load(old_text), load(new_text)
    out: list[Finding] = []
    if (old.get("Rules") or {}) != (new.get("Rules") or {}):
        moved = {k: v for k, v in locked_values(new_text).items() if locked_values(old_text).get(k, v) != v} \
            if old.get("Rules") else {}
        out.append(Finding("Settings", "changes this account's locked settings" + (f": {moved}" if moved else ""),
                           bool(moved), "which Valxel role, workspace or repository the stack trusts" if moved else ""))
    ores, nres = old.get("Resources") or {}, new.get("Resources") or {}
    for name in sorted(ores.keys() | nres.keys()):
        if ores.get(name) != nres.get(name):
            out += _resource_findings(name, nres.get(name), ores.get(name))
    return out


def summary(findings: list[Finding]) -> str:
    """For the pull request and the gate: careful ones first."""
    if not findings:
        return "No change to what Valxel can do in this account."
    careful = [f for f in findings if f.careful]
    head = (f"**{len(careful)} change(s) need a careful look** before you approve:" if careful
            else "Every change only adds what Valxel may do to resources tagged with this workspace:")
    return "\n".join([head, *[f.line() for f in careful], *[f.line() for f in findings if not f.careful]])


# ------------------------------------------------------------------------------------- who approved

def approver_ok(github_login: str, approvers: list[str], *, linked: list[dict], groups: list[str],
                in_team: Callable[[str, str], bool]) -> bool:
    """Is the person GitHub says approved one of the gate's approvers? Their GitHub account must be
    linked (verified through GitHub) to a member of the workspace: a typed-in login isn't enough.

    `linked`: the workspace's members whose verified GitHub account is this login; `groups`: their
    "<workspace>/<group>"s; `in_team(org/team, login)`: GitHub's own answer."""
    login = github_login.lower()
    if not login or not any(m.get("github_id") and (m.get("github_login") or "").lower() == login for m in linked):
        return False
    for approver in approvers:
        a = approver.strip().lstrip("@").lower()
        if a.startswith("idp:"):
            continue  # an identity provider's group can't be checked against a GitHub account
        if a.startswith("group:"):
            ok = a[len("group:"):] in {g.lower() for g in groups}
        else:
            ok = in_team(a, login) if "/" in a else a == login
        if ok:
            return True
    return False


# ------------------------------------------------------------------------------------------- apply

class StackClient(Protocol):
    """The updater role's view of one account (boto3: `AwsStackClient`)."""

    def bucket(self, stack: str) -> str: ...  # the stack's CloudAccessBucketName output
    def object_sha256(self, bucket: str, key: str) -> str: ...
    def current_template(self, stack: str) -> str: ...
    def current_parameters(self, stack: str) -> list[str]: ...
    def create_change_set(self, stack: str, name: str, url: str, params: list[dict], role_arn: str) -> None: ...
    def describe_change_set(self, stack: str, name: str) -> dict: ...  # {status, reason, changes: [...]}
    def execute_change_set(self, stack: str, name: str) -> None: ...
    def delete_change_set(self, stack: str, name: str) -> None: ...
    def stack_status(self, stack: str) -> str: ...


@dataclass
class Version:
    """One approved version, as GitHub says it: the file at a commit, uploaded to one account."""

    workspace: str
    account: str
    region: str
    environment: str  # cloud-access-nonprod or cloud-access-prod
    commit: str
    text: str  # the file at that commit
    approved_by: str  # the GitHub login GitHub recorded on the environment's approval

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.text.encode()).hexdigest()

    @property
    def key(self) -> str:  # by content: the same file is the same object, whichever run uploaded it
        return f"stacks/{self.sha256}.yaml"

    def url(self, bucket: str) -> str:
        return f"https://{bucket}.s3.{self.region}.amazonaws.com/{self.key}"

    @property
    def stack(self) -> str:
        return f"valxel-{self.workspace}"

    @property
    def execution_role(self) -> str:
        return f"arn:aws:iam::{self.account}:role/valxel/valxel-{self.workspace}-cloudformation"


DONE = ("UPDATE_COMPLETE",)
ROLLED_BACK = ("UPDATE_ROLLBACK_COMPLETE", "UPDATE_ROLLBACK_FAILED", "UPDATE_FAILED")


def _wait(get: Callable[[], str], until: tuple[str, ...], fail: tuple[str, ...], *, sleep, tries: int) -> str:
    for _ in range(tries):
        status = get()
        if status in until or status in fail:
            return status
        sleep(5)
    raise CloudAccessError("CloudFormation is still working on it after the wait; check the stack's events")


def _unexpected(changes: list[dict], expected: set[str], removed: set[str]) -> str:
    """The first change the version doesn't account for, in words; "" when there's none."""
    for c in changes:
        rid, action = c.get("logical_id", ""), c.get("action", "")
        if c.get("replacement") in ("True", "Conditional"):
            return f"{rid} would be replaced"
        if action == "Remove" and rid not in removed:
            return f"{rid} would be removed, and the version doesn't say so"
        if rid not in expected:
            return f"{rid} would change, and the version doesn't say so"
    return ""


def _checked(client: StackClient, v: Version, approver_allowed: bool) -> str:
    """The account's cloud-access bucket, once the approval and the file there are the right ones."""
    if v.environment not in GATES:
        raise CloudAccessError(f"{v.environment} isn't a cloud-access environment")
    if not approver_allowed:
        raise CloudAccessError(f"{v.approved_by or 'Nobody'} approved {v.environment} in GitHub, and isn't a linked "
                               f"{GATES[v.environment].upper()} approver: nothing was applied")
    bucket = client.bucket(v.stack)
    if not bucket:
        raise CloudAccessError(f"{v.stack} has no cloud-access bucket: it's older than version 6, so it's updated "
                               "by hand once from the connections page")
    if client.object_sha256(bucket, v.key) != v.sha256:
        raise CloudAccessError("The file in the cloud-access bucket isn't the approved commit's: nothing was applied")
    return bucket


def apply(client: StackClient, v: Version, *, approver_allowed: bool, sleep=time.sleep, tries: int = 360) -> dict:
    """Apply one approved version to its account's connect stack. Refuses, changing nothing, when the
    approver isn't the gate's, the bucket holds another file, or the change set would replace or
    delete what the version doesn't say it removes."""
    bucket = _checked(client, v, approver_allowed)
    current = client.current_template(v.stack)
    findings = review(current, v.text)
    if not findings:
        return {"status": "unchanged", "findings": []}
    expected = {f.resource for f in findings}
    removed = {f.resource for f in findings if f.what.startswith("removes the")}
    new_params = set(load(v.text).get("Parameters") or {})
    params = [{"ParameterKey": k, "UsePreviousValue": True} for k in client.current_parameters(v.stack)
              if k in new_params]
    name = f"valxel-{v.commit[:12]}-{v.sha256[:8]}"
    client.create_change_set(v.stack, name, v.url(bucket), params, v.execution_role)
    cs = {}

    def created() -> str:
        cs.update(client.describe_change_set(v.stack, name))
        return cs.get("status", "")

    status = _wait(created, ("CREATE_COMPLETE",), ("FAILED",), sleep=sleep, tries=tries)
    if status == "FAILED":
        if "didn't contain changes" in cs.get("reason", "") or "No updates" in cs.get("reason", ""):
            client.delete_change_set(v.stack, name)
            return {"status": "unchanged", "findings": []}
        raise CloudAccessError(f"CloudFormation refused the version: {cs.get('reason', '')[:300]}")
    wrong = _unexpected(cs.get("changes") or [], expected, removed)
    if wrong:
        client.delete_change_set(v.stack, name)
        raise CloudAccessError(f"{wrong}: nothing was applied")
    client.execute_change_set(v.stack, name)
    status = _wait(lambda: client.stack_status(v.stack), DONE, ROLLED_BACK, sleep=sleep, tries=tries)
    if status not in DONE:
        raise CloudAccessError(f"CloudFormation didn't finish ({status}) and put the stack back as it was")
    return {"status": "applied", "change_set": name, "findings": [f.__dict__ for f in findings]}


class AwsStackClient:
    """StackClient as the account's updater role, assumed for 15 minutes with the workspace's external ID."""

    def __init__(self, *, workspace: str, account: str, region: str, external_id: str) -> None:
        import boto3  # the 'aws' extra

        role = f"arn:aws:iam::{account}:role/valxel/valxel-{workspace}-updater"
        creds = boto3.client("sts").assume_role(RoleArn=role, RoleSessionName=f"valxel-{workspace}-update"[:64],
                                                ExternalId=external_id, DurationSeconds=900)["Credentials"]
        kw = {"aws_access_key_id": creds["AccessKeyId"], "aws_secret_access_key": creds["SecretAccessKey"],
              "aws_session_token": creds["SessionToken"], "region_name": region}
        self.cfn, self.s3 = boto3.client("cloudformation", **kw), boto3.client("s3", **kw)

    def bucket(self, stack):
        outs = self.cfn.describe_stacks(StackName=stack)["Stacks"][0].get("Outputs", [])
        return next((o["OutputValue"] for o in outs if o["OutputKey"] == "CloudAccessBucketName"), "")

    def object_sha256(self, bucket, key):
        body = self.s3.get_object(Bucket=bucket, Key=key)["Body"].read()
        return hashlib.sha256(body).hexdigest()

    def current_template(self, stack):
        body = self.cfn.get_template(StackName=stack, TemplateStage="Original")["TemplateBody"]
        return body if isinstance(body, str) else json.dumps(body)

    def current_parameters(self, stack):
        return [p["ParameterKey"] for p in self.cfn.describe_stacks(StackName=stack)["Stacks"][0].get("Parameters", [])]

    def create_change_set(self, stack, name, url, params, role_arn):
        self.cfn.create_change_set(StackName=stack, ChangeSetName=name, TemplateURL=url, Parameters=params,
                                   RoleARN=role_arn, ChangeSetType="UPDATE",
                                   Capabilities=["CAPABILITY_NAMED_IAM"])

    def describe_change_set(self, stack, name):
        got = self.cfn.describe_change_set(StackName=stack, ChangeSetName=name)
        changes = [{"logical_id": c["ResourceChange"].get("LogicalResourceId", ""),
                    "action": c["ResourceChange"].get("Action", ""),
                    "replacement": c["ResourceChange"].get("Replacement", "")}
                   for c in got.get("Changes", []) if "ResourceChange" in c]
        return {"status": got.get("Status", ""), "reason": got.get("StatusReason", ""), "changes": changes}

    def execute_change_set(self, stack, name):
        self.cfn.execute_change_set(StackName=stack, ChangeSetName=name)

    def delete_change_set(self, stack, name):
        self.cfn.delete_change_set(StackName=stack, ChangeSetName=name)

    def stack_status(self, stack):
        return self.cfn.describe_stacks(StackName=stack)["Stacks"][0]["StackStatus"]


# ------------------------------------------------------------------------- from a GitHub run

def from_run(github, *, repo: str, run_id: int, path: str, environment: str, workspace: str, account: str,
             region: str) -> Version:
    """The version a cloud-access run uploaded, and who approved its environment, as GitHub says."""
    run = github.run_approvals(repo=repo, run_id=run_id)
    if run.get("head_branch") not in ("main", None, ""):
        raise CloudAccessError(f"That run is on {run['head_branch']}, not main: only merged versions are applied")
    approved = [a for a in run.get("approvals") or [] if a.get("state") == "approved"
                and environment in (a.get("environments") or [])]
    if not approved:
        raise CloudAccessError(f"Nobody has approved {environment} for that run in GitHub yet")
    # A prod run is started at G6 for the commit non-prod applied; its name carries that commit
    # (`run-name` in deploy/cloud-access/workflow.yml), shown to the approver in GitHub.
    named = (run.get("display_title") or "").split()[-1:] or [""]
    sha = named[0] if re.fullmatch(r"[0-9a-f]{40}", named[0]) else run.get("head_sha") or ""
    text = github.get_file(repo=repo, path=path, ref=sha) if sha else None
    if not text:
        raise CloudAccessError(f"{path} isn't in {repo} at {sha[:12] or 'that run'}")
    return Version(workspace=workspace, account=account, region=region, environment=environment, commit=sha,
                   text=text, approved_by=approved[-1].get("login", ""))


def allowed(services, version: Version, product_id: str) -> bool:
    """Whether the GitHub approver is a linked approver of the gate this environment needs, for the
    product whose design asked for the change."""
    gate = GATES[version.environment]
    ws = services.workspaces
    approvers = list(services.snapshot(product_id).product.approvers.get(gate, []))
    approvers += [a for a in ws.approvers(product_id).get(gate, []) if a not in approvers]
    login = version.approved_by.lower()
    linked = [m for m in ws.members(version.workspace) if (m.get("github_login") or "").lower() == login
              and m.get("status") == "active"]
    groups = ws.groups_of({m["id"] for m in linked}, {version.workspace})

    def in_team(team: str, who: str) -> bool:
        org, slug = team.split("/", 1)
        return bool(services.github.team_member(org=org, team=slug, login=who))

    return approver_ok(version.approved_by, approvers, linked=linked, groups=groups, in_team=in_team)
