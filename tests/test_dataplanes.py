"""A new product's cloud accounts, asked at inception (cloud/onboarding.py), and its data planes on
Google Cloud and Azure, built by the tool at the product gate (dataplanes.py)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
import yaml

from valxel_sdlc import dataplanes, environments
from valxel_sdlc.cloud import onboarding
from valxel_sdlc.intake import Draft, IntakeAgent, IntakeSession
from valxel_sdlc.resources import check_cloud

GCP = {"provider": "gcp", "region": "us-central1",
       "accounts": {"dev": "acme-cln-nonprod", "staging": "acme-cln-nonprod", "production": "acme-cln-prod"}}
SUB_NP, SUB_P = "1b2c3d4e-0000-4000-8000-000000000001", "1b2c3d4e-0000-4000-8000-000000000002"
AZURE = {"provider": "azure", "region": "eastus2", "accounts": {"dev": SUB_NP, "staging": SUB_NP, "production": SUB_P}}
AWS = {"provider": "aws", "region": "us-east-1",
       "accounts": {"dev": "111111111111", "staging": "111111111111", "production": "222222222222"}}
SETTINGS = {"image": "ghcr.io/valxel-platform/plane-builder:main@sha256:" + "a" * 64, "namespace": "valxel",
            "service_account": "valxel", "domain": "planes.example.com", "control_plane_domain": "cp.example.com",
            "acme_email": "ops@example.com", "admin_cidrs": {"valxel-0": "203.0.113.10/32"}, "gitops_branch": "main",
            "db_logins_image": "ghcr.io/valxel-platform/db-logins:main@sha256:" + "b" * 64,
            "observer_secret": ("plane-observer-client", "observer"), "signals_url": "https://valxel.example.com"}


# ------------------------------------------------------------------------------ onboarding

@pytest.mark.parametrize("cloud,text,want", [
    ("gcp", "non-production: acme-cln-dev, production: acme-cln-prod, region: us-central1",
     ({"non_production": "acme-cln-dev", "production": "acme-cln-prod"}, "us-central1")),
    ("gcp", "nonprod=acme-cln-dev prod=acme-cln-prod region=europe-west4",
     ({"non_production": "acme-cln-dev", "production": "acme-cln-prod"}, "europe-west4")),
    ("azure", f"{SUB_NP} and {SUB_P}, region: eastus2", ({"non_production": SUB_NP, "production": SUB_P}, "eastus2")),
    ("aws", "production: 222222222222, non-production: 111111111111, region: us-east-1",
     ({"non_production": "111111111111", "production": "222222222222"}, "us-east-1")),
])
def test_the_two_accounts_and_the_region_are_read_from_what_was_said(cloud, text, want):
    got, why = onboarding.parse(cloud, text)
    assert not why and (got["accounts"], got["region"]) == want


@pytest.mark.parametrize("text,says", [
    ("non-production: acme-cln, production: acme-cln, region: us-central1", "Production needs a project of its own"),
    ("non-production: acme-cln-dev, production: acme-cln-prod", "Which region"),
    ("production: acme-cln-prod, region: us-central1", "non-production project ID"),
])
def test_what_is_missing_or_wrong_is_said(text, says):
    got, why = onboarding.parse("gcp", text)
    assert not got and says in why


def test_the_guide_links_to_the_clouds_own_pages_and_never_signs_anyone_up():
    for cloud in ("aws", "gcp", "azure"):
        g = onboarding.guide(cloud, "CLN")
        assert all(u.startswith("https://") for u in g["links"].values())
        text = onboarding.guide_text(cloud, "CLN")
        assert "can't open" in text and g["links"]["sign_up"] in text and "connections page" in text
    assert "https://console.cloud.google.com/projectcreate" in onboarding.guide_text("gcp")
    # Grouped per workspace, so one bill shows each account's share.
    grouped = {c: onboarding.guide_text(c, "CLN", "wrkspc-shared") for c in ("aws", "gcp", "azure")}
    assert "organizational unit" in grouped["aws"] and "folder" in grouped["gcp"]
    assert "management group" in grouped["azure"]
    assert all("valxel-wrkspc-shared" in t for t in grouped.values())


def test_runtime_cloud_puts_dev_and_staging_in_the_non_production_account():
    rc = onboarding.runtime_cloud("gcp", {"non_production": "a-nonprod", "production": "a-prod"}, "us-central1")
    assert rc == {"provider": "gcp", "region": "us-central1", "placement": "dedicated",
                  "accounts": {"dev": "a-nonprod", "staging": "a-nonprod", "production": "a-prod"}}
    assert onboarding.plane_accounts(rc) == {"non_production": "a-nonprod", "production": "a-prod"}


def test_dev_and_staging_may_share_an_account_but_production_may_not():
    catalog = {"cloud": "gcp", "regions": {"general": ["us-central1"]}}
    pipeline = ["dev", "staging", "production"]
    assert check_cloud(GCP, "general", pipeline, catalog) == []
    same = {**GCP, "accounts": {"dev": "acme-cln-prod", "staging": "acme-cln-nonprod", "production": "acme-cln-prod"}}
    problems = check_cloud(same, "general", pipeline, catalog)
    assert any("production needs its own Google Cloud project" in p for p in problems)


# ------------------------------------------------------------------------------ inception asks

class _Settings:
    mode = "stub"


def _agent():
    return IntakeAgent(SimpleNamespace(settings=_Settings(), registry=None))


def _product_session(monkeypatch, cloud="gcp"):
    monkeypatch.setenv("VALXEL_CLOUD", cloud)
    s = IntakeSession(id="s1", owner="sunil", lanes=[], starter=True)
    s.draft = Draft(size="product", problem="Clinic notes", name="CLN", org="acme")
    return s


def test_the_question_names_the_installations_cloud_and_offers_help(monkeypatch):
    agent, s = _agent(), _product_session(monkeypatch)
    q = agent._next_question(s)
    assert s.awaiting == "cloud" and q.startswith("CLN will run on Google Cloud") and "two projects" in q
    assert s.options == ["I have them", "Help me create them", "Set them up later"]
    help_ = agent._answer_cloud(s, "Help me create them")
    assert "https://console.cloud.google.com/projectcreate" in help_ and s.awaiting == "cloud"
    asked = agent._answer_cloud(s, "I have them")
    assert asked.startswith("Give the two project IDs") and s.draft.cloud == ""
    assert agent._answer_cloud(s, "non-production: acme-cln-dev, production: acme-cln-prod, region: us-central1") == ""
    assert (s.draft.cloud, s.draft.region) == ("given", "us-central1")


def test_later_is_fine_and_leave_the_rest_means_later(monkeypatch):
    agent, s = _agent(), _product_session(monkeypatch, "azure")
    assert agent._answer_cloud(s, "Set them up later") == "" and s.draft.cloud == "later"
    s2 = _product_session(monkeypatch, "azure")
    agent._delegate_rest(s2)
    assert s2.draft.cloud == "later"


def test_product_yaml_carries_runtime_cloud_when_the_accounts_were_given():
    from valxel_sdlc.inception import Vision
    from valxel_sdlc.inception.setup import _runtime_cloud

    v = Vision(name="CLN", org="acme", vision="x",
               cloud={"provider": "gcp", "region": "us-central1",
                      "accounts": {"non_production": "acme-cln-nonprod", "production": "acme-cln-prod"}})
    assert _runtime_cloud(v) == {"cloud": {**GCP, "placement": "dedicated"}}
    assert _runtime_cloud(Vision(name="CLN", org="acme", vision="x", cloud={"provider": "gcp", "later": True})) == {}


# ------------------------------------------------------------------------------ the planes

def test_plane_vars_follow_the_stacks_variables():
    np_ = dataplanes.plane_vars("CLN", "non_production", GCP, SETTINGS)
    assert np_["project"] == "acme-cln-nonprod" and np_["name"] == "cln-nonprod" and np_["zone_count"] == 1
    assert np_["nodes"]["spot"] and np_["domain"] == "cln-nonprod.planes.example.com"
    assert np_["cluster_vars"] == {"db_logins_image": SETTINGS["db_logins_image"],
                                   "signals_url": "https://valxel.example.com"}
    p = dataplanes.plane_vars("CLN", "production", AZURE, SETTINGS, zones=3)
    assert p["location"] == "eastus2" and p["zones"] == ["1", "2", "3"] and not p["nodes"]["spot"]
    with pytest.raises(ValueError):
        dataplanes.plane_vars("CLN", "production", {"provider": "oci", "accounts": {}}, SETTINGS)
    # Azure keys stay in the HSM only for a PHI or payments product's production plane.
    assert dataplanes.plane_vars("CLN", "production", AZURE, SETTINGS, data_class="phi")["hsm_keys"] is True
    assert dataplanes.plane_vars("CLN", "non_production", AZURE, SETTINGS, data_class="phi")["hsm_keys"] is False
    assert dataplanes.plane_vars("CLN", "production", AZURE, SETTINGS)["hsm_keys"] is False
    # AWS: the connect stack's roles by ARN, under the workspace it was made for; no external ID here.
    a = dataplanes.plane_vars("CLN", "non_production", AWS, SETTINGS, workspace="Acme")
    assert a["region"] == "us-east-1" and a["workspace"] == "acme" and a["nodes"]["spot"]
    assert a["roles"]["deploy"] == "arn:aws:iam::111111111111:role/valxel/valxel-acme-deploy"
    assert a["roles"]["cluster"].endswith("valxel-acme-eks-cluster") and len(a["roles"]) == 11
    assert a["workload_boundary_arn"] == "arn:aws:iam::111111111111:policy/valxel/valxel-acme-workload-boundary"
    assert "external_id" not in json.dumps(a)
    with pytest.raises(ValueError):
        dataplanes.plane_vars("CLN", "production", AWS, SETTINGS)  # whose connect stack?


def test_state_stays_in_the_customers_account_where_the_connect_template_put_it():
    assert dataplanes.state_location("gcp", "acme-cln-prod") == {"STATE_BUCKET": "acme-cln-prod-valxel-state"}
    assert dataplanes.state_location("azure", SUB_P) == {"STATE_ACCOUNT": "vxst1b2c3d4e000040008000"}
    assert dataplanes.state_location("aws", "111111111111", "Acme") == {
        "STATE_BUCKET": "valxel-acme-state-111111111111"}  # the connect stack's StateBucket


class FakeRunner:
    def __init__(self, states=None):
        self.states, self.started = dict(states or {}), {}

    def status(self, name):
        return self.states.get(name, {"state": "absent"})

    def start(self, name, *, args, env, files, secrets=None):
        self.started[name] = {"args": args, "env": env, "secrets": secrets or {},
                              "vars": json.loads(files["terraform.tfvars.json"])}
        self.states[name] = {"state": "running"}

    def put_secret(self, name, data):
        self.secrets = {**getattr(self, "secrets", {}), name: data}

    def delete_secret(self, name):
        self.deleted = [*getattr(self, "deleted", []), name]
        getattr(self, "secrets", {}).pop(name, None)


class FakeStore:
    def __init__(self, rows):
        self.rows = rows

    def list(self, kind, workspace=None):
        return list(self.rows)


class FakeGitHub:
    def __init__(self):
        self.files, self.prs = {}, []

    def put_file(self, *, repo, branch, path, content, message):
        self.files[path] = content

    def open_pr(self, **kw):
        self.prs.append(kw)
        return {"url": f"https://github.com/acme/infra/pull/{len(self.prs)}"}


def _services(rows, ready=()):
    oc = SimpleNamespace(data_plane=lambda name, namespace=None: {"state": "ready" if name in ready else "absent"})
    return SimpleNamespace(connections=SimpleNamespace(store=FakeStore(rows)), github=FakeGitHub(), openchoreo=oc)


def _conn(tool, account, mode="full", **reach):
    return {"tool": tool, "account": account, "status": "connected", "reach": {"mode": mode, **reach}}


def test_nothing_starts_until_the_accounts_are_known_and_connected_in_full_mode():
    runner = FakeRunner()
    out = dataplanes.build(_services([]), product_id="CLN", cloud={"provider": "gcp"}, approver="maria",
                           runner=runner, s=SETTINGS, infra_repo="acme/infra")
    assert "set runtime.cloud" in out["waiting"][0] and not runner.started
    out = dataplanes.build(_services([_conn("gcp", "acme-cln-nonprod", mode="lite")]), product_id="CLN", cloud=GCP,
                           approver="maria", runner=runner, s=SETTINGS, infra_repo="acme/infra")
    assert out["planes"]["cln-nonprod"]["why"].endswith("connect it again in full mode")
    assert out["planes"]["cln-prod"]["why"].startswith("connect project acme-cln-prod in full mode")
    assert not runner.started
    unset = dataplanes.build(_services([]), product_id="CLN", cloud=GCP, approver="maria", runner=runner,
                             s={**SETTINGS, "image": ""}, infra_repo="acme/infra")
    assert "VALXEL_PLANE_BUILDER_IMAGE" in unset["waiting"][0]


def test_a_connected_project_gets_a_job_acting_as_its_deploy_account():
    runner = FakeRunner()
    svc = _services([_conn("gcp", "acme-cln-nonprod"), _conn("gcp", "acme-cln-prod")])
    out = dataplanes.build(svc, product_id="CLN", cloud=GCP, approver="maria", runner=runner, s=SETTINGS,
                           infra_repo="acme/infra")
    assert {p["state"] for p in out["planes"].values()} == {"building"}
    job = runner.started["plane-apply-cln-prod"]
    assert job["args"] == ["gcp", "apply"]
    assert job["env"]["GOOGLE_IMPERSONATE_SERVICE_ACCOUNT"] == "valxel-deploy@acme-cln-prod.iam.gserviceaccount.com"
    assert job["env"]["STATE_BUCKET"] == "acme-cln-prod-valxel-state" and job["env"]["PLANE"] == "cln-prod"
    assert job["vars"]["project"] == "acme-cln-prod" and job["vars"]["env"] == "prod"
    # The observer's client secret reaches the plane from a Secret, never through the variables file.
    assert job["secrets"] == {"TF_VAR_observer_client_secret": ("plane-observer-client", "observer")}
    assert "observer" not in json.dumps(job["vars"])
    again = dataplanes.build(svc, product_id="CLN", cloud=GCP, approver="maria", runner=runner, s=SETTINGS,
                             infra_repo="acme/infra")
    assert len(runner.started) == 2 and all(p["state"] == "building" for p in again["planes"].values())


def test_an_azure_job_signs_in_through_the_tools_federated_token():
    runner = FakeRunner()
    reach = {"tenant": "t-1", "deploy_client_id": "c-1"}
    svc = _services([_conn("azure", SUB_NP, **reach), _conn("azure", SUB_P, **reach)])
    dataplanes.build(svc, product_id="CLN", cloud=AZURE, approver="maria", runner=runner, s=SETTINGS,
                     infra_repo="acme/infra")
    env = runner.started["plane-apply-cln-nonprod"]["env"]
    assert env["ARM_USE_OIDC"] == "true" and env["ARM_CLIENT_ID"] == "c-1" and env["ARM_TENANT_ID"] == "t-1"
    assert env["ARM_SUBSCRIPTION_ID"] == SUB_NP and env["STATE_ACCOUNT"].startswith("vxst")


def test_an_aws_job_assumes_the_deploy_role_with_the_external_id_from_a_secret():
    runner = FakeRunner()
    rows = [{**_conn("aws", a), "workspace": "acme"} for a in ("111111111111", "222222222222")]
    svc = _services(rows)
    svc.connections.external_id = lambda ws: f"xid-of-{ws}"
    dataplanes.build(svc, product_id="CLN", cloud=AWS, approver="maria", runner=runner, s=SETTINGS,
                     infra_repo="acme/infra")
    job = runner.started["plane-apply-cln-prod"]
    assert job["args"] == ["aws", "apply"]
    assert job["env"]["DEPLOY_ROLE_ARN"] == "arn:aws:iam::222222222222:role/valxel/valxel-acme-deploy"
    assert job["env"]["AWS_REGION"] == "us-east-1"
    assert job["env"]["STATE_BUCKET"] == "valxel-acme-state-222222222222"
    # The external ID reaches the Job only from its own Secret: never its spec, never the variables.
    assert job["secrets"]["EXTERNAL_ID"] == job["secrets"]["TF_VAR_external_id"] == ("cln-prod-aws-external-id",
                                                                                       "external_id")
    assert runner.secrets["cln-prod-aws-external-id"] == {"external_id": "xid-of-acme"}
    assert "xid-of-acme" not in json.dumps({k: v for k, v in job.items() if k != "secrets"})
    # Once the Job has finished, its Secret goes.
    runner.states["plane-apply-cln-prod"] = {"state": "failed", "log": "boom"}
    dataplanes.build(svc, product_id="CLN", cloud=AWS, approver="maria", runner=runner, s=SETTINGS,
                     infra_repo="acme/infra")
    assert "cln-prod-aws-external-id" in runner.deleted and "cln-prod-aws-external-id" not in runner.secrets


def test_a_built_plane_is_registered_by_a_pull_request_and_a_failed_one_says_where_to_look(monkeypatch):
    out_np = {"name": "cln-nonprod", "domain": "cln-nonprod.planes.example.com", "endpoint": "1.2.3.4",
              "name_servers": ["ns1.example."]}
    runner = FakeRunner({"plane-apply-cln-nonprod": {"state": "succeeded", "output": out_np},
                         "plane-apply-cln-prod": {"state": "failed", "log": "Error: quota"}})
    svc = _services([_conn("gcp", "acme-cln-nonprod"), _conn("gcp", "acme-cln-prod")])
    monkeypatch.setattr(dataplanes, "read_agent_ca",
                        lambda provider, out, tok, secret_ref=dataplanes.AGENT_SECRET:
                        f"-----BEGIN CERTIFICATE-----\n{secret_ref[0]}\n-----END CERTIFICATE-----")
    out = dataplanes.build(svc, product_id="CLN", cloud=GCP, approver="maria", runner=runner, s=SETTINGS,
                           infra_repo="acme/infra", token=lambda *a: "tok")
    np_, p = out["planes"]["cln-nonprod"], out["planes"]["cln-prod"]
    assert np_["state"] == "registering" and np_["pr"].endswith("/pull/1")
    assert np_["delegate"] == {"domain": "cln-nonprod.planes.example.com", "name_servers": ["ns1.example."]}
    obs, doc = yaml.safe_load_all(svc.github.files["gitops/clusters/tools/planes/cln-nonprod.yaml"])
    # The plane's own observability plane, which its data plane reports to; each with its agent's CA.
    assert obs["kind"] == "ClusterObservabilityPlane" and obs["spec"]["planeID"] == "cln-nonprod"
    assert obs["spec"]["observerURL"] == "https://observer.cln-nonprod.planes.example.com"
    assert "openchoreo-observability-plane" in obs["spec"]["clusterAgent"]["clientCA"]["value"]
    assert doc["kind"] == "ClusterDataPlane" and doc["spec"]["planeID"] == "cln-nonprod"
    assert "openchoreo-data-plane" in doc["spec"]["clusterAgent"]["clientCA"]["value"]
    assert doc["spec"]["observabilityPlaneRef"] == {"kind": "ClusterObservabilityPlane", "name": "cln-nonprod"}
    assert doc["spec"]["gateway"]["ingress"]["external"]["https"]["host"] == "apps.cln-nonprod.planes.example.com"
    assert p["state"] == "failed" and "Error: quota" in p["log"]
    done = dataplanes.build(_services([_conn("gcp", "acme-cln-nonprod"), _conn("gcp", "acme-cln-prod")],
                                      ready=("cln-nonprod",)), product_id="CLN", cloud=GCP, approver="maria",
                            runner=runner, s=SETTINGS, infra_repo="acme/infra", token=lambda *a: "tok")
    assert done["planes"]["cln-nonprod"]["state"] == "registered"


def test_azure_planes_propose_the_products_telemetry_file_once_both_are_built(monkeypatch):
    from valxel_sdlc import platform_products

    proposed = []
    monkeypatch.setattr(platform_products, "propose", lambda services, **kw: proposed.append(kw) or {"url": "pr"})
    monkeypatch.setattr(dataplanes, "read_agent_ca", lambda *a, **k: "-----BEGIN CERTIFICATE-----")
    rows = [_conn("azure", SUB_NP, tenant="t-1", deploy_client_id="c-1"),
            _conn("azure", SUB_P, tenant="t-1", deploy_client_id="c-1")]
    built = {"state": "succeeded", "output": {"name": "x", "domain": "x.planes.example.com"}}
    runner = FakeRunner({"plane-apply-cln-nonprod": built, "plane-apply-cln-prod": {"state": "running"}})
    out = dataplanes.build(_services(rows), product_id="CLN", cloud=AZURE, approver="maria", runner=runner,
                           s=SETTINGS, infra_repo="acme/infra", token=lambda *a: "tok")
    assert "telemetry" not in out and not proposed  # its Azure Monitor workspace may not exist yet
    runner.states["plane-apply-cln-prod"] = built
    out = dataplanes.build(_services(rows), product_id="CLN", cloud=AZURE, approver="maria", runner=runner,
                           s=SETTINGS, infra_repo="acme/infra", token=lambda *a: "tok")
    assert out["telemetry"] == {"url": "pr"}
    assert proposed[0]["product_id"] == "CLN" and proposed[0]["cloud"] == AZURE


def test_a_plane_still_installing_waits_for_its_agent():
    runner = FakeRunner({"plane-apply-cln-nonprod": {"state": "succeeded", "output": {"name": "cln-nonprod"}}})
    svc = _services([_conn("gcp", "acme-cln-nonprod")])

    def no_ca(*a):
        raise ConnectionError("refused")

    out = dataplanes.build(svc, product_id="CLN", cloud=GCP, approver="maria", runner=runner, s=SETTINGS,
                           infra_repo="acme/infra", token=no_ca)
    plane = out["planes"]["cln-nonprod"]
    assert plane["state"] == "built" and "still be installing" in plane["why"]


def test_the_job_log_gives_the_output_or_its_tail():
    assert dataplanes.parse_log('Apply complete!\n{"name": "cln-prod"}\n') == {"output": {"name": "cln-prod"}}
    assert dataplanes.parse_log("Error: nope\n")["log"] == "Error: nope"


def test_the_product_gate_builds_planes_on_its_cloud_and_proposes_cluster_files_on_an_unknown_one(monkeypatch):
    calls = []
    monkeypatch.setattr(dataplanes, "build",
                        lambda services, **kw: calls.append(kw) or {"waiting": ["x"], "planes": {}})
    oc = SimpleNamespace(data_plane=lambda name, namespace=None: {"state": "absent"},
                         ensure_environment=lambda **kw: "created")
    svc = SimpleNamespace(github=FakeGitHub(), openchoreo=oc)
    monkeypatch.setenv("VALXEL_CLOUD", "gcp")
    steps = environments.setup(svc, product_id="CLN", tier=2, approver="maria", infra_repo="acme/infra", cloud=GCP)
    assert [s["step"] for s in steps] == ["data_planes", "telemetry_pr", "environments"] and calls[0]["cloud"] == GCP
    monkeypatch.setenv("VALXEL_CLOUD", "aws")
    steps = environments.setup(svc, product_id="CLN", tier=2, approver="maria", infra_repo="acme/infra", cloud=AWS)
    assert steps[0]["step"] == "data_planes" and calls[1]["cloud"] == AWS
    monkeypatch.setenv("VALXEL_CLOUD", "oci")  # not a cloud this tool knows
    steps = environments.setup(svc, product_id="CLN", tier=2, approver="maria", infra_repo="acme/infra")
    assert [s["step"] for s in steps] == ["clusters_pr", "telemetry_pr", "environments"] and len(calls) == 2


def test_each_planes_mlflow_sign_in_secret_reaches_it_through_a_secret(monkeypatch):
    monkeypatch.setenv("VALXEL_OIDC_SIGNING_KEY", "-----BEGIN PRIVATE KEY-----\nk1\n-----END PRIVATE KEY-----")
    runner = FakeRunner()
    svc = _services([_conn("gcp", "acme-cln-nonprod"), _conn("gcp", "acme-cln-prod")])
    dataplanes.build(svc, product_id="CLN", cloud=GCP, approver="maria", runner=runner, s=SETTINGS,
                     infra_repo="acme/infra")
    job = runner.started["plane-apply-cln-prod"]
    assert job["secrets"]["TF_VAR_mlflow_signin_client_secret"] == ("plane-signin-cln-prod", "mlflow")
    secret = runner.secrets["plane-signin-cln-prod"]["mlflow"]
    assert secret == dataplanes.mlflow_signin_secret("cln-prod") and len(secret) == 64
    # Each plane its own, and none in the variables file.
    assert runner.secrets["plane-signin-cln-nonprod"]["mlflow"] != secret
    assert secret not in json.dumps(job["vars"]) and secret not in json.dumps(job["env"])


def test_the_sign_in_secret_follows_the_signing_key():
    a = dataplanes.mlflow_signin_secret("cln-prod", "key-1")
    assert a == dataplanes.mlflow_signin_secret("cln-prod", "key-1")
    assert a != dataplanes.mlflow_signin_secret("cln-prod", "key-2")
    assert dataplanes.mlflow_signin_secret("cln-prod", "") == ""


@pytest.mark.parametrize("ending", ["succeeded", "failed"])
def test_the_sign_in_secret_is_gone_once_the_job_has_ended(monkeypatch, ending):
    monkeypatch.setenv("VALXEL_OIDC_SIGNING_KEY", "-----BEGIN PRIVATE KEY-----\nk1\n-----END PRIVATE KEY-----")
    runner = FakeRunner()
    svc = _services([_conn("gcp", "acme-cln-nonprod"), _conn("gcp", "acme-cln-prod")])
    kw = dict(product_id="CLN", cloud=GCP, approver="maria", runner=runner, s=SETTINGS, infra_repo="acme/infra")
    dataplanes.build(svc, **kw)
    assert "plane-signin-cln-prod" in runner.secrets
    dataplanes.build(svc, **kw)                       # still running: kept for the Job
    assert "plane-signin-cln-prod" in runner.secrets
    for job in list(runner.states):
        runner.states[job] = {"state": ending, "output": {}, "log": ""}
    dataplanes.build(svc, **kw)
    assert "plane-signin-cln-prod" not in runner.secrets and "plane-signin-cln-prod" in runner.deleted


def test_a_product_whose_data_class_cant_be_read_gets_hsm_keys():
    class Broken:
        def snapshot(self, _pid):
            raise LookupError("no such product")
    assert dataplanes._data_class(Broken(), "CLN") == "phi"


@pytest.mark.parametrize(("cloud", "kind", "names"), [
    (GCP, "project", ("acme-cln-nonprod", "acme-cln-prod")),
    (AZURE, "subscription", (SUB_NP, SUB_P)),
])
def test_each_plane_sends_its_alarms_with_a_token_for_its_own_account_only(monkeypatch, cloud, kind, names):
    """T-199: the plane's alarms reach the tool with a token scoped to its project or subscription,
    passed through a Secret (deleted once the Job has run), never in the Job's files."""
    from valxel_sdlc.ops.signal_tokens import derive

    monkeypatch.setenv("VALXEL_SIGNALS_TOKEN", "s3cret")
    runner = FakeRunner()
    provider = cloud["provider"]
    svc = _services([_conn(provider, names[0]), _conn(provider, names[1])])
    kw = dict(product_id="CLN", cloud=cloud, approver="maria", runner=runner, s=SETTINGS, infra_repo="acme/infra")
    dataplanes.build(svc, **kw)
    job = runner.started["plane-apply-cln-prod"]
    assert job["secrets"]["TF_VAR_signals_token"] == ("plane-signals-cln-prod", "token")
    token = runner.secrets["plane-signals-cln-prod"]["token"]
    assert token == derive("s3cret", kind, names[1]) != runner.secrets["plane-signals-cln-nonprod"]["token"]
    assert token not in json.dumps(job["vars"]) and token not in json.dumps(job["env"])
    assert job["vars"]["cluster_vars"]["signals_url"] == "https://valxel.example.com"
    for j in list(runner.states):
        runner.states[j] = {"state": "succeeded", "output": {}, "log": ""}
    dataplanes.build(svc, **kw)
    assert "plane-signals-cln-prod" not in runner.secrets and "plane-signals-cln-prod" in runner.deleted


def test_without_a_signals_secret_a_plane_is_built_with_nowhere_to_send_alarms(monkeypatch):
    monkeypatch.delenv("VALXEL_SIGNALS_TOKEN", raising=False)
    runner = FakeRunner()
    svc = _services([_conn("gcp", "acme-cln-nonprod"), _conn("gcp", "acme-cln-prod")])
    dataplanes.build(svc, product_id="CLN", cloud=GCP, approver="maria", runner=runner, s=SETTINGS,
                     infra_repo="acme/infra")
    assert "TF_VAR_signals_token" not in runner.started["plane-apply-cln-prod"]["secrets"]
