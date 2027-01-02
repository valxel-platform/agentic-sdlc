"""The self-hosted Helm chart (deploy/helm/valxel, T-122): what it renders, and what it refuses.

Rendering needs helm, which GitHub's Ubuntu runners have; in CI these tests fail rather than skip
without it, so the chart is always checked there."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from valxel_sdlc.integrations import estate_mapper, estate_publisher

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "deploy" / "helm" / "valxel"
CI_VALUES = CHART / "ci" / "test-values.yaml"


def test_the_sessions_egress_list_is_the_tools_own():
    """One egress list (T-129): the chart's copy is config/egress.yaml's."""
    chart = yaml.safe_load((CHART / "values.yaml").read_text())["sessions"]["egress"]
    assert chart == yaml.safe_load((ROOT / "config" / "egress.yaml").read_text())["allowed"]


def _helm():
    helm = shutil.which("helm")
    if not helm:
        if os.environ.get("CI"):
            pytest.fail("helm is not on this runner: the chart must be rendered in CI")
        pytest.skip("helm is not installed here")
    return helm


def _render(*sets: str, values=CI_VALUES, ok=True):
    args = [_helm(), "template", "valxel", str(CHART), "--namespace", "valxel", "-f", str(values)]
    for s in sets:
        args += ["--set", s]
    run = subprocess.run(args, capture_output=True, text=True, check=False)
    if not ok:
        assert run.returncode != 0, "expected helm to refuse these values"
        return run.stderr
    assert run.returncode == 0, run.stderr
    return [d for d in yaml.safe_load_all(run.stdout) if d]


def _pods(docs):
    for d in docs:
        if d["kind"] in ("Deployment",):
            yield d["metadata"]["name"], d["spec"]["template"]["spec"]
        if d["kind"] == "SandboxTemplate":
            yield d["metadata"]["name"], d["spec"]["podTemplate"]["spec"]


def test_the_chart_lints():
    run = subprocess.run([_helm(), "lint", "--strict", str(CHART), "-f", str(CI_VALUES)],
                         capture_output=True, text=True, check=False)
    assert run.returncode == 0, run.stdout + run.stderr


@pytest.mark.parametrize("sets", [(), ("kafka.mode=external", "kafka.bootstrap=kafka.example:9094",
                                       "kafka.caSecret=kafka-ca", "kafka.users.gateway=k-gw",
                                       "kafka.users.sink=k-sink", "kafka.users.tool=k-tool"),
                                  ("networkPolicy.flavor=kubernetes", "mesh.istioAmbient=true",
                                   "route.gatewayApi.enabled=false", "route.ingress.enabled=true",
                                   "route.ingress.tlsSecretName=tls")])
def test_every_process_is_hardened_and_runs_images_by_digest(sets):
    docs = _render(*sets)
    pods = dict(_pods(docs))
    assert {"valxel-api", "valxel-worker", "valxel-provisioner", "valxel-llm-gateway", "valxel-audit-sink",
            "valxel-egress-proxy", "agent-session"} <= set(pods)
    for name, spec in pods.items():
        assert spec["securityContext"]["runAsNonRoot"] is True, name
        for c in spec.get("initContainers", []) + spec["containers"]:
            assert "@sha256:" in c["image"] and ":latest" not in c["image"], (name, c["image"])
            sc = c["securityContext"]
            assert sc["allowPrivilegeEscalation"] is False and sc["readOnlyRootFilesystem"] is True, (name, c["name"])
            assert sc["capabilities"]["drop"] == ["ALL"], (name, c["name"])
            # No secret is written into a manifest: secret values come from Secrets only.
            for e in c.get("env", []):
                if any(e["name"].endswith(s) for s in ("_KEY", "_SECRET", "_PASSWORD", "_TOKEN", "DATABASE_URL")):
                    assert "valueFrom" in e and "value" not in e, (name, e["name"])
    session = pods["agent-session"]
    assert session["runtimeClassName"] == "gvisor" and session["automountServiceAccountToken"] is False


def test_a_secret_can_be_built_from_single_values_in_the_store(tmp_path):
    values = tmp_path / "es.yaml"
    values.write_text(Path(CI_VALUES).read_text() + """
externalSecrets:
  enabled: true
  items:
    - secret: valxel-tool
      key: valxel/tools/sdlc/env
      data:
        - {secretKey: password, remoteRef: {key: "rds!db-1", property: password}}
      template:
        DATABASE_URL: "postgresql://admin:{{ .password | urlquery }}@db:5432/valxel_sdlc"
    - secret: valxel-provisioner
      key: valxel/tools/provisioner
""")
    docs = [d for d in _render(values=values) if d["kind"] == "ExternalSecret"]
    tool = next(d for d in docs if d["metadata"]["name"] == "valxel-tool")
    assert tool["spec"]["dataFrom"] == [{"extract": {"key": "valxel/tools/sdlc/env"}}]
    assert tool["spec"]["data"][0]["remoteRef"] == {"key": "rds!db-1", "property": "password"}
    assert tool["spec"]["target"]["template"]["mergePolicy"] == "Merge"
    assert "{{ .password | urlquery }}" in tool["spec"]["target"]["template"]["data"]["DATABASE_URL"]
    plain = next(d for d in docs if d["metadata"]["name"] == "valxel-provisioner")
    assert "template" not in plain["spec"]["target"] and "data" not in plain["spec"]


PINNED = "ghcr.io/valxel-platform/agentic-sdlc:main@sha256:" + "5" * 64


def test_an_image_can_be_the_whole_reference_a_release_file_pins():
    pods = dict(_pods(_render(f"image.ref={PINNED}", "image.digest=")))
    assert pods["valxel-api"]["containers"][0]["image"] == PINNED
    assert _settings(f"image.ref={PINNED}", "image.digest=")["VALXEL_IMAGE"] == PINNED


@pytest.mark.parametrize("ref", ["ghcr.io/valxel-platform/agentic-sdlc:main",
                                 "ghcr.io/valxel-platform/agentic-sdlc@sha256:abc"])
def test_a_whole_reference_still_needs_a_digest(ref):
    assert "image.ref must be a whole reference" in _render(f"image.ref={ref}", ok=False)


def test_the_settings_are_productions():
    settings = next(d for d in _render()
                    if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "valxel-settings")
    data = settings["data"]
    assert data["VALXEL_STRICT"] == "1" and data["VALXEL_TIER"] == "cluster" and data["VALXEL_MODE"] == "live"
    assert data["VALXEL_SESSION_EXECUTOR"] == "kubernetes" and data["VALXEL_TENANCY"] == "rls"
    assert data["VALXEL_SECRET_STORE"] == "files" and data["VALXEL_PROVISIONING"] == "queue"
    assert data["VALXEL_INDEPENDENT_REVIEW"] == "off"  # until switched on (tool.independentReview)
    assert data["VALXEL_LLM_GATEWAY_URL"] == "http://valxel-llm-gateway.valxel.svc.cluster.local:8080"
    assert data["VALXEL_GIT_BROKER_URL"] == "http://valxel-egress-proxy.valxel.svc.cluster.local:3128"
    assert "sasl.password" not in data["VALXEL_AUDIT_KAFKA_CONFIG"]
    # The strict-mode settings the tool checks are all set (valxel_sdlc.strict).
    for name in ("VALXEL_AUDIT_ANCHOR_BUCKET", "VALXEL_CHECKPOINT_ARCHIVE_BUCKET", "VALXEL_GITHUB_APP_KMS_KEY_ID"):
        assert data[name], name


def test_sign_in_through_the_teams_own_identity_provider():
    settings = next(d for d in _render("auth.mode=oidc", "auth.oidc.issuer=https://login.acme.example",
                                       "auth.oidc.clientId=valxel", "auth.oidc.groupsClaim=groups",
                                       "auth.oidc.strongAcr={a,b}")
                    if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "valxel-settings")["data"]
    assert settings["VALXEL_AUTH"] == "oidc" and settings["VALXEL_OIDC_ISSUER"] == "https://login.acme.example"
    assert settings["VALXEL_OIDC_GROUPS_CLAIM"] == "groups" and settings["VALXEL_OIDC_STRONG_ACR"] == "a,b"
    assert "VALXEL_GITHUB_OAUTH_CLIENT_ID" not in settings and "VALXEL_OIDC_CLIENT_SECRET" not in settings
    assert "auth.oidc.issuer" in _render("auth.mode=oidc", ok=False)


def test_only_the_provisioner_can_sign_for_the_provisioning_app():
    docs = _render()
    deployments = {d["metadata"]["name"]: d for d in docs if d["kind"] == "Deployment"}

    def env(name):
        containers = deployments[name]["spec"]["template"]["spec"]["containers"]
        return {e["name"] for c in containers for e in c.get("env", [])}

    assert "VALXEL_GITHUB_PROVISIONER_APP_KMS_KEY_ID" in env("valxel-provisioner")
    for other in ("valxel-api", "valxel-worker"):
        assert not any("PROVISIONER" in e for e in env(other)), other
    sa = {n: d["spec"]["template"]["spec"]["serviceAccountName"] for n, d in deployments.items()}
    assert sa["valxel-provisioner"] != sa["valxel-api"]


def _named(docs, kind, name):
    return next(d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name)


def test_sessions_reach_only_the_egress_proxy_and_the_gateway():
    """The engineering review's egress recommendation: no session connects out on its own."""
    docs = _render()
    policy = _named(docs, "CiliumNetworkPolicy", "agent-session")
    assert not any("toFQDNs" in e for e in policy["spec"]["egress"])
    reached = [m["matchLabels"].get("app") for e in policy["spec"]["egress"] for m in e.get("toEndpoints", [])]
    assert "egress-proxy" in reached and "llm-gateway" in reached
    dns = [r["matchName"] for e in policy["spec"]["egress"] for p in e.get("toPorts", [])
           for r in (p.get("rules") or {}).get("dns", [])]
    assert dns == ["valxel-egress-proxy.valxel.svc.cluster.local", "valxel-llm-gateway.valxel.svc.cluster.local"]
    assert {"toCIDR": ["169.254.169.254/32", "fd00:ec2::254/128"]} in policy["spec"]["egressDeny"]
    proxy = _named(docs, "CiliumNetworkPolicy", "valxel-egress-proxy")
    fqdns = [r["matchName"] for e in proxy["spec"]["egress"] for r in e.get("toFQDNs", [])]
    assert fqdns == yaml.safe_load((ROOT / "config" / "egress.yaml").read_text())["allowed"]


def test_with_portable_policy_sessions_still_reach_only_the_proxy_and_the_gateway():
    docs = _render("networkPolicy.flavor=kubernetes")
    session = _named(docs, "NetworkPolicy", "agent-session")
    assert not any("ipBlock" in t for e in session["spec"]["egress"] for t in e["to"])
    proxy = _named(docs, "NetworkPolicy", "valxel-egress-proxy")
    assert any("ipBlock" in t for e in proxy["spec"]["egress"] for t in e["to"])


def test_the_proxy_holds_the_broker_key_and_nothing_else_of_the_tools():
    docs = _render()
    spec = _named(docs, "Deployment", "valxel-egress-proxy")["spec"]["template"]["spec"]
    assert spec["automountServiceAccountToken"] is False
    key = next(v for v in spec["volumes"] if v["name"] == "broker-key")["secret"]
    assert key["items"] == [{"key": "VALXEL_GIT_BROKER_KEY", "path": "VALXEL_GIT_BROKER_KEY"}]
    env = {e["name"]: e.get("value") for e in spec["containers"][0]["env"]}
    assert env["VALXEL_EGRESS_GITHUB_DIRECT"] == "false" and "DATABASE_URL" not in env
    session = _named(docs, "SandboxTemplate", "agent-session")["spec"]["podTemplate"]["spec"]["containers"][0]
    senv = {e["name"]: e.get("value") for e in session["env"]}
    assert senv["HTTPS_PROXY"] == "http://valxel-egress-proxy.valxel.svc.cluster.local:3128"
    assert "valxel-llm-gateway.valxel.svc.cluster.local" in senv["NO_PROXY"]


def test_registry_mirrors_are_used_and_allowed():
    docs = _render("sessions.registryMirrors.npm=https://artifacts.acme.test/api/npm/npm/",
                   "sessions.registryMirrors.pypi=https://artifacts.acme.test/api/pypi/pypi/simple")
    session = _named(docs, "SandboxTemplate", "agent-session")["spec"]["podTemplate"]["spec"]["containers"][0]
    senv = {e["name"]: e.get("value") for e in session["env"]}
    assert senv["NPM_CONFIG_REGISTRY"] == "https://artifacts.acme.test/api/npm/npm/"
    assert senv["PIP_INDEX_URL"] == "https://artifacts.acme.test/api/pypi/pypi/simple"
    allowed = yaml.safe_load(_named(docs, "ConfigMap", "valxel-egress-proxy")["data"]["egress.yaml"])["allowed"]
    assert allowed.count("artifacts.acme.test") == 1


@pytest.mark.parametrize("sets,says", [
    (("image.digest=",), "image: set its digest"),
    (("gateway.image.digest=v1.2.3",), "digest must be sha256"),
    (("publicUrl=http://sdlc.example.test",), "publicUrl must be https"),
    (("gateway.toolKeySha256=",), "gateway.toolKeySha256"),
    (("sessions.namespace=valxel",), "sessions.namespace must differ"),
    (("tool.extraSettings.VALXEL_SMTP_PASSWORD=x",), "looks like a secret"),
    (("archives.checkpointBucket=",), "archives.checkpointBucket"),
    (("sessions.registryMirrors.npm=http://artifacts.acme.test/npm/",), "registryMirrors.npm must be https"),
    (("cloud.provider=oracle",), "cloud.provider is aws, gcp or azure"),
])
def test_it_refuses_what_production_would_refuse(sets, says):
    assert says in _render(*sets, ok=False)


def _settings(*sets):
    return next(d for d in _render(*sets)
                if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "valxel-settings")["data"]


def test_the_installation_names_its_cloud():
    """ADR 0010: one cloud per installation. awsRegion still reads as cloud.region."""
    data = _settings()
    assert (data["VALXEL_CLOUD"], data["AWS_REGION"]) == ("aws", "us-east-1")
    assert _settings("cloud.region=eu-west-1")["AWS_REGION"] == "eu-west-1"
    gcp = _settings(*GCP)
    assert gcp["VALXEL_CLOUD"] == "gcp" and "AWS_REGION" not in gcp and gcp["VALXEL_GCP_PROJECT"] == "acme-valxel"
    more = _settings(*GCP, "cloud.serviceAccount=valxel@acme-valxel.iam.gserviceaccount.com",
                     "cloud.billingDataset=acme-billing.valxel_billing")
    assert more["VALXEL_GCP_SERVICE_ACCOUNT"].startswith("valxel@") and more["VALXEL_GCP_BILLING_DATASET"]


GCP = ("cloud.provider=gcp", "cloud.region=us-central1", "cloud.project=acme-valxel",
       "github.appKmsKeyId=projects/acme-valxel/locations/global/keyRings/valxel/cryptoKeys/app/cryptoKeyVersions/1",
       "github.provisionerKmsKeyId=projects/acme-valxel/locations/global/keyRings/valxel/cryptoKeys/prov/"
       "cryptoKeyVersions/1",
       "archives.checkpointBucket=gs://acme-checkpoints", "archives.auditAnchorBucket=acme-anchors",
       "archives.auditArchiveBucket=gs://acme-audit/")


def test_on_google_cloud_buckets_and_keys_are_googles():
    """CP-107: gs:// buckets by name, Cloud KMS key versions, and the audit sink told to use GCS."""
    docs = _render(*GCP)
    data = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "valxel-settings")["data"]
    assert (data["VALXEL_CHECKPOINT_ARCHIVE_BUCKET"], data["VALXEL_AUDIT_ANCHOR_BUCKET"]) == (
        "acme-checkpoints", "acme-anchors")
    sink = next(spec for name, spec in _pods(docs) if name == "valxel-audit-sink")
    env = {e["name"]: e.get("value") for e in sink["containers"][0]["env"]}
    assert (env["AUDIT_SINK_ARCHIVE_BUCKET"], env["AUDIT_SINK_ARCHIVE_PROVIDER"]) == ("acme-audit", "gcs")
    aws_env = {e["name"]: e.get("value") for e in next(
        spec for name, spec in _pods(_render()) if name == "valxel-audit-sink")["containers"][0]["env"]}
    assert aws_env["AUDIT_SINK_ARCHIVE_PROVIDER"] == "s3"


@pytest.mark.parametrize("extra,says", [
    (("cloud.project=",), "cloud.project"),
    (("github.appKmsKeyId=arn:aws:kms:us-east-1:1:key/x",), "github.appKmsKeyId must be a Cloud KMS key version"),
    (("archives.auditAnchorBucket=s3://acme-anchors",), "is an S3 bucket, but cloud.provider is gcp"),
    (("auth.mode=cognito",), "auth.mode cognito is AWS's"),
])
def test_on_google_cloud_it_refuses_aws_settings(extra, says):
    assert says in _render(*GCP, *extra, ok=False)


AZURE = ("cloud.provider=azure", "cloud.region=eastus", "cloud.subscription=1b2c3d4e-0000-4000-8000-00000000aa01",
         "cloud.keyVault=https://acme-valxel.vault.azure.net/",
         "cloud.federationIssuer=https://eastus.oic.prod-aks.azure.com/tenant/cluster/",
         "github.appKmsKeyId=https://acme-valxel.vault.azure.net/keys/delivery-app/0123456789abcdef0123456789abcdef",
         "github.provisionerKmsKeyId=https://acme-valxel.vault.azure.net/keys/provisioner-app/"
         "0123456789abcdef0123456789abcdef",
         "archives.checkpointBucket=https://acmevalxel.blob.core.windows.net/checkpoints",
         "archives.auditAnchorBucket=https://acmevalxel.blob.core.windows.net/anchors",
         "archives.auditArchiveBucket=https://acmevalxel.blob.core.windows.net/audit/")


def test_on_azure_containers_keys_and_workload_identity_are_azures():
    """CP-401/402/404: Key Vault, Blob Storage containers by URL, AKS Workload Identity on the pods."""
    docs = _render(*AZURE)
    data = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "valxel-settings")["data"]
    assert data["VALXEL_CLOUD"] == "azure" and "AWS_REGION" not in data
    assert data["VALXEL_AZURE_KEY_VAULT"] == "https://acme-valxel.vault.azure.net"
    assert data["VALXEL_AZURE_FEDERATION_SUBJECT"] == "system:serviceaccount:valxel:valxel"
    assert data["VALXEL_CHECKPOINT_ARCHIVE_BUCKET"] == "https://acmevalxel.blob.core.windows.net/checkpoints"
    sink = next(spec for name, spec in _pods(docs) if name == "valxel-audit-sink")
    env = {e["name"]: e.get("value") for e in sink["containers"][0]["env"]}
    assert (env["AUDIT_SINK_ARCHIVE_BUCKET"], env["AUDIT_SINK_ARCHIVE_PROVIDER"]) == (
        "https://acmevalxel.blob.core.windows.net/audit", "azure")
    tool = next(d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == "valxel-api")
    assert tool["spec"]["template"]["metadata"]["labels"]["azure.workload.identity/use"] == "true"


@pytest.mark.parametrize("extra,says", [
    (("cloud.subscription=",), "cloud.subscription"),
    (("cloud.keyVault=",), "cloud.keyVault"),
    (("github.appKmsKeyId=projects/p/locations/l/keyRings/r/cryptoKeys/k/cryptoKeyVersions/1",),
     "github.appKmsKeyId must be a Key Vault key version"),
    (("archives.auditAnchorBucket=gs://acme-anchors",), "is a Cloud Storage bucket, but cloud.provider is azure"),
    (("archives.auditAnchorBucket=acme-anchors",), "is a Blob Storage container on Azure"),
    (("auth.mode=cognito",), "auth.mode cognito is AWS's: on Azure"),
])
def test_on_azure_it_refuses_other_clouds_settings(extra, says):
    assert says in _render(*AZURE, *extra, ok=False)


def test_building_data_planes_lets_the_tool_make_jobs_and_nothing_more():
    off = _render()
    assert not [d for d in off if d["kind"] == "Role" and d["metadata"]["name"].endswith("-build-planes")]
    sets = ("planes.enabled=true", "planes.builderImage=ghcr.io/valxel-platform/plane-builder:main@sha256:" + "a" * 64,
            "planes.dbLoginsImage=ghcr.io/valxel-platform/db-logins:main@sha256:" + "b" * 64,
            "planes.domain=planes.example.com", "planes.controlPlaneDomain=cp.example.com",
            "planes.acmeEmail=ops@example.com", "planes.adminCidrs={203.0.113.10/32}",
            "planes.observerSecret.name=plane-observer-client")
    docs = _render(*sets)
    role = next(d for d in docs if d["kind"] == "Role" and d["metadata"]["name"].endswith("-build-planes"))
    assert {r["resources"][0]: tuple(r["verbs"]) for r in role["rules"]} == {
        "jobs": ("create", "get", "delete"), "configmaps": ("create", "delete"), "secrets": ("create", "delete"),
        "pods": ("list",), "pods/log": ("get",)}
    settings = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"].endswith("-settings"))
    assert settings["data"]["VALXEL_PLANE_ADMIN_CIDRS"] == "203.0.113.10/32"
    assert settings["data"]["VALXEL_PLANE_OBSERVER_SECRET"] == "plane-observer-client/observer"
    assert "planes.observerSecret.name" in _render(*sets[:-1], ok=False)
    assert "planes.builderImage" in _render("planes.enabled=true", ok=False)


COLLECTOR = ("agentTelemetry.enabled=true",
             "agentTelemetry.image.digest=sha256:" + "c" * 64)


def test_on_google_cloud_the_agent_collector_sends_structure_to_cloud_trace():
    """T-174: the tool and its sessions send to the chart's collector, which strips content."""
    docs = _render(*GCP, *COLLECTOR, "agentTelemetry.project=acme-valxel",
                   "agentTelemetry.serviceAccountAnnotations.iam\\.gke\\.io/gcp-service-account="
                   "valxel-tools-collector@acme-valxel.iam.gserviceaccount.com")
    data = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "valxel-settings")["data"]
    assert data["VALXEL_OTEL_ENDPOINT"] == "http://valxel-otel-collector.valxel.svc.cluster.local:4318"
    conf = yaml.safe_load(next(d for d in docs if d["kind"] == "ConfigMap"
                               and d["metadata"]["name"] == "valxel-otel-collector")["data"]["config.yaml"])
    assert conf["exporters"]["googlecloud"]["project"] == "acme-valxel"
    assert "transform/structure_only" in conf["service"]["pipelines"]["traces"]["processors"]
    assert conf["service"]["pipelines"]["logs"]["exporters"] == ["googlecloud"]
    sa = next(d for d in docs if d["kind"] == "ServiceAccount" and d["metadata"]["name"] == "valxel-otel-collector")
    assert sa["metadata"]["annotations"]["iam.gke.io/gcp-service-account"].startswith("valxel-tools-collector@")
    pod = next(spec for name, spec in _pods(docs) if name == "valxel-otel-collector")
    assert "@sha256:" in pod["containers"][0]["image"]
    assert pod["containers"][0]["securityContext"]["readOnlyRootFilesystem"] is True
    # With a tool.otelEndpoint of its own the tool would never send to it: two collectors, one idle.
    both = _render(*GCP, *COLLECTOR, "agentTelemetry.project=acme-valxel", "tool.otelEndpoint=http://otel.example:4318",
                   ok=False)
    assert "two collectors for one tool" in both


def test_on_azure_the_agent_collector_sends_to_application_insights():
    cs = "InstrumentationKey=00000000-0000-4000-8000-000000000000;IngestionEndpoint=https://eastus-8.in.applicationinsights.azure.com/"
    docs = _render(*AZURE, *COLLECTOR, f"agentTelemetry.connectionString={cs}")
    conf = yaml.safe_load(next(d for d in docs if d["kind"] == "ConfigMap"
                               and d["metadata"]["name"] == "valxel-otel-collector")["data"]["config.yaml"])
    assert conf["exporters"]["azuremonitor"]["connection_string"] == cs
    assert conf["service"]["pipelines"]["traces"]["exporters"] == ["azuremonitor"]


@pytest.mark.parametrize("sets,says", [
    ((), "on AWS the platform's agent-observability collector"),
    (GCP, "agentTelemetry.project"),
    (AZURE, "agentTelemetry.connectionString"),
])
def test_the_agent_collector_says_what_it_is_missing(sets, says):
    assert says in _render(*sets, *COLLECTOR, ok=False)


def test_the_eval_gateway_is_apart_from_the_serving_one_and_only_the_rehearsal_reaches_it():
    docs = _render("gateway.eval.enabled=true", "gateway.eval.keySha256=" + "a" * 64)
    by = {(d["kind"], d["metadata"]["name"]): d for d in docs}
    pods = dict(_pods(docs))
    env = {e["name"]: e for e in pods["valxel-llm-gateway-eval"]["containers"][0]["env"]}
    assert env["GATEWAY_ENVIRONMENT"]["value"] == "eval"
    assert env["ANTHROPIC_API_KEY"]["valueFrom"]["secretKeyRef"]["name"] == "valxel-llm-gateway-eval"
    serving = {e["name"]: e for e in pods["valxel-llm-gateway"]["containers"][0]["env"]}
    assert serving["ANTHROPIC_API_KEY"]["valueFrom"]["secretKeyRef"]["name"] == "valxel-llm-gateway"
    policy = yaml.safe_load(by[("ConfigMap", "valxel-llm-gateway-eval-policy")]["data"]["policy.yaml"])
    main = yaml.safe_load(by[("ConfigMap", "valxel-llm-gateway-policy")]["data"]["policy.yaml"])
    assert set(policy["callers"]) == {"release-evals"}
    assert policy["providers"] == main["providers"] and policy["pricing"] == main["pricing"]
    ingress = by[("NetworkPolicy", "valxel-llm-gateway-eval")]["spec"]["ingress"][0]["from"][0]
    assert ingress["namespaceSelector"]["matchLabels"] == {"kubernetes.io/metadata.name": "valxel-rehearsal"}
    assert "release-evals" not in main["callers"]
    _render("gateway.eval.enabled=true", ok=False)  # no key, no eval gateway


def test_a_pinned_config_image_is_the_config_every_tool_process_reads():
    ref = "ghcr.io/valxel-platform/sdlc-config:main@sha256:" + "b" * 64
    pods = dict(_pods(_render("configImage.ref=" + ref)))
    for name in ("valxel-api", "valxel-worker", "valxel-provisioner"):
        spec = pods[name]
        assert spec["initContainers"][0]["image"] == ref, name
        env = {e["name"]: e.get("value") for e in spec["containers"][0]["env"]}
        assert env["VALXEL_CONFIG_DIR"] == "/etc/valxel/config", name
    assert "VALXEL_CONFIG_DIR" not in {e["name"] for e in dict(_pods(_render()))["valxel-api"]["containers"][0]["env"]}


def test_the_grader_runs_beside_the_tool_with_its_key_and_reaches_only_the_tool_and_the_eval_gateway():
    assert not [d for d in _render() if d["metadata"]["name"].endswith("-grader")]  # off by default
    docs = _render("grader.enabled=true", "grader.probePercent=5", "gateway.eval.enabled=true",
                   "gateway.eval.keySha256=" + "a" * 64)
    dep = next(d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"].endswith("-grader"))
    spec = dep["spec"]["template"]["spec"]
    c = spec["containers"][0]
    assert c["command"][:2] == ["valxel", "grader"] and dep["spec"]["replicas"] == 1
    env = {e["name"]: e for e in c["env"]}
    assert env["VALXEL_GRADER_KEY_FILE"]["value"].endswith("VALXEL_GRADER_KEY")
    assert env["VALXEL_LLM_GATEWAY_API_KEY"]["valueFrom"]["secretKeyRef"]["key"] == "VALXEL_GRADER_GATEWAY_KEY"
    assert "DATABASE_URL" not in env and not c.get("envFrom")  # no database credential
    pol = next(d for d in docs if d["kind"] == "NetworkPolicy" and d["metadata"]["name"].endswith("-grader"))
    to = [p["podSelector"]["matchLabels"]["app"] for rule in pol["spec"]["egress"] for p in rule["to"]
          if "podSelector" in p and "namespaceSelector" not in p]
    assert sorted(to) == ["llm-gateway-eval", "valxel-sdlc"]
    gw = next(d for d in docs if d["kind"] == "NetworkPolicy" and "gateway-eval" in d["metadata"]["name"])
    assert any(p.get("podSelector", {}).get("matchLabels", {}).get("app") == "valxel-grader"
               for p in gw["spec"]["ingress"][0]["from"])


def test_the_registry_is_the_deployments_mounted_so_it_updates_in_place():
    docs = _render("tool.registryRepo=valxel-platform/sdlc-register", "tool.registryConfigMap=valxel-registry")
    settings = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"].endswith("-settings"))
    assert settings["data"]["VALXEL_REGISTRY_REPO"] == "valxel-platform/sdlc-register"
    assert settings["data"]["VALXEL_REGISTRY_FILE"] == "/etc/valxel/registry/registry.yaml"
    for name in ("valxel-api", "valxel-worker"):
        spec = dict(_pods(docs))[name]
        mount = next(m for m in spec["containers"][0]["volumeMounts"] if m["name"] == "registry")
        assert mount["mountPath"] == "/etc/valxel/registry" and "subPath" not in mount, name  # updated in place
        assert {"name": "registry", "configMap": {"name": "valxel-registry"}} in spec["volumes"], name
    plain = _render()
    assert "VALXEL_REGISTRY_FILE" not in next(d for d in plain if d["kind"] == "ConfigMap"
                                              and d["metadata"]["name"].endswith("-settings"))["data"]


def test_the_estate_mapper_starts_with_no_pods_and_the_tool_may_change_only_its_pod_count():
    ref = "ghcr.io/valxel-adoption/estate-mapper:main@sha256:" + "c" * 64
    on = ("estateMapper.enabled=true", "estateMapper.image.ref=" + ref, "estateMapper.gatewayKeySha256=" + "d" * 64,
          "estateMapper.environment=prod", "estateMapper.kmsKeyId=arn:aws:kms:us-east-1:1:key/mapper",
          "estateMapper.publicKey=PUBLIC")
    docs = _render(*on)
    by = {(d["kind"], d["metadata"]["name"]): d for d in docs}
    dep = by[("Deployment", "estate-mapper")]
    assert dep["spec"]["replicas"] == 0 and dep["spec"]["template"]["spec"]["containers"][0]["image"] == ref
    assert dep["spec"]["template"]["spec"]["automountServiceAccountToken"] is False
    rules = by[("Role", "valxel-scale-estate-mapper")]["rules"]
    assert rules == [{"apiGroups": ["apps"], "resources": ["deployments/scale"], "resourceNames": ["estate-mapper"],
                      "verbs": ["get", "patch"]}]
    settings = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"].endswith("-settings"))["data"]
    assert settings["VALXEL_ESTATE_MAPPER_URL"] == "http://estate-mapper:8080"
    assert settings["VALXEL_ESTATE_MAPPER_DEPLOYMENT"].endswith("/estate-mapper")
    assert settings["VALXEL_ESTATE_MAPPER_MAX_PODS"] == "4"
    # The tool signs and Estate Mapper checks: the same issuer and environment, and only the public half there.
    env = {e["name"]: e.get("value") for e in dep["spec"]["template"]["spec"]["containers"][0]["env"]}
    for name in ("VALXEL_ESTATE_MAPPER_ISSUER", "VALXEL_ESTATE_MAPPER_ENVIRONMENT"):
        assert env[name] == settings[name] != ""
    assert settings["VALXEL_ESTATE_MAPPER_KMS_KEY_ID"].endswith("/mapper")
    assert "VALXEL_ESTATE_MAPPER_KMS_KEY_ID" not in env
    assert env["VALXEL_ESTATE_MAPPER_TOOL_CLIENT_ID"] == estate_mapper.CLIENT_ID
    assert by[("ConfigMap", "estate-mapper-issuer")]["data"] == {"issuer.pem": "PUBLIC"}
    for i in range(3, 6):  # no environment, signing key or public key: no Estate Mapper
        _render(*on[:i], *on[i + 1:], ok=False)
    policy = yaml.safe_load(by[("ConfigMap", "valxel-llm-gateway-policy")]["data"]["policy.yaml"])
    assert policy["callers"]["estate-mapper"]["key_sha256"] == "d" * 64
    ingress = by[("NetworkPolicy", "estate-mapper")]["spec"]["ingress"][0]["from"][0]["podSelector"]
    assert ingress["matchExpressions"][0]["values"] == ["valxel-sdlc", "valxel-sdlc-worker"]
    assert ("ExternalSecret", "valxel-estate-mapper") not in by  # none unless asked for
    docs = _render(*on,
                   "externalSecrets.enabled=true", "estateMapper.externalSecret.key=valxel/tools/estate-mapper/env")
    es = next(d for d in docs if d["kind"] == "ExternalSecret" and d["metadata"]["name"] == "valxel-estate-mapper")
    assert es["spec"]["dataFrom"] == [{"extract": {"key": "valxel/tools/estate-mapper/env"}}]
    _render("estateMapper.enabled=true", "estateMapper.image.ref=" + ref, ok=False)  # no gateway key, no Estate Mapper
    assert ("Deployment", "estate-mapper") not in {(d["kind"], d["metadata"]["name"]) for d in _render()}
    env = {e["name"]: e.get("value") for e in dep["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert "OTEL_EXPORTER_OTLP_ENDPOINT" not in env  # no collector configured: nothing exported
    docs = _render(*on, "tool.otelEndpoint=http://collector.agent-observability:4318")
    dep = next(d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == "estate-mapper")
    env = {e["name"]: e.get("value") for e in dep["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert env["OTEL_EXPORTER_OTLP_ENDPOINT"] == "http://collector.agent-observability:4318"
    assert env["OTEL_SERVICE_NAME"] == "estate-mapper"
    policy = next(d for d in docs if d["kind"] == "NetworkPolicy" and d["metadata"]["name"] == "estate-mapper")
    egress = policy["spec"]["egress"]
    assert any({"port": 4318, "protocol": "TCP"} in r.get("ports", []) for r in egress)


def test_a_runtime_publisher_reaches_estate_mapper_directly_and_nothing_else_does():
    ref = "ghcr.io/valxel-adoption/x:main@sha256:" + "c" * 64
    p = "observabilityMcp.publishers[0]."
    mapper = ("estateMapper.enabled=true", "estateMapper.image.ref=" + ref,
              "estateMapper.gatewayKeySha256=" + "d" * 64, "estateMapper.environment=prod",
              "estateMapper.kmsKeyId=arn:aws:kms:us-east-1:1:key/mapper", "estateMapper.publicKey=PUBLIC")
    pubs = ("observabilityMcp.image.ref=" + ref, p + "name=payments", p + "workspace=acme",
            p + "existingSecret=obs-payments", p + "config.domain=payments", p + "egress[0].cidr=203.0.113.10/32")
    mesh = "mesh.istioAmbient=true"
    docs = _render(*mapper, *pubs, mesh)
    by = {(d["kind"], d["metadata"]["name"]): d for d in docs}
    name = "valxel-obs-payments"
    pod = by[("CronJob", name)]["spec"]["jobTemplate"]["spec"]["template"]
    spec, c = pod["spec"], pod["spec"]["containers"][0]
    assert spec["serviceAccountName"] == name and spec["automountServiceAccountToken"] is False
    assert c["args"][-2:] == ["--push", "http://estate-mapper:8080"]
    assert [e["secretRef"]["name"] for e in c["envFrom"]] == ["obs-payments"]
    env = {e["name"]: e["value"] for e in c["env"]}
    assert env["VALXEL_ESTATE_MAPPER_IDENTITY_FILE"] == "/var/run/valxel-publisher/token"  # traded, never sent
    assert "VALXEL_ESTATE_MAPPER_TOKEN_FILE" not in env
    url = env["VALXEL_ESTATE_MAPPER_TOKEN_URL"]  # the address observability-mcp's cli.py accepts over http
    assert re.fullmatch(r"http://[a-z0-9-]+-api\.[a-z0-9-]+\.svc\.cluster\.local:8080"
                        r"/internal/estate-mapper/publisher-token", url)
    identity = next(v for v in spec["volumes"] if v["name"] == "identity")["projected"]
    token = identity["sources"][0]["serviceAccountToken"]
    assert token["audience"] == estate_publisher.AUDIENCE and token["expirationSeconds"] == 600
    settings = by[("ConfigMap", "valxel-settings")]["data"]
    (who, ws), = json.loads(settings[estate_publisher.PUBLISHERS_ENV]).items()
    assert who.startswith("system:serviceaccount:") and who.endswith(":" + name) and ws == "acme"
    # Who reaches Estate Mapper: by network and by mesh identity, the tool and this publisher.
    np = by[("NetworkPolicy", "estate-mapper")]["spec"]["ingress"]
    assert np[0]["from"] == [{"podSelector": {"matchExpressions": [
        {"key": "app", "operator": "In", "values": ["valxel-sdlc", "valxel-sdlc-worker", "runtime-publisher"]}]}}]
    assert np[1]["from"] == [{"ipBlock": {"cidr": "169.254.7.127/32"}}] and len(np) == 2
    em = by[("Deployment", "estate-mapper")]["spec"]["template"]
    for labels in (em["metadata"]["labels"], pod["metadata"]["labels"]):
        assert labels["istio.io/dataplane-mode"] == "ambient"
    assert by[("PeerAuthentication", "estate-mapper")]["spec"]["mtls"] == {"mode": "STRICT"}
    (rule,) = by[("AuthorizationPolicy", "estate-mapper")]["spec"]["rules"]
    who = [x.rsplit("/", 1)[1] for x in rule["from"][0]["source"]["principals"]]
    assert who == ["valxel", name]
    gw = by[("AuthorizationPolicy", "valxel-llm-gateway")]["spec"]["rules"][0]["from"][0]["source"]["principals"]
    assert any(x.endswith("/sa/estate-mapper") for x in gw)  # its model calls, now that it's in the mesh
    # Nothing reaches the publisher, and it reaches only the tool, Estate Mapper, DNS and the store named for it.
    np = by[("NetworkPolicy", name)]["spec"]
    assert "ingress" not in np and np["policyTypes"] == ["Ingress", "Egress"]
    assert np["egress"][2] == {"to": [{"ipBlock": {"cidr": "203.0.113.10/32"}}],
                               "ports": [{"port": 443, "protocol": "TCP"}]}
    assert len(np["egress"]) == 3
    assert [r["resources"] for r in by[("ClusterRole", next(n for k, n in by if k == "ClusterRole"))]["rules"]] == [
        ["tokenreviews"]]
    assert not [d for d in docs if d["kind"] in ("HTTPRoute", "Ingress") and "estate-mapper" in str(d)]
    _render(*mapper, *pubs, ok=False)  # no mesh, no mutual TLS: no publisher
    _render(*pubs, mesh, ok=False)  # nothing to publish to
    for i in range(1, len(pubs)):
        _render(*mapper, mesh, *pubs[:i], *pubs[i + 1:], ok=False)
    plain = _render(*mapper)
    assert not {d["kind"] for d in plain} & {"CronJob", "ClusterRole"}


def test_eval_sessions_are_claimed_by_the_release_jobs_only_and_reach_only_the_eval_gateway_and_proxy():
    assert not [d for d in _render() if d["metadata"]["name"] == "eval-session"]  # off by default
    docs = _render("sessions.eval.enabled=true", "gateway.eval.enabled=true", "gateway.eval.keySha256=" + "a" * 64)
    tpl = next(d for d in docs if d["kind"] == "SandboxTemplate" and d["metadata"]["name"] == "eval-session")
    pod = tpl["spec"]["podTemplate"]
    agent = next(d for d in docs if d["kind"] == "SandboxTemplate" and d["metadata"]["name"] == "agent-session")
    assert pod["metadata"]["labels"]["app"] == "eval-session" and pod["spec"]["automountServiceAccountToken"] is False
    assert pod["spec"]["runtimeClassName"] == agent["spec"]["podTemplate"]["spec"]["runtimeClassName"]
    env = {e["name"]: e.get("value") for e in pod["spec"]["containers"][0]["env"]}
    assert "valxel-llm-gateway-eval." in env["NO_PROXY"] and "valxel-llm-gateway." not in env["NO_PROXY"]
    # The serving sessions' pod is the same as before the helper: its label and its gateway.
    agent_env = {e["name"]: e.get("value") for e in agent["spec"]["podTemplate"]["spec"]["containers"][0]["env"]}
    assert agent["spec"]["podTemplate"]["metadata"]["labels"]["app"] == "agent-session"
    assert "valxel-llm-gateway." in agent_env["NO_PROXY"]
    binding = next(d for d in docs
                   if d["kind"] == "RoleBinding" and d["metadata"]["name"].endswith("-claim-eval-sessions"))
    assert binding["subjects"] == [{"kind": "ServiceAccount", "name": "release-rehearsal",
                                    "namespace": "valxel-rehearsal"}]
    cil = next(d for d in docs if d["kind"] == "CiliumNetworkPolicy" and d["metadata"]["name"] == "eval-session")
    assert [e["matchLabels"] for r in cil["spec"]["ingress"] for e in r["fromEndpoints"]] == [
        {"k8s:io.kubernetes.pod.namespace": "valxel-rehearsal", "app": "release-rehearsal"}]
    apps = [e["matchLabels"].get("app") for r in cil["spec"]["egress"] for e in r.get("toEndpoints", [])]
    assert sorted(a for a in apps if a) == ["egress-proxy", "llm-gateway-eval"]  # plus DNS: never llm-gateway
    docs = _render("sessions.eval.enabled=true", "gateway.eval.enabled=true", "gateway.eval.keySha256=" + "a" * 64,
                   "networkPolicy.flavor=kubernetes")
    pol = next(d for d in docs if d["kind"] == "NetworkPolicy" and d["metadata"]["name"] == "eval-session")
    sources = [f for rule in pol["spec"]["ingress"] for f in rule["from"]]
    assert sources == [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "valxel-rehearsal"}},
                        "podSelector": {"matchLabels": {"app": "release-rehearsal"}}}]
    reach = [t["podSelector"]["matchLabels"].get("app") for rule in pol["spec"]["egress"] for t in rule["to"]]
    assert sorted(a for a in reach if a) == ["egress-proxy", "llm-gateway-eval"]  # plus DNS: never llm-gateway
    gw = next(d for d in docs if d["kind"] == "NetworkPolicy" and d["metadata"]["name"] == "valxel-llm-gateway-eval")
    assert any(f.get("podSelector", {}).get("matchLabels", {}).get("app") == "eval-session"
               for rule in gw["spec"]["ingress"] for f in rule["from"])
    serving = next(d for d in docs if d["kind"] == "NetworkPolicy" and d["metadata"]["name"] == "valxel-llm-gateway")
    assert "eval-session" not in str(serving)  # eval sessions never reach the serving gateway
