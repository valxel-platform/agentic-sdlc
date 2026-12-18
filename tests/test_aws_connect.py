"""Connecting a workspace's AWS account (the sign-in design, A7): a CloudFormation stack the customer
creates from a ready-made link, whose roles trust only Valxel's account with the workspace's
external ID, then a check that assumes them."""

from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
import yaml
from fastapi.testclient import TestClient

from valxel_sdlc.api.app import create_app
from valxel_sdlc.connections import STACK_VERSION, AwsConnect, ConnectionError_, Connections, aws_health
from valxel_sdlc.web.auth import AuthConfig

WS = "wrkspc-shared"
ACCOUNT = "123456789012"
TEMPLATE = "https://valxel-public.s3.amazonaws.com/customer-stack.yaml"
TOOL = "arn:aws:iam::999999999999:role/valxel-valxel-platform-sdlc-tool"


class FakeSts:
    """Assume-role as AWS would answer it: only the roles the stack made, with the right external ID."""

    def __init__(self):
        self.stacks: dict[str, str] = {}  # role arn -> the external id it trusts
        self.calls = []
        self.version = STACK_VERSION  # the stack's valxel:stack-version tag; 0: an old stack refuses ListRoleTags

    def stack_version(self, arn, *, external_id, session, role_name):
        self(arn, external_id=external_id, session=session)
        if not self.version:
            raise RuntimeError("AccessDenied: not authorized to perform: iam:ListRoleTags")
        return self.version

    def create_stack(self, conns, workspace, account):
        for arn in AwsConnect.roles(workspace, account).values():
            self.stacks[arn] = conns.external_id(workspace)

    def __call__(self, arn, *, external_id, session):
        self.calls.append((arn, external_id, session))
        if self.stacks.get(arn) != external_id:
            raise RuntimeError(f"An error occurred (AccessDenied) when calling the AssumeRole operation: "
                               f"User is not authorized to perform: sts:AssumeRole on resource: {arn}")
        return {"Account": arn.split(":")[4], "Arn": f"{arn}/{session}"}


@pytest.fixture
def sts():
    return FakeSts()


@pytest.fixture
def conns(engine, sts):
    c = Connections(engine.services.workspaces, aws=AwsConnect(valxel_account="999999999999", template_url=TEMPLATE,
                                                               principal_arn=TOOL, assume=sts,
                                                               stack_version=sts.stack_version))
    engine.services.connections = c
    engine.services.workspaces.bootstrap_owner(WS, {"name": "Asha", "github_login": "asha", "email": "asha@farm.example"})
    return c


@pytest.fixture
def client(engine, conns):
    with TestClient(create_app(engine, auth=AuthConfig(mode="dev", secret="x" * 40), web_dist=None)) as c:
        c.post("/api/auth/dev-login", json={"login": "asha"})
        yield c


def test_the_launch_link_opens_awss_quick_create_with_this_workspaces_stack(client, conns):
    r = client.get(f"/api/workspaces/{WS}/connections/aws/launch", params={"mode": "lite", "region": "us-east-2"}).json()
    url = urlparse(r["url"])
    assert url.netloc == "console.aws.amazon.com" and parse_qs(url.query) == {"region": ["us-east-2"]}
    route, _, query = url.fragment.partition("?")
    assert route == "/stacks/quickcreate"
    q = parse_qs(query)
    assert q["templateURL"] == [TEMPLATE] and q["stackName"] == [f"valxel-{WS}"]
    assert q["param_ValxelAccountId"] == ["999999999999"] and q["param_WorkspaceId"] == [WS] and q["param_Mode"] == ["lite"]
    assert q["param_ValxelPrincipalArn"] == [TOOL]  # the roles trust only the tool's own role (fix 3)
    xid = q["param_ExternalId"][0]
    assert xid.startswith(f"valxel-{WS}-") and len(xid) > 40
    assert conns.external_id(WS) == xid  # made once, kept on the workspace
    other = conns.external_id("acme-other")
    assert other != xid
    assert "connection.aws_stack_opened" in [a["action"] for a in client.get(f"/api/workspaces/{WS}/audit").json()]
    r = client.get(f"/api/workspaces/{WS}/connections/aws/launch", params={"mode": "self-hosted"})
    assert r.status_code == 409 and "lite or full" in r.json()["detail"]


def test_checking_assumes_both_roles_with_the_external_id_and_records_the_account(client, conns, sts):
    sts.create_stack(conns, WS, ACCOUNT)
    r = client.post(f"/api/workspaces/{WS}/connections/aws/check", json={"account": "1234-5678-9012", "mode": "lite"})
    assert r.status_code == 200, r.text
    c = r.json()
    assert c["account"] == ACCOUNT and c["status"] == "connected"
    assert c["reach"] == {"account_id": ACCOUNT, "mode": "lite",
                          "deploy_role": f"arn:aws:iam::{ACCOUNT}:role/valxel/valxel-{WS}-deploy",
                          "agents_role": f"arn:aws:iam::{ACCOUNT}:role/valxel/valxel-{WS}-agents"}
    assert {x[1] for x in sts.calls} == {conns.external_id(WS)} and len(sts.calls) == 2
    page = {t["tool"]: t for t in client.get(f"/api/workspaces/{WS}/connections").json()}
    assert page["aws"]["status"] == "connected" and page["aws"]["available"] is True


@pytest.mark.parametrize("account, setup, why", [
    (ACCOUNT, None, "the stack isn't there"),                       # not created yet, failed or deleted
    (ACCOUNT, "other-workspace", "the stack isn't there"),          # made for another workspace's external ID
    ("12345", None, "12 digits"),
])
def test_a_check_that_fails_says_why_in_plain_words(client, conns, sts, account, setup, why):
    if setup == "other-workspace":
        for arn in AwsConnect.roles(WS, ACCOUNT).values():
            sts.stacks[arn] = conns.external_id("someone-else")
    r = client.post(f"/api/workspaces/{WS}/connections/aws/check", json={"account": account.ljust(12, "x")[:14]
                                                                          if account == "12345" else account})
    assert r.status_code == 422 and why in r.json()["detail"]
    assert {t["tool"]: t for t in client.get(f"/api/workspaces/{WS}/connections").json()}["aws"]["status"] == "not_connected"


def test_a_role_answering_from_another_account_is_refused(conns):
    aws = AwsConnect(valxel_account="9" * 12, template_url=TEMPLATE, principal_arn=TOOL,
                     assume=lambda arn, **kw: {"Account": "000000000000"}, stack_version=lambda *a, **kw: 2)
    with pytest.raises(ConnectionError_, match="answered from account 000000000000"):
        aws.check(WS, account=ACCOUNT, external_id="x")


def test_only_admins_connect_aws(client, engine):
    _, token = engine.services.workspaces.invite(WS, {"github_login": "vic"}, role="member", actor="asha")
    engine.services.workspaces.accept(WS, token, login="vic")
    client.post("/api/auth/dev-login", json={"login": "vic"})
    assert client.get(f"/api/workspaces/{WS}/connections/aws/launch", params={"mode": "lite"}).status_code == 403
    assert client.post(f"/api/workspaces/{WS}/connections/aws/check", json={"account": ACCOUNT}).status_code == 403


def test_a_deleted_stack_shows_within_the_hour(conns, sts):
    sts.create_stack(conns, WS, ACCOUNT)
    conns.aws_check(WS, account=ACCOUNT, mode="full", actor="asha")
    conns.health_checks["aws"] = aws_health(conns)
    assert conns.check(WS) == []
    sts.stacks.clear()  # the customer deleted the stack
    [c] = conns.check(WS)
    assert c["status"] == "needs_attention" and "the stack isn't there" in c["last_error"]


class _CfnLoader(yaml.SafeLoader):
    pass


for _tag in ("!Ref", "!Sub", "!GetAtt", "!If", "!Equals", "!Not", "!Join"):
    _CfnLoader.add_multi_constructor(_tag, lambda loader, suffix, node: (
        loader.construct_sequence(node) if isinstance(node, yaml.SequenceNode) else
        loader.construct_mapping(node) if isinstance(node, yaml.MappingNode) else loader.construct_scalar(node)))
    _CfnLoader.add_constructor(_tag, lambda loader, node: (
        loader.construct_sequence(node) if isinstance(node, yaml.SequenceNode) else
        loader.construct_mapping(node) if isinstance(node, yaml.MappingNode) else loader.construct_scalar(node)))


def _stack() -> dict:
    from valxel_sdlc.cloud_access import load

    return load((Path(__file__).parent.parent / "deploy" / "customer-stack.yaml").read_text())


def test_every_role_trusts_only_valxel_with_the_external_id_and_acts_only_on_tagged_resources():
    t = _stack()
    roles = {k: v["Properties"] for k, v in t["Resources"].items() if v["Type"] == "AWS::IAM::Role"}
    assumed_by_valxel = {k for k, p in roles.items()
                         if any("AWS" in s["Principal"] for s in p["AssumeRolePolicyDocument"]["Statement"])}
    # The updater (version 6) applies approved versions only: tests/test_cloud_access.py.
    assert assumed_by_valxel == {"AgentsRole", "DeployRoleLite", "DeployRoleFull", "GrafanaReaderRole", "UpdaterRole"}
    for k in assumed_by_valxel - {"GrafanaReaderRole", "UpdaterRole"}:
        [stmt] = roles[k]["AssumeRolePolicyDocument"]["Statement"]
        assert stmt["Principal"]["AWS"].endswith(":iam::${ValxelAccountId}:root")
        # Fix 3 (ADR 0008): the external ID alone isn't enough; only the tool's own role may assume.
        assert stmt["Condition"] == {"StringEquals": {"sts:ExternalId": "ExternalId",
                                                      "aws:PrincipalArn": "ValxelPrincipalArn"}}
        assert {"Key": "valxel:stack-version", "Value": str(STACK_VERSION)} in roles[k]["Tags"]
        assert roles[k]["Path"] == "/valxel/" and roles[k]["MaxSessionDuration"] == 3600
    # Agents see metadata, never data: ViewOnlyAccess, not ReadOnlyAccess.
    assert [a.rsplit("/", 1)[-1] for a in roles["AgentsRole"]["ManagedPolicyArns"]] == ["ViewOnlyAccess"]
    # What can't carry a tag condition is narrowed another way, and each is named here with how.
    narrowed = {
        "Look": None, "WhatANewVmUses": None, "LogGroupsList": None,
        "TagOnlyWhenCreating": "ec2:CreateAction", "NetworkTagOnlyWhenCreating": "ec2:CreateAction",
        "PassOnlyThisStacksRoles": "Role.Arn",                     # this stack's roles, by ARN
        "KeyAliases": "alias/valxel-",                             # aliases named valxel-*
        "ClusterAndFlowLogs": "log-group:/aws/",                   # EKS's and flow logs' groups only
        "PlaneZones": "route53:CreateHostedZone",                  # Route 53 has no tag conditions
        "PlaneState": "StateBucket",                               # this stack's bucket only
        "ServiceLinkedRolesForPlanes": "iam:AWSServiceName",       # named AWS services only
        "ComponentRolesUnderTheBoundary": "iam:PermissionsBoundary",
        "ManageComponentRoles": "role/vx-*", "PassComponentRolesToPods": "iam:PassedToService",
        "NoBoundaryEscape": "Deny",
        # The catalog's alarms and the plane's AlarmRouting: vx-* names (connections and API
        # destinations take no tags); DescribeAlarms has no resource-level scoping and only reads.
        "CatalogAlarms": "alarm:vx-*", "ReadAlarms": "cloudwatch:DescribeAlarms",
        "AlarmRouting": "rule/vx-*",
        "UptimeChecks": "route53:CreateHealthCheck",               # Route 53 has no tag conditions
        "LogMetricFilters": "log-group:/aws/containerinsights/",  # metric filters take no tags
        # The platform's heartbeats on the plane (platform-foundation docs/heartbeats.md): by name.
        "PlatformHeartbeatLogs": "log-group:/valxel/*", "PlatformHeartbeatAlarms": "alarm:valxel-*-heartbeat-*",
        "PlatformHeartbeatAlarmsRead": "cloudwatch:DescribeAlarms", "OperatorTopic": "valxel-*-operator",
    }
    for k in ("DeployRoleLite", "DeployRoleFull", "CrossplaneRole"):
        stmts = [s for p in roles[k]["Policies"] for s in p["PolicyDocument"]["Statement"]]
        changing = [s for s in stmts if s.get("Sid") not in narrowed]
        assert changing and all("valxel:workspace" in str(s.get("Condition")) for s in changing), k
        for s in stmts:
            how = narrowed.get(s.get("Sid"))
            if how:
                assert how in str(s), (k, s.get("Sid"))
    assert t["Parameters"]["ExternalId"]["NoEcho"] is True


def test_grafana_reads_only_metrics_and_only_if_asked():
    """Option: the tools cluster's Grafana role reads the products' CloudWatch metrics, nothing else."""
    t = _stack()
    r = t["Resources"]["GrafanaReaderRole"]
    assert r["Condition"] == "Grafana" and t["Parameters"]["GrafanaPrincipalArn"]["Default"] == ""
    p = r["Properties"]
    [stmt] = p["AssumeRolePolicyDocument"]["Statement"]
    assert stmt["Principal"]["AWS"].endswith(":iam::${ValxelAccountId}:root")
    assert stmt["Condition"] == {"StringEquals": {"aws:PrincipalArn": "GrafanaPrincipalArn"}}
    assert "ManagedPolicyArns" not in p and p["Path"] == "/valxel/"
    [policy] = p["Policies"]
    assert [s["Action"] for s in policy["PolicyDocument"]["Statement"]] == [["cloudwatch:GetMetricData",
                                                                              "cloudwatch:ListMetrics"]]


def test_the_launch_link_names_grafanas_role_when_there_is_one():
    env = {"VALXEL_AWS_ACCOUNT_ID": "999999999999", "VALXEL_AWS_STACK_TEMPLATE_URL": TEMPLATE,
           "VALXEL_AWS_PRINCIPAL_ARN": TOOL}
    assert "GrafanaPrincipalArn" not in AwsConnect.from_env(env).launch_url(WS, external_id="x" * 20, mode="full",
                                                                              region="us-east-1")
    grafana = "arn:aws:iam::999999999999:role/valxel-platform-grafana"
    url = AwsConnect.from_env(env | {"VALXEL_GRAFANA_AWS_ROLE_ARN": grafana}).launch_url(
        WS, external_id="x" * 20, mode="full", region="us-east-1")
    assert "param_GrafanaPrincipalArn=arn%3Aaws%3Aiam%3A%3A999999999999%3Arole%2Fvalxel-platform-grafana" in url
    with pytest.raises(RuntimeError, match="VALXEL_GRAFANA_AWS_ROLE_ARN must be a role in Valxel's account"):
        AwsConnect.from_env(env | {"VALXEL_GRAFANA_AWS_ROLE_ARN": "arn:aws:iam::111111111111:role/g"})


def test_a_known_account_is_named_and_valxel_checks_it_by_itself(client, conns, sts):
    r = client.get(f"/api/workspaces/{WS}/connections/aws/launch",
                   params={"mode": "full", "region": "us-east-1", "account": ACCOUNT}).json()
    assert r["sign_in"] == f"Sign in to AWS account {ACCOUNT} before you create the stack"
    poll = f"/api/workspaces/{WS}/connections/aws/poll"
    assert client.get(poll, params={"account": ACCOUNT}).json()["status"] == "waiting"
    sts.create_stack(conns, WS, ACCOUNT)
    done = client.get(poll, params={"account": "1234-5678-9012"}).json()
    assert done["status"] == "connected" and done["connection"]["reach"]["mode"] == "full"


def test_an_old_stack_is_flagged_but_keeps_working(conns, sts):
    """A stack made before fix 3 trusts any role in Valxel's account that has the external ID: the
    hourly check says so until the customer updates it, and nothing breaks in between."""
    sts.create_stack(conns, WS, ACCOUNT)
    conns.aws_check(WS, account=ACCOUNT, mode="full", actor="asha")
    conns.health_checks["aws"] = aws_health(conns)
    assert conns.check(WS) == []
    sts.version = 0
    [c] = conns.check(WS)
    assert c["status"] == "needs_attention" and "any role in Valxel's account" in c["last_error"]


def test_a_full_mode_stack_without_the_data_plane_roles_is_asked_to_update(conns, sts):
    """Version 2 trusts only the tool's role but has no roles for data planes: a full-mode
    connection says so; a lite one, which builds no planes, doesn't."""
    sts.create_stack(conns, WS, ACCOUNT)
    conns.aws_check(WS, account=ACCOUNT, mode="full", actor="asha")
    conns.health_checks["aws"] = aws_health(conns)
    sts.version = 2
    [c] = conns.check(WS)
    assert c["status"] == "needs_attention" and "build your data planes" in c["last_error"]
    # Lite builds no planes, but every stack takes version 6 once (later versions arrive by approval).
    conns.aws_check(WS, account=ACCOUNT, mode="lite", actor="asha")
    [c] = conns.check(WS)
    assert "once more" in c["last_error"] and "approval in GitHub" in c["last_error"]


def test_the_tools_role_must_be_named_and_in_valxels_account():
    env = {"VALXEL_AWS_ACCOUNT_ID": "999999999999", "VALXEL_AWS_STACK_TEMPLATE_URL": TEMPLATE}
    with pytest.raises(RuntimeError, match="VALXEL_AWS_PRINCIPAL_ARN is not set"):
        AwsConnect.from_env(env)
    with pytest.raises(RuntimeError, match="a role in Valxel's account"):
        AwsConnect.from_env(env | {"VALXEL_AWS_PRINCIPAL_ARN": "arn:aws:iam::111111111111:role/elsewhere"})
    with pytest.raises(RuntimeError, match="a role in Valxel's account"):
        AwsConnect.from_env(env | {"VALXEL_AWS_PRINCIPAL_ARN": "arn:aws:iam::999999999999:root"})
    assert AwsConnect.from_env(env | {"VALXEL_AWS_PRINCIPAL_ARN": TOOL}).principal_arn == TOOL
    assert AwsConnect.from_env({}) is None


def test_full_mode_gives_the_planes_their_roles_and_the_deploy_role_makes_no_iam():
    """Data planes (platform-foundation tofu/stacks/product-plane-aws): every role a plane uses is made
    here, trusting Pod Identity or one AWS service; the deploy role may pass only these, and creates no
    IAM role or policy itself."""
    t = _stack()
    res = t["Resources"]
    plane_roles = ["FlowLogsRole", "EbsCsiRole", "DbLoginsRole", "CertManagerRole", "ExternalSecretsRole",
                   "ObservabilityRole", "TelemetryRole"]
    for k in plane_roles:
        r = res[k]
        assert r["Condition"] == "Full" and r["Properties"]["Path"] == "/valxel/", k
        principals = [s["Principal"] for s in r["Properties"]["AssumeRolePolicyDocument"]["Statement"]]
        assert all(set(p) == {"Service"} for p in principals), k  # never a person, never Valxel's account
    deploy = [s for p in res["DeployRoleFull"]["Properties"]["Policies"] for s in p["PolicyDocument"]["Statement"]]
    actions = [a for s in deploy if s["Effect"] == "Allow" for a in (s["Action"] if isinstance(s["Action"], list)
                                                                     else [s["Action"]])]
    assert not [a for a in actions if a.startswith("iam:") and a not in ("iam:PassRole", "iam:CreateServiceLinkedRole")]
    passed = next(s for s in deploy if s.get("Sid") == "PassOnlyThisStacksRoles")["Resource"]
    assert {f"{k}.Arn" for k in plane_roles} <= set(passed)
    # Component roles: vx-* only, always under the workload boundary, which denies IAM.
    boundary = res["WorkloadBoundary"]["Properties"]["PolicyDocument"]["Statement"]
    assert any(s["Effect"] == "Deny" and "iam:*" in s["Action"] for s in boundary)
    # The state bucket: versioned, encrypted, never public, TLS only, kept if the stack goes.
    b = res["StateBucket"]
    assert b["DeletionPolicy"] == "Retain" and b["Properties"]["VersioningConfiguration"] == {"Status": "Enabled"}
    assert all(b["Properties"]["PublicAccessBlockConfiguration"].values())
    assert res["StateBucketPolicy"]["Properties"]["PolicyDocument"]["Statement"][0]["Effect"] == "Deny"
