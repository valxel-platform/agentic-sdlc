"""The platform's OpenChoreo resources against OpenChoreo 1.3.3 (T-72): every component type the repo
standards name exists, builds only with the platform's workflow, reads the image where 1.3 puts it,
labels pods with their role for the network policies, and serves endpoints through a Service; the
build workflow takes 1.3's repository parameters and ends in OpenChoreo's generate-workload step;
logs and metrics come from 1.3's observer, a server of its own."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import ClassVar

import yaml

from valxel_sdlc.integrations.mcp_client import McpError
from valxel_sdlc.integrations.openchoreo import OBSERVER_TOOLS, OpenChoreoMcp
from valxel_sdlc.laptop import cluster
from valxel_sdlc.provisioning import component_parameters

ROOT = Path(__file__).resolve().parents[1]
OC = ROOT / "examples" / "governance" / "valxel-platform" / "sdlc-governance" / "platform" / "openchoreo"
TYPES = {d["metadata"]["name"]: d for d in yaml.safe_load_all((OC / "component-types.yaml").read_text())}
FLOW = yaml.safe_load((OC / "build-workflow.yaml").read_text())


def _pod(t):
    for r in t["spec"]["resources"]:
        tpl = r["template"]
        if tpl["kind"] == "Deployment":
            return tpl["spec"]["template"]
        if tpl["kind"] == "CronJob":
            return tpl["spec"]["jobTemplate"]["spec"]["template"]
    raise AssertionError("no workload")


def test_every_type_the_repo_standards_name_exists_and_builds_with_the_platforms_workflow():
    wanted, flows = cluster.repo_standards((ROOT / "config" / "repos.yaml").read_text())
    assert wanted <= set(TYPES) and flows == {"docker"}
    for name, t in TYPES.items():
        assert t["kind"] == "ClusterComponentType" and t["apiVersion"] == "openchoreo.dev/v1alpha1"
        assert t["spec"]["allowedWorkflows"] == [{"kind": "ClusterWorkflow", "name": "docker"}], name


def test_types_follow_1_3s_workload_model():
    text = (OC / "component-types.yaml").read_text()
    assert "workload.containers." not in text  # the 1.2 shape
    for name, t in TYPES.items():
        pod = _pod(t)
        [c] = pod["spec"]["containers"]
        assert c["image"] == "${workload.container.image}", name
        assert "dependencies.toContainerEnvs()" in c["env"] and c["envFrom"] == "${configurations.toContainerEnvFrom()}"
        assert "configurations.toVolumes()" in pod["spec"]["volumes"]
        assert "valxel.io/role" in pod["metadata"]["labels"], name  # what the network policies select on
        assert "role" in t["spec"]["parameters"]["openAPIV3Schema"]["properties"], name
        ids = {r["id"] for r in t["spec"]["resources"]}
        assert {"env-config", "file-config", "secret-env-external", "secret-file-external"} <= ids, name
    for name in ("service", "web-app", "agent", "code-sandbox", "connector"):
        assert "service" in {r["id"] for r in TYPES[name]["spec"]["resources"]}, name


def test_no_type_runs_as_root_or_gains_privileges():
    for name, t in TYPES.items():
        pod = _pod(t)["spec"]
        c = pod["containers"][0]
        assert pod["securityContext"]["runAsNonRoot"] is True, name
        assert pod["securityContext"]["seccompProfile"] == {"type": "RuntimeDefault"}, name
        assert c["securityContext"]["allowPrivilegeEscalation"] is False, name
        assert c["securityContext"]["capabilities"] == {"drop": ["ALL"]}, name


def test_build_parameters_reach_scripts_as_variables_never_spliced_in():
    for tpl in FLOW["spec"]["runTemplate"]["spec"]["templates"][1:]:
        c = tpl.get("container") or {}
        if c:
            assert c.get("command") == ["sh", "-c"], tpl["name"]
            assert "{{" not in " ".join(c.get("args") or []), tpl["name"]


def test_the_platforms_additions_are_kept():
    for name in ("service", "web-app", "worker", "agent", "code-sandbox", "connector"):
        dep = next(r for r in TYPES[name]["spec"]["resources"] if r["id"] == "deployment")["template"]["spec"]
        assert dep["strategy"]["rollingUpdate"]["maxUnavailable"] == 0, name
        assert dep["template"]["spec"]["topologySpreadConstraints"], name
        assert "pdb" in {r["id"] for r in TYPES[name]["spec"]["resources"]}, name
    for name in ("agent", "code-sandbox", "connector", "scheduled-task"):
        pod = _pod(TYPES[name])["spec"]
        assert pod["securityContext"]["runAsNonRoot"] and pod["containers"][0]["securityContext"]["readOnlyRootFilesystem"]
    assert _pod(TYPES["agent"])["spec"]["automountServiceAccountToken"] is False
    assert "gvisor" in _pod(TYPES["agent"])["spec"]["runtimeClassName"]
    env = TYPES["agent"]["spec"]["environmentConfigs"]["openAPIV3Schema"]["properties"]
    assert {"allowedTools", "readOnlyTools", "egressCIDRs"} <= set(env)
    assert "limits" in env["resources"]["properties"] and "cpu" not in env["resources"]["properties"]["limits"]["properties"]


def test_the_build_takes_1_3s_repository_and_ends_in_generate_workload():
    assert FLOW["kind"] == "ClusterWorkflow" and FLOW["spec"]["workflowPlaneRef"]["kind"] == "ClusterWorkflowPlane"
    repo = FLOW["spec"]["parameters"]["openAPIV3Schema"]["properties"]["repository"]
    assert repo["properties"]["url"]["x-openchoreo-component-parameter-repository-url"] is True
    assert set(repo["properties"]["revision"]["properties"]) == {"branch", "commit"}
    steps = [s[0]["name"] for s in FLOW["spec"]["runTemplate"]["spec"]["templates"][0]["steps"]]
    assert steps == ["checkout", "build-image", "push", "scan-image", "sbom", "sign", "attest-provenance",
                     "generate-workload"]
    gen = FLOW["spec"]["runTemplate"]["spec"]["templates"][0]["steps"][-1][0]
    assert gen["templateRef"] == {"name": "generate-workload", "clusterScope": True, "template": "generate-workload-cr"}
    args = {p["name"] for p in FLOW["spec"]["runTemplate"]["spec"]["arguments"]["parameters"]}
    assert {"project-name", "component-name", "namespace-name", "app-path"} <= args  # what generate-workload reads
    text = (OC / "build-workflow.yaml").read_text()
    assert "name: workspace" in text and "/mnt/vol/source" in text and "/work/" not in text


def test_the_tool_registers_each_repo_with_its_role():
    assert component_parameters({}, "general", "bff") == {"role": "bff", "dataClass": "general"}
    agent = {"isolation": {"phi": "gvisor"}}
    assert component_parameters(agent, "phi", "agent") == {
        "role": "agent", "dataClass": "phi", "isolation": "gvisor"}


def test_the_tool_tells_each_component_where_its_metrics_are():
    java = {"metrics": {"path": "/actuator/prometheus"}}
    assert component_parameters(java, "general", "provider") == {
        "role": "provider", "dataClass": "general", "metricsPath": "/actuator/prometheus"}
    assert component_parameters({"metrics": {"port": 9464}}, "general")["metricsPort"] == 9464
    assert component_parameters({"metrics": {"scrape": False, "other": 1}}, "general")["metricsScrape"] is False
    assert "other" not in component_parameters({"metrics": {"other": 1}}, "general")
    assert component_parameters({"metrics": "nonsense"}, "general") == {"dataClass": "general"}
    # Every template serves metrics on the management port (8081, the default); the Java ones at
    # Spring's actuator path, the rest at /metrics (the default).
    roles = yaml.safe_load((ROOT / "config/repos.yaml").read_text())["roles"]
    by_template = {r["template"].rsplit("/", 1)[-1]: (r.get("openchoreo") or {}).get("metrics") for r in roles.values()
                   if isinstance(r, dict) and r.get("template")}
    for java in ("template-service", "template-bff", "template-event-worker"):
        assert by_template[java] == {"path": "/actuator/prometheus"}, java
    assert all("port" not in (m or {}) for m in by_template.values())
    assert by_template["template-agent"] is None


def test_every_container_sends_its_telemetry_to_the_data_planes_collector():
    """OTLP goes to the collector platform-foundation runs in each data plane (gitops/apps/
    product-telemetry), and every span names its component, image, environment, product and data
    class, so a trace leads back to the release and the feature that built it."""
    collector = "http://otel-collector.observability.svc.cluster.local:4318"
    for name, t in TYPES.items():
        for c in _containers(t):
            env = c["env"]
            assert env.startswith("${dependencies.toContainerEnvs() + [") and env.rstrip().endswith("}"), name
            for var in ("OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_EXPORTER_OTLP_PROTOCOL", "OTEL_SERVICE_NAME",
                        "MANAGEMENT_OPENTELEMETRY_TRACING_EXPORT_OTLP_ENDPOINT", "OTEL_COLLECTOR_URL",
                        "OTEL_RESOURCE_ATTRIBUTES"):
                assert f'"name": "{var}"' in env, (name, var)
            assert f'"{collector}"' in env and f'"{collector}/v1/traces"' in env, name
            for attr in ('"service.version=" + workload.container.image', '",deployment.environment.name=" + '
                         'metadata.environmentName', '",valxel.product=" + metadata.projectName',
                         '",valxel.data_class=" + parameters.dataClass'):
                assert attr in env, (name, attr)
        props = t["spec"]["parameters"]["openAPIV3Schema"]["properties"]
        assert props["dataClass"]["enum"] == ["general", "payments", "phi"]
        assert props["dataClass"]["default"] == "general"


def test_long_running_pods_are_annotated_for_the_metrics_scraper():
    for name, t in TYPES.items():
        props = t["spec"]["parameters"]["openAPIV3Schema"]["properties"]
        assert props["metricsPort"]["default"] == 8081 and props["metricsPath"]["default"] == "/metrics", name
        scrape = props["metricsScrape"]["default"]
        assert scrape is (name not in ("web-app", "scheduled-task")), name  # nginx has no metrics; jobs end
        if t["spec"]["workloadType"] != "deployment":
            continue
        pod = next(r for r in t["spec"]["resources"] if r["id"] == "deployment")["template"]["spec"]["template"]
        assert pod["metadata"]["annotations"] == {
            "prometheus.io/scrape": '${parameters.metricsScrape ? "true" : "false"}',
            "prometheus.io/port": "${string(parameters.metricsPort)}",
            "prometheus.io/path": "${parameters.metricsPath}"}, name


def _containers(t):
    for r in t["spec"]["resources"]:
        spec = r["template"].get("spec") or {}
        pod = (spec.get("template") or spec.get("jobTemplate", {}).get("spec", {}).get("template") or {}).get("spec")
        if pod:
            yield from pod["containers"]


class Observer:
    name = "openchoreo-observer"

    def __init__(self, fail=()):
        self.calls, self.fail = [], set(fail)

    def tool_names(self):
        return list(OBSERVER_TOOLS)

    def call(self, tool, args):
        self.calls.append((tool, args))
        if tool in self.fail:
            raise McpError("down")
        if tool == "query_component_logs":
            return {"logs": [{"timestamp": "2026-11-21T03:00:00Z", "level": "ERROR", "log": "db timeout"}], "total": 1}
        return {"cpuUsage": [{"timestamp": "t", "value": 0.4}] * 20, "requestCount": [{"timestamp": "t", "value": 3}]}


class Api:
    name = "openchoreo"

    def tool_names(self):
        return []

    def call(self, tool, args):
        raise McpError("the API server has no log tools in 1.3")


def test_logs_and_metrics_come_from_1_3s_observer():
    obs = Observer()
    oc = OpenChoreoMcp(Api(), default_namespace="acme", observer=obs)
    got = oc.observe(component="cln-intake-api", env="production", project="clinic", minutes=30)
    assert got["available"] and got["logs"] == ["2026-11-21T03:00:00Z ERROR db timeout"]
    assert len(got["metrics"]["resources"]["cpuUsage"]) == 12  # the last hour at 5-minute steps
    [args] = [a for t, a in obs.calls if t == "query_component_logs"]
    assert args["namespace"] == "acme" and args["component"] == "cln-intake-api" and args["environment"] == "production"
    start, end = (datetime.strptime(args[k], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC) for k in ("start_time", "end_time"))
    assert (end - start).total_seconds() == 30 * 60
    assert {c[0] for c in obs.calls} == set(OBSERVER_TOOLS)
    down = OpenChoreoMcp(Api(), observer=Observer(fail=OBSERVER_TOOLS)).observe(component="c", env="production")
    assert down == {"available": False, "logs": [], "metrics": {}}  # triage works from the alerts alone


class PlanesApi:
    """1.3's control plane MCP, as far as finding an environment's observer: environments name their
    data plane, cluster data planes name their observability plane, which names its observer."""
    name = "openchoreo"

    def __init__(self, envs, planes, observers, fail=False):
        self.envs, self.planes, self.observers, self.fail, self.calls = envs, planes, observers, fail, []

    def tool_names(self):
        return ["list_environments", "get_dataplane", "get_observability_plane"]

    def tool_schema(self, tool):
        return {"properties": {"scope": {}, "name": {}, "namespace_name": {}}}

    def call(self, tool, args):
        self.calls.append((tool, args))
        if self.fail:
            raise McpError("forbidden")
        if tool == "list_environments":
            return {"environments": [{"name": n, "dataPlaneRef": {"kind": "ClusterDataPlane", "name": dp}}
                                     for n, dp in self.envs.items()]}
        if tool == "get_dataplane":
            assert args["scope"] == "cluster"
            ref = self.planes.get(args["name"])
            return {"name": args["name"], "spec": {"planeID": args["name"], **(
                {"observabilityPlaneRef": {"kind": "ClusterObservabilityPlane", "name": ref}} if ref else {})}}
        assert args["scope"] == "cluster"
        return {"name": args["name"], "spec": {"observerURL": self.observers[args["name"]]}}


def test_each_environment_is_read_from_its_own_data_planes_observer():
    api = PlanesApi({"production": "cln-prod", "staging": "cln-nonprod", "dev": "laptop"},
                    {"cln-prod": "cln-prod", "cln-nonprod": "cln-nonprod"},
                    {"cln-prod": "https://observer.cln-prod.planes.example.com/",
                     "cln-nonprod": "https://observer.cln-nonprod.planes.example.com"})
    opened, now = {}, [0.0]
    default = Observer()

    def open_observer(url):
        opened[url] = Observer()
        return opened[url]

    oc = OpenChoreoMcp(api, default_namespace="acme", observer=default, observers=open_observer,
                       clock=lambda: now[0])
    oc.trace_spans(trace_id="4bf9", env="production")
    oc.span_details(trace_id="4bf9", span_id="00f0", env="production")
    oc.observe(component="cln-intake-api", env="staging")
    prod = opened["https://observer.cln-prod.planes.example.com/mcp"]
    assert [t for t, _ in prod.calls] == ["query_trace_spans", "get_span_details"]
    assert opened["https://observer.cln-nonprod.planes.example.com/mcp"].calls
    # A data plane that names no observability plane: the configured observer.
    oc.observe(component="cln-intake-api", env="dev")
    assert default.calls and len(opened) == 2
    # Each environment's answer is kept for a while, and each observer's client reused.
    looked = len(api.calls)
    oc.trace_spans(trace_id="4bf9", env="production")
    assert len(api.calls) == looked and len(opened) == 2
    now[0] += OpenChoreoMcp.OBSERVER_URL_TTL + 1
    oc.trace_spans(trace_id="4bf9", env="production")
    assert len(api.calls) > looked and len(opened) == 2


def test_an_environment_the_control_plane_wont_describe_uses_the_configured_observer():
    default = Observer()
    oc = OpenChoreoMcp(PlanesApi({}, {}, {}, fail=True), observer=default, observers=lambda url: Observer())
    oc.observe(component="c", env="production")
    assert default.calls
    nothing = OpenChoreoMcp(PlanesApi({}, {}, {}, fail=True), observers=lambda url: Observer())
    assert nothing.trace_spans(trace_id="t", env="production") == {"available": False, "spans": []}


def test_the_laptop_check_names_missing_observer_tools():
    found = cluster.check(tool_names=set(), installed_types=set(), installed_flows=set(), wanted_types=set(),
                          wanted_flows=set(), observer_tools={"query_component_logs"})
    assert [f for f in found if f.startswith("Observer")] == [
        "Observer MCP tool missing: query_resource_metrics", "Observer MCP tool missing: query_http_metrics"]
    assert not [f for f in cluster.check(tool_names=set(), installed_types=set(), installed_flows=set(),
                                         wanted_types=set(), wanted_flows=set()) if f.startswith("Observer")]


class ResourceApi:
    """OpenChoreo 1.3.3's MCP handlers' shapes (internal/openchoreo-api/mcphandlers): lists come
    under a key named for the kind, and a binding's summary has a status string but no conditions or
    outputs, which only get_resource_release_binding returns (found by the laptop-aws workflow)."""

    name = "openchoreo"
    SCHEMAS: ClassVar[dict] = {
        "list_resource_release_bindings": {"namespace_name", "resource_name", "limit", "cursor"},
        "get_resource_release_binding": {"namespace_name", "name"},
    }

    def __init__(self, ready=True):
        self.ready = ready

    def tool_names(self):
        return list(self.SCHEMAS)

    def tool_schema(self, tool):
        return {"properties": {k: {"type": "string"} for k in self.SCHEMAS[tool]}}

    def call(self, tool, args):
        status = "Ready" if self.ready else "ResourcesNotReady"
        if tool == "list_resource_release_bindings":
            assert args == {"namespace_name": "default", "resource_name": "orders"}
            return {"resource_release_bindings": [{
                "name": "orders-development", "namespace": "default", "projectName": "shop", "resourceName": "orders",
                "environment": "development", "resourceRelease": "orders-7887ffbbb", "retainPolicy": "Delete",
                "status": status}], "next_cursor": ""}
        assert tool == "get_resource_release_binding"
        assert args == {"namespace_name": "default", "name": "orders-development"}
        return {"name": "orders-development", "environment": "development", "resourceRelease": "orders-7887ffbbb",
                "resourceTypeEnvironmentConfigs": {"size": "small"}, "status": status,
                "outputs": [{"name": "table", "value": "vx-orders-1a2b"},
                            {"name": "password", "secretKeyRef": {"name": "orders-conn", "key": "password"}}],
                "conditions": [{"type": "Ready", "status": "True" if self.ready else "False",
                                "reason": "Ready" if self.ready else "ResourcesNotReady"}]}


def test_resource_bindings_read_1_3s_list_and_detail_shapes():
    oc = OpenChoreoMcp(ResourceApi(), default_namespace="default")
    assert oc.resource_status(name="orders", env="development", project="shop") == {"state": "ready", "message": ""}
    [b] = oc.resource_bindings_of(name="orders", project="shop")
    assert b["env"] == "development" and b["release"] == "orders-7887ffbbb" and b["size"] == "small"
    assert b["outputs"] == [{"name": "table", "value": "vx-orders-1a2b"},
                            {"name": "password", "secret": {"name": "orders-conn", "key": "password"}}]
    waiting = OpenChoreoMcp(ResourceApi(ready=False), default_namespace="default")
    assert waiting.resource_status(name="orders", env="development", project="shop")["state"] == "progressing"
    assert oc.resource_status(name="orders", env="staging", project="shop")["state"] == "absent"


def test_lists_come_under_any_key_1_3_names_them_with():
    from valxel_sdlc.integrations.openchoreo import _condition, _list

    assert _list({"resource_release_bindings": [{"name": "a"}], "next_cursor": ""}) == [{"name": "a"}]
    assert _list({"cluster_traits": [{"name": "t"}], "next_cursor": ""}) == [{"name": "t"}]  # unknown key, one list
    assert _condition({"status": "Ready"}, "Ready") == "True"
    assert _condition({"status": "ResourcesNotReady"}, "Ready") == "False"
    assert _condition({"status": {"conditions": [{"type": "Ready", "status": "True"}]}}, "Ready") == "True"


# ---------------------------------------------------------------- the mesh: the platform's definitions
PROJECT = yaml.safe_load((OC / "project-type.yaml").read_text())


def _rendered(project_type, rid):
    return next(r["template"] for r in project_type["spec"]["resources"] if r["id"] == rid)


def test_every_product_namespace_is_meshed_strict_and_denies_by_default():
    assert PROJECT["kind"] == "ClusterProjectType" and PROJECT["metadata"]["name"] == "valxel"
    ns = _rendered(PROJECT, "cell-namespace")
    assert "istio.io/dataplane-mode" in str(ns["metadata"]["labels"])
    assert _rendered(PROJECT, "strict-mtls")["spec"]["mtls"]["mode"] == "STRICT"
    deny = _rendered(PROJECT, "allow-nothing")
    assert deny["kind"] == "AuthorizationPolicy" and not deny.get("spec")
    scrape = _rendered(PROJECT, "metrics-collector")["spec"]["rules"]
    assert scrape == [{"from": [{"source": {"namespaces": ["observability"]}}],
                      "to": [{"operation": {"ports": ["8081"]}}]}]  # the collector reaches the metrics port only


def test_every_component_runs_as_its_own_service_account():
    for name, t in TYPES.items():
        assert _pod(t)["spec"]["serviceAccountName"] == "${metadata.componentName}", name
        sas = [r["template"] for r in t["spec"]["resources"] if r["template"]["kind"] == "ServiceAccount"]
        # An agent's eval grader runs beside it as its own account, so the agent never holds the
        # grader's read-any-run client (template-agent evals/grader.py).
        own = ["${metadata.componentName}"] + (["${metadata.componentName}-evals"] if name == "agent" else [])
        assert [s["metadata"]["name"] for s in sas] == own, name


def test_each_component_allows_only_its_declared_callers():
    for name, t in TYPES.items():
        props = t["spec"]["parameters"]["openAPIV3Schema"]["properties"]
        assert props["allowedCallers"]["default"] == [] and props["fromIngress"]["default"] is False, name
        callers = next(r for r in t["spec"]["resources"] if r["id"] == "mesh-callers")
        assert "includeWhen" in callers, name  # nothing declared: no rule, so allow-nothing holds
        rules = callers["template"]["spec"]["rules"]
        assert "metadata.namespace" in rules and "c.component" in rules, name  # callers in the same namespace only
        assert '"notPorts": ["8081"]' in rules, name  # the gateway never reaches the metrics port


class ProjectApi:
    name = "openchoreo"

    def __init__(self):
        self.calls, self.params = [], {"dataClass": "phi"}

    def tool_names(self):
        return ["get_project", "list_projects", "create_project", "get_component", "patch_component"]

    def tool_schema(self, tool):
        props = {"create_project": {"namespace_name", "project_name", "deployment_pipeline", "type_name",
                                    "type_kind"},
                 "patch_component": {"namespace_name", "component_name", "parameters"}}.get(
            tool, {"namespace_name", "project_name", "component_name"})
        return {"properties": {k: {"type": "string"} for k in props}}

    def call(self, tool, args):
        self.calls.append((tool, args))
        if tool in ("get_project",):
            raise McpError("not found")
        if tool == "list_projects":
            return {"projects": []}
        if tool == "get_component":
            return {"spec": {"parameters": dict(self.params)}}
        if tool == "patch_component":
            self.params = args["parameters"]
        return {}


def test_projects_are_created_with_the_platforms_project_type():
    api = ProjectApi()
    assert OpenChoreoMcp(api, default_namespace="acme").ensure_project(project="pay", pipeline="p") == "created"
    created = next(a for t, a in api.calls if t == "create_project")
    assert created["type_name"] == "valxel" and created["type_kind"] == "ClusterProjectType"


def test_setting_mesh_parameters_keeps_the_components_others():
    api = ProjectApi()
    oc = OpenChoreoMcp(api, default_namespace="acme")
    callers = [{"component": "bff", "ports": [8080]}]
    assert oc.set_parameters(component="api", parameters={"allowedCallers": callers}, project="pay") == "updated"
    assert api.params == {"dataClass": "phi", "allowedCallers": callers}  # patch replaces all: merged first
    assert oc.set_parameters(component="api", parameters={"allowedCallers": callers}, project="pay") == "unchanged"


class Projects:
    """1.3's list_projects, with each project's type as the API reports it."""
    name = "openchoreo"

    def __init__(self, projects):
        self.projects = projects

    def tool_names(self):
        return ["list_projects", "create_project"]

    def tool_schema(self, tool):
        return {"properties": {"namespace_name": {}, "project_name": {}, "deployment_pipeline": {},
                               "type_name": {}, "type_kind": {}}}

    def call(self, tool, args):
        assert tool == "list_projects"
        return {"projects": self.projects}


def test_a_project_made_before_the_platforms_type_is_reported_not_changed():
    oc = OpenChoreoMcp(Projects([
        {"name": "farm", "type": {"kind": "ClusterProjectType", "name": "valxel"}},
        {"name": "shop", "type": {"kind": "ClusterProjectType", "name": "default"}},
        {"name": "old"}]), default_namespace="acme")
    assert oc.ensure_project(project="farm", pipeline="farm") == "exists"
    said = oc.ensure_project(project="shop", pipeline="shop")
    assert said.startswith("exists, but as ClusterProjectType default") and "recreate" in said
    assert oc.ensure_project(project="old", pipeline="old") == "exists"  # the server didn't say its type


def test_a_scheduled_job_learns_its_workspace_and_product_so_its_run_records_are_scoped():
    job = {"component_type": "cronjob/scheduled-task"}
    assert component_parameters(job, "phi", "job", workspace="ws-acme", product="EMR") == {
        "role": "job", "dataClass": "phi", "workspace": "ws-acme", "product": "EMR"}
    # Other types don't declare them, so they aren't sent.
    assert "workspace" not in component_parameters({"component_type": "deployment/service"}, "phi", workspace="w")
    t = TYPES["scheduled-task"]
    props = t["spec"]["parameters"]["openAPIV3Schema"]["properties"]
    assert props["workspace"]["default"] == "" and props["product"]["default"] == ""
    env = _pod(t)["spec"]["containers"][0]["env"]
    assert '{"name": "JOB_WORKSPACE", "value": parameters.workspace}' in env
    assert '{"name": "JOB_PRODUCT", "value": parameters.product}' in env
