"""OpenChoreo interface: component builds (WorkflowRuns) and deployments (ReleaseBindings).

OpenChoreo 1.x model: a WorkflowRun builds a commit; the result becomes the component's latest
ComponentRelease, an immutable snapshot; a ReleaseBinding binds one release to one environment.
Deploying to the first environment binds the latest release; promoting binds the release that
the previous environment runs. Bindings report readiness in their status.

Managed services (VX-19) follow the same model: a Resource (from a platform ClusterResourceType)
gets an immutable ResourceRelease per change, and a ResourceReleaseBinding binds a release to one
environment with that environment's size. The pipeline binds resources before the components
that use them, and never deletes one.

Agents may deploy only to non-production environments (VX-3). Production is bound after the G6
approval, on behalf of the human approver, and the pipeline waits until it is ready.

`OpenChoreoMcp` drives the control plane's MCP server (`<api host>/mcp`) with a client-
credentials token for OpenChoreo's confidential service client. Tool arguments are matched to
the published tool schemas, so the adapter tolerates renamed parameters across releases.
"""

from __future__ import annotations

import itertools
import logging
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from .mcp_client import McpError, McpTools, fit_args, pick_tool

log = logging.getLogger(__name__)

PIPELINE = ("dev", "staging", "production")
# Every product project is created with the platform's ClusterProjectType (platform/openchoreo/project-type.yaml).
PROJECT_TYPE = "valxel"


def untyped(project: dict) -> str:
    """'' for a project of the platform's type, else what to say about it. A project's type can't
    change after creation (OpenChoreo rejects it), so one made before the platform's type existed
    (OpenChoreo's "default") stays outside the mesh rules until it's recreated."""
    t = _get(project, "type", "spec.type")
    if not isinstance(t, dict) or not t.get("name"):
        return ""  # the server didn't say: nothing to report
    if t.get("name") == PROJECT_TYPE and t.get("kind", "ClusterProjectType") == "ClusterProjectType":
        return ""
    return (f"exists, but as {t.get('kind', 'ClusterProjectType')} {t['name']}, not the platform's {PROJECT_TYPE}: "
            "its environments don't get the mesh rules (mTLS, deny by default, declared calls). A project's "
            "type can't change, so recreate the project to get them")


class OpenChoreo(Protocol):
    def run_workflow(self, *, component: str, ref: str, kind: str, project: str | None = None,
                     namespace: str | None = None) -> dict: ...  # {"run_id", "status", "url"}
    def run_status(self, *, run_id: str, component: str, project: str | None = None,
                   namespace: str | None = None) -> dict: ...  # {"status": running|succeeded|failed, "message"}
    def promote(self, *, component: str, env: str, actor: str, actor_type: str, project: str | None = None,
                namespace: str | None = None, pipeline: tuple[str, ...] = PIPELINE) -> dict: ...
    def deployment(self, *, component: str, env: str, project: str | None = None,
                   namespace: str | None = None) -> dict: ...  # {"state": ready|progressing|failed|absent, ...}
    def environment(self, component: str) -> str | None: ...  # furthest environment requested so far
    # Change-set environments (valxel_sdlc.changeset_env): one per open change set, on the data plane
    # of an existing environment, outside the deployment pipeline, deleted when the change set merges.
    def create_environment(self, *, name: str, like: str, project: str | None = None,
                           namespace: str | None = None, labels: dict | None = None) -> dict: ...
    def delete_environment(self, *, name: str, project: str | None = None, namespace: str | None = None) -> None: ...
    def list_environments(self, *, namespace: str | None = None) -> list[dict]: ...  # [{"name", "created", "labels"}]
    def bind_latest(self, *, component: str, env: str, actor: str, project: str | None = None,
                    namespace: str | None = None) -> dict: ...  # the component's newest release, in env
    def unbind(self, *, component: str, env: str, project: str | None = None, namespace: str | None = None) -> None: ...
    def register_component(self, *, component: str, project: str | None, namespace: str | None,
                           component_type: str, workflow: str | None, repo_url: str, branch: str,
                           parameters: dict | None = None) -> str: ...  # the type's parameters, e.g. an agent's isolation
    # Adds the traits a component lacks (by instanceName); never changes or removes one. Returns
    # the instance names added.
    def ensure_traits(self, *, component: str, traits: list[dict], project: str | None = None,
                      namespace: str | None = None) -> list[str]: ...
    # Merges `parameters` into the component's type parameters, keeping the others; the change takes
    # effect with the component's next release, promoted like any other. Returns "updated" or "unchanged".
    def set_parameters(self, *, component: str, parameters: dict, project: str | None = None,
                       namespace: str | None = None) -> str: ...
    # Operations: what a component is doing in an environment, and putting its previous release back.
    def observe(self, *, component: str, env: str, project: str | None = None, namespace: str | None = None,
                minutes: int = 60, search: str = "",
                until: datetime | None = None) -> dict: ...  # {"available", "logs": [str], "metrics": {...}}
    # until: the window's end (default now); the window is [until - minutes, until].
    # A component's HTTP metrics over days, hourly, for tuning its targets (ops/tuning.py):
    # {"available", "series": {name: [{"timestamp", "value"}, ...]}}.
    def http_history(self, *, component: str, env: str, project: str | None = None, namespace: str | None = None,
                     days: int = 28) -> dict: ...
    # One request's trace from the observability plane (OpenChoreo 1.3's observer): its spans,
    # [{"span_id", "name", "kind", "parent", "start", "end", "duration_ms", "status", "message"}],
    # and one span's attributes. available=False when the observer can't say.
    def trace_spans(self, *, trace_id: str, env: str, project: str | None = None, namespace: str | None = None,
                    minutes: int = 360) -> dict: ...  # {"available", "spans": [...]}
    def span_details(self, *, trace_id: str, span_id: str, env: str | None = None,
                     namespace: str | None = None) -> dict: ...  # {"attributes", "resource"}
    def rollback(self, *, component: str, env: str, actor: str, actor_type: str, project: str | None = None,
                 namespace: str | None = None) -> dict: ...  # {"from", "to"}
    # Managed services (VX-19).
    def list_resources(self, *, project: str, namespace: str | None = None) -> list[dict]: ...  # [{"name", "type", "parameters"}]
    def apply_resource(self, *, name: str, type: str, parameters: dict, project: str,
                       namespace: str | None = None) -> dict: ...  # {"name", "release", "change": created|updated|unchanged}
    def bind_resource(self, *, name: str, env: str, size: str, actor: str, actor_type: str, project: str,
                      namespace: str | None = None, pipeline: tuple[str, ...] = PIPELINE,
                      retain: bool = False, configs: dict | None = None) -> dict: ...
    # retain: keep the data if the binding goes; configs: the type's other per-environment settings
    def resource_status(self, *, name: str, env: str, project: str,
                        namespace: str | None = None) -> dict: ...  # {"state": ready|progressing|failed|absent, "message"}
    # A product's own environments (valxel_sdlc.environments): created at the product gate on the
    # product's data planes, which the platform registers once their clusters exist. Production is
    # created for the person who approved the gate, never by an agent (VX-3).
    def data_plane(self, *, name: str, namespace: str | None = None) -> dict: ...  # {"state": ready|absent, ...}
    def ensure_project(self, *, project: str, pipeline: str, namespace: str | None = None) -> str: ...  # created|exists
    def ensure_environment(self, *, name: str, data_plane: str, production: bool, actor: str,
                           namespace: str | None = None, labels: dict | None = None) -> str: ...  # created|exists
    def ensure_pipeline(self, *, name: str, stages: list[str], namespace: str | None = None) -> str: ...
    # The capacity a release binding runs with in one environment (valxel_sdlc.capacity.binding_configs):
    # componentTypeEnvironmentConfigs and traitEnvironmentConfigs, replacing what was set before.
    def configure_binding(self, *, component: str, env: str, configs: dict, traits: dict,
                          project: str | None = None, namespace: str | None = None) -> dict: ...
    # Inventory (read only): where a component runs and what a resource is, per environment.
    def component_bindings(self, *, component: str, project: str | None = None,
                           namespace: str | None = None) -> list[dict]: ...  # [{"env", "release", "state", "binding"}]
    def resource_bindings_of(self, *, name: str, project: str,
                             namespace: str | None = None) -> list[dict]: ...
    # [{"env", "release", "state", "binding", "size", "outputs": [{"name", "value"} | {"name", "secret": {"name", "key"}}]}]


# Who may roll production back: a person, or the tool under the platform's remediation policy
# (ops/remediation.py: only a recent release, and the release restored was already approved).
ROLLBACK_ACTORS = ("human", "policy")


def check_promotion(env: str, actor_type: str, pipeline: tuple[str, ...]) -> None:
    if env not in pipeline:
        raise ValueError(f"Unknown environment {env!r}; the pipeline is {list(pipeline)}")
    if env == pipeline[-1] and actor_type != "human":
        raise PermissionError("Agents cannot promote to production (VX-3); G6 is a human action")


# The platform build workflow's steps (platform/openchoreo/build-workflow.yaml), as the stub reports them.
BUILD_STEPS = tuple({"name": n, "phase": "Succeeded", "message": ""}
                    for n in ("checkout", "build-image", "push", "scan-image", "sbom", "sign", "attest-provenance"))


class StubOpenChoreo:
    """In memory. Builds succeed and deployments are ready at once unless a test says otherwise
    through `run_results` (component -> status) or `deploy_results` ((component, env) -> state)."""

    def __init__(self) -> None:
        self.runs: list[dict] = []
        self.deployments: dict[str, str] = {}  # component -> furthest env requested
        self.promotions: list[dict] = []
        self.run_results: dict[str, str] = {}
        self.deploy_results: dict[tuple[str, str], str] = {}
        self.run_tasks: dict[str, list[dict]] = {}  # component -> build steps
        self.components: dict[str, dict] = {}  # registered by provisioning
        self.observations: dict[tuple[str, str], dict] = {}  # (component, env) -> what observe returns
        self.http_histories: dict[tuple[str, str], dict] = {}  # (component, env) -> what http_history returns
        self.rollbacks: list[dict] = []
        self.resources: dict[str, dict] = {}  # name -> {"type", "parameters", "project", "releases": n}
        self.resource_bindings: list[dict] = []
        self.resource_results: dict[tuple[str, str], str] = {}  # (name, env) -> state
        self.traits: dict[str, list[dict]] = {}  # component -> traits
        self.environments: dict[str, dict] = {}  # change-set environments: name -> {"like", "created", ...}
        self.env_bindings: dict[tuple[str, str], str] = {}  # (component, change-set env) -> release
        self.env_results: dict[tuple[str, str], str] = {}  # tests: (component, env) -> state
        self.refuse_environments = False  # tests: an OpenChoreo that can't create environments
        self.data_planes: set[str] = set()  # registered data planes (the platform registers them)
        self.projects: dict[str, dict] = {}
        self.product_environments: dict[str, dict] = {}
        self.pipelines: dict[str, list[str]] = {}
        self.binding_configs: dict[tuple[str, str], dict] = {}  # (component, env) -> capacity applied
        self._seq = itertools.count(1)
        self._lock = threading.Lock()

    def register_component(self, *, component, project, namespace, component_type, workflow, repo_url,
                           branch, parameters=None) -> str:
        with self._lock:
            new = component not in self.components
            self.components.setdefault(component, {"project": project, "namespace": namespace,
                                                   "component_type": component_type, "workflow": workflow,
                                                   "repo_url": repo_url, "branch": branch,
                                                   "parameters": dict(parameters or {})})
        return "created" if new else "exists"

    def set_parameters(self, *, component, parameters, project=None, namespace=None) -> str:
        with self._lock:
            c = self.components.get(component)
            if c is None:
                raise LookupError(f"no component {component!r}")
            merged = {**c["parameters"], **parameters}
            changed = merged != c["parameters"]
            c["parameters"] = merged
        return "updated" if changed else "unchanged"

    def ensure_traits(self, *, component, traits, project=None, namespace=None) -> list[str]:
        from ..ops.alert_rules import missing

        with self._lock:
            have = self.traits.setdefault(component, [])
            add = missing(have, traits)
            have.extend(add)
        return [t["instanceName"] for t in add]

    def run_workflow(self, *, component, ref, kind, project=None, namespace=None) -> dict:
        with self._lock:
            run = {"run_id": f"wfr-{next(self._seq)}", "component": component, "ref": ref, "kind": kind,
                   "project": project, "status": "running", "url": ""}
            self.runs.append(run)
            return dict(run)

    def run_status(self, *, run_id, component, project=None, namespace=None) -> dict:
        return {"status": self.run_results.get(component, "succeeded"), "message": "",
                "tasks": list(self.run_tasks.get(component, BUILD_STEPS)),
                "started_at": "2026-11-02T15:10:00+00:00", "finished_at": "2026-11-02T15:16:00+00:00"}

    def environment(self, component: str) -> str | None:
        with self._lock:
            return self.deployments.get(component)

    def promote(self, *, component, env, actor, actor_type, project=None, namespace=None,
                pipeline=PIPELINE) -> dict:
        check_promotion(env, actor_type, pipeline)
        with self._lock:
            current = self.deployments.get(component)
            target, prev = pipeline.index(env), (pipeline.index(current) if current in pipeline else -1)
            if target > prev + 1:
                raise ValueError(f"{component}: cannot promote from {current!r} to {env!r}")
            if target == prev + 1:
                self.deployments[component] = env
            rec = {"component": component, "env": env, "actor": actor, "actor_type": actor_type,
                   "release": f"{component.rsplit('/', 1)[-1]}-r1"}
            self.promotions.append(rec)
            return dict(rec)

    def data_plane(self, *, name, namespace=None) -> dict:
        with self._lock:
            return {"state": "ready" if name in self.data_planes else "absent", "name": name}

    def ensure_project(self, *, project, pipeline, namespace=None) -> str:
        with self._lock:
            new = project not in self.projects
            self.projects.setdefault(project, {"pipeline": pipeline, "namespace": namespace,
                                               "type": {"kind": "ClusterProjectType", "name": PROJECT_TYPE}})
        return "created" if new else (untyped(self.projects[project]) or "exists")

    def ensure_environment(self, *, name, data_plane, production, actor, namespace=None, labels=None) -> str:
        if production and not str(actor).startswith("human:"):
            raise PermissionError("Agents cannot create production environments (VX-3)")
        with self._lock:
            if data_plane not in self.data_planes:
                raise ValueError(f"{data_plane}: no such data plane")
            new = name not in self.product_environments
            self.product_environments.setdefault(name, {"data_plane": data_plane, "production": production,
                                                        "actor": actor, "namespace": namespace,
                                                        "labels": dict(labels or {})})
        return "created" if new else "exists"

    def ensure_pipeline(self, *, name, stages, namespace=None) -> str:
        with self._lock:
            new = name not in self.pipelines
            self.pipelines.setdefault(name, list(stages))
        return "created" if new else "exists"

    def configure_binding(self, *, component, env, configs, traits, project=None, namespace=None) -> dict:
        with self._lock:
            self.binding_configs[(component, env)] = {"configs": configs, "traits": traits}
        return {"component": component, "env": env}

    def create_environment(self, *, name, like, project=None, namespace=None, labels=None) -> dict:
        if self.refuse_environments:
            raise McpError("openchoreo: no tool create_environment")
        from datetime import datetime

        with self._lock:
            env = self.environments.setdefault(name, {"name": name, "like": like, "project": project,
                                                      "namespace": namespace, "labels": dict(labels or {}),
                                                      "created": datetime.now(UTC).isoformat()})
            return dict(env)

    def delete_environment(self, *, name, project=None, namespace=None) -> None:
        with self._lock:
            self.environments.pop(name, None)
            for key in [k for k in self.env_bindings if k[1] == name]:
                del self.env_bindings[key]
            self.resource_bindings = [b for b in self.resource_bindings if b["env"] != name]

    def list_environments(self, *, namespace=None) -> list[dict]:
        with self._lock:
            return [dict(e) for e in self.environments.values()]

    def bind_latest(self, *, component, env, actor, project=None, namespace=None) -> dict:
        with self._lock:
            if env not in self.environments:
                raise ValueError(f"{env}: no such environment")
            release = f"{component.rsplit('/', 1)[-1]}-r{next(self._seq)}"
            self.env_bindings[(component, env)] = release
        return {"component": component, "env": env, "release": release, "actor": actor, "actor_type": "agent"}

    def unbind(self, *, component, env, project=None, namespace=None) -> None:
        with self._lock:
            self.env_bindings.pop((component, env), None)

    def observe(self, *, component, env, project=None, namespace=None, minutes=60, search="", until=None) -> dict:
        got = dict(self.observations.get((component, env)) or {"available": True, "logs": [], "metrics": {}})
        if search:
            got["logs"] = [line for line in got.get("logs") or [] if search in line]
        return got

    def http_history(self, *, component, env, project=None, namespace=None, days=28) -> dict:
        got = self.http_histories.get((component, env))
        return dict(got) if got else {"available": False, "series": {}}

    def trace_spans(self, *, trace_id, env, project=None, namespace=None, minutes=360) -> dict:
        spans = (getattr(self, "traces", {}) or {}).get(trace_id)
        return {"available": spans is not None, "spans": [dict(x) for x in spans or []]}

    def span_details(self, *, trace_id, span_id, env=None, namespace=None) -> dict:
        return dict((getattr(self, "span_attrs", {}) or {}).get((trace_id, span_id)) or {})

    def rollback(self, *, component, env, actor, actor_type, project=None, namespace=None) -> dict:
        if actor_type not in ROLLBACK_ACTORS:
            raise PermissionError("Only a person, or the tool under the remediation policy, can roll back production (VX-3)")
        with self._lock:
            rec = {"component": component, "env": env, "from": "r2", "to": "r1", "actor": actor}
            self.rollbacks.append(rec)
        return dict(rec)

    def list_resources(self, *, project, namespace=None) -> list[dict]:
        with self._lock:
            return [{"name": n, "type": r["type"], "parameters": dict(r["parameters"])}
                    for n, r in sorted(self.resources.items()) if r["project"] == project]

    def apply_resource(self, *, name, type, parameters, project, namespace=None) -> dict:
        with self._lock:
            prior = self.resources.get(name)
            if prior and prior["type"] != type:
                raise ValueError(f"{name} is a {prior['type']}; the pipeline never replaces a resource")
            if prior and prior["parameters"] == parameters:
                return {"name": name, "release": f"{name}-r{prior['releases']}", "change": "unchanged"}
            n = (prior or {}).get("releases", 0) + 1
            self.resources[name] = {"type": type, "parameters": dict(parameters), "project": project,
                                    "namespace": namespace, "releases": n}
            return {"name": name, "release": f"{name}-r{n}", "change": "updated" if prior else "created"}

    def bind_resource(self, *, name, env, size, actor, actor_type, project, namespace=None, pipeline=PIPELINE,
                      retain=False, configs=None) -> dict:
        check_promotion(env, actor_type, pipeline)
        with self._lock:
            r = self.resources.get(name)
            if r is None:
                raise ValueError(f"{name}: no such resource to bind")
            rec = {"name": name, "env": env, "size": size, "release": f"{name}-r{r['releases']}", "actor": actor,
                   "actor_type": actor_type, "retain": retain, "configs": dict(configs or {})}
            self.resource_bindings.append(rec)
            return dict(rec)

    def resource_status(self, *, name, env, project, namespace=None) -> dict:
        with self._lock:
            bound = any(b["name"] == name and b["env"] == env for b in self.resource_bindings)
        if not bound:
            return {"state": "absent", "message": ""}
        state = self.resource_results.get((name, env), "ready")
        return {"state": state, "message": "" if state == "ready" else f"{name} is {state} in {env}"}

    def component_bindings(self, *, component, project=None, namespace=None) -> list[dict]:
        with self._lock:
            current = self.deployments.get(component)
            rolled = sum(1 for r in self.rollbacks if r["component"] == component)
        if current not in PIPELINE:
            return []
        return [{"env": env, "release": f"{component.rsplit('/', 1)[-1]}-r{2 - rolled if env == 'production' else 2}",
                 "state": self.deploy_results.get((component, env), "ready"), "binding": f"{component.rsplit('/', 1)[-1]}-{env}"}
                for env in PIPELINE[:PIPELINE.index(current) + 1]]

    def resource_bindings_of(self, *, name, project, namespace=None) -> list[dict]:
        with self._lock:
            latest = {b["env"]: b for b in self.resource_bindings if b["name"] == name}
            outputs = dict(getattr(self, "resource_outputs", {}))
        return [{"env": env, "release": b["release"], "size": b["size"], "binding": f"{name}-{env}",
                 "state": self.resource_results.get((name, env), "ready"), "outputs": list(outputs.get((name, env), []))}
                for env, b in latest.items()]

    def release_image(self, *, component, project=None, namespace=None, release: str = "") -> dict:
        """Stub releases run a made-up image pinned by digest (tests set `images[(component, release)]`)."""
        import hashlib

        name = release or f"{component.rsplit('/', 1)[-1]}-r1"
        image = getattr(self, "images", {}).get((component, name))
        return {"release": name, "image": image or f"ghcr.io/example/{component.rsplit('/', 1)[-1]}@sha256:"
                + hashlib.sha256(f"{component}@{name}".encode()).hexdigest()}

    def deployment(self, *, component, env, project=None, namespace=None) -> dict:
        with self._lock:
            current = self.deployments.get(component)
            bound = self.env_bindings.get((component, env))
        if bound:  # a change-set environment
            return {"state": self.env_results.get((component, env), "ready"), "release": bound,
                    "url": f"https://{component.rsplit('/', 1)[-1]}.{env}.example.internal"}
        if env not in PIPELINE:
            return {"state": "absent"}
        if current is None or PIPELINE.index(current) < PIPELINE.index(env if env in PIPELINE else "dev"):
            return {"state": "absent"}
        return {"state": self.deploy_results.get((component, env), "ready"), "release": "r1", "url": ""}


# --------------------------------------------------------------------------- MCP adapter

_NS = ("namespace", "namespace_name", "namespaceName")
_PROJECT = ("project", "project_name", "projectName")
_COMPONENT = ("component", "component_name", "componentName")
_ENV = ("environment", "environment_name", "env", "environmentName")
_RELEASE = ("release", "release_name", "component_release", "releaseName")
_RUN = ("name", "workflow_run", "workflow_run_name", "run_name", "workflowRunName")


def _get(d: Any, *paths: str) -> Any:
    """First non-empty value among dotted paths, e.g. 'spec.environment'."""
    for path in paths:
        cur = d
        for part in path.split("."):
            cur = cur.get(part) if isinstance(cur, dict) else None
        if cur not in (None, "", []):
            return cur
    return None


# The keys lists come under. OpenChoreo 1.3's MCP handlers name each list for its kind
# ({"resource_release_bindings": [...], "next_cursor": ...}); any other list of objects is taken too.
LIST_KEYS = ("items", "data", "release_bindings", "releaseBindings", "bindings", "results",
             "resource_release_bindings", "resources", "resource_releases", "releases", "environments",
             "projects", "components", "workloads", "workflow_runs")


def _list(res: Any) -> list[dict]:
    if isinstance(res, list):
        return [r for r in res if isinstance(r, dict)]
    if isinstance(res, dict):
        for k in LIST_KEYS:
            if isinstance(res.get(k), list):
                return [r for r in res[k] if isinstance(r, dict)]
        if _get(res, "name", "metadata.name"):
            return [res]
        lists = [v for v in res.values() if isinstance(v, list) and v and all(isinstance(x, dict) for x in v)]
        if len(lists) == 1:
            return list(lists[0])
    return []


def _digest_in(obj: Any) -> str:
    """The first container image pinned by digest (repo@sha256:...) anywhere in a resource."""
    if isinstance(obj, str):
        return obj if "@sha256:" in obj and " " not in obj else ""
    items = obj.values() if isinstance(obj, dict) else obj if isinstance(obj, list) else ()
    for v in items:
        found = _digest_in(v)
        if found:
            return found
    return ""


def _condition(obj: dict, ctype: str) -> str | None:
    for c in _get(obj, "status.conditions", "conditions") or []:
        if isinstance(c, dict) and c.get("type") == ctype:
            return str(c.get("status"))
    # OpenChoreo 1.3's list summaries carry no conditions, only `status`: "Ready", or the Ready
    # condition's reason when it isn't.
    if ctype == "Ready" and isinstance(obj, dict) and isinstance(obj.get("status"), str) and obj["status"]:
        return "True" if obj["status"] == "Ready" else "False"
    return None


OBSERVER_TOOLS = ("query_component_logs", "query_resource_metrics", "query_http_metrics")  # 1.3's observer


def tools_used() -> list[tuple[str, ...]]:
    """Every tool this client calls, as the alternative names it accepts for each (first that the
    server offers wins). Read from this module's own calls, so it can't drift from them; `valxel dev
    cluster check` compares it with what an OpenChoreo server actually offers."""
    import re
    from pathlib import Path

    src = Path(__file__).read_text()
    found = []
    for m in re.finditer(r'(?:_call|pick_tool)\((?:self\.server, )?\(?((?:"[a-z_]+",?\s*)+)\)?', src):
        names = tuple(re.findall(r'"([a-z_]+)"', m.group(1)))
        if names and names not in found:
            found.append(names)
    # Looked up with a get tool or, failing that, found in a list (_get_or_find).
    return found + [("get_project", "list_projects"), ("get_environment", "list_environments")]


class OpenChoreoMcp:
    def __init__(self, server: McpTools, *, default_namespace: str = "default", console_url: str = "",
                 git_secret_ref: str = "", observer: McpTools | None = None,
                 observers: Callable[[str], McpTools] | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.server = server
        # The observability plane's MCP server (1.3: openchoreo-observer). Each environment's data plane
        # names its own observability plane, whose observer answers for that plane only; `observers`
        # opens a client for an observer URL, and `observer` is the one used when an environment's
        # records don't name one (the laptop, an older control plane).
        self.observer = observer
        self._observers = observers
        self._clock = clock
        self._observer_urls: dict[tuple[str, str], tuple[str, float]] = {}
        self._observer_clients: dict[str, McpTools] = {}
        self.default_namespace = default_namespace
        self.console_url = console_url.rstrip("/")
        # The SecretReference that holds GitHub credentials for builds of private repos (OpenChoreo
        # 1.3: a workflow's repository.secretRef); empty for public repos.
        self.git_secret_ref = git_secret_ref
        self._requested: dict[str, str] = {}
        self._lock = threading.Lock()

    @staticmethod
    def name(component: str) -> str:
        """Repos are "<org>/<repo>"; the OpenChoreo component is the repo name unless the
        product's runtime maps it (the caller passes the mapped name)."""
        return component.rsplit("/", 1)[-1]

    def _call(self, candidates: tuple[str, ...], wanted: dict) -> Any:
        tool = pick_tool(self.server, *candidates)
        return self.server.call(tool, fit_args(self.server, tool, wanted))

    def _scope(self, component: str, project: str | None, namespace: str | None) -> dict:
        return {_NS: namespace or self.default_namespace, _PROJECT: project, _COMPONENT: self.name(component)}

    # -- components
    def register_component(self, *, component, project, namespace, component_type, workflow, repo_url,
                           branch, parameters=None) -> str:
        """Create the component if missing. The pipeline triggers builds itself (autoBuild off) and
        deploys through release bindings (autoDeploy off), so every change passes the gates."""
        scope = self._scope(component, project, namespace)
        try:
            if self._call(("get_component",), scope):
                return "exists"
        except McpError:
            pass  # not found
        tool = pick_tool(self.server, "create_component")
        wf = (self.server.tool_schema(tool).get("properties") or {}).get("workflow") or {}
        if wf.get("type") == "object":
            # OpenChoreo 1.3+: the workflow is {name, kind, parameters}, and the repository lives in its
            # parameters (the workflow's schema marks which: repository.url, revision.branch, secretRef).
            repo = {"url": repo_url, "revision": {"branch": branch}}
            if self.git_secret_ref:
                repo["secretRef"] = self.git_secret_ref
            built = {("workflow",): {"name": workflow, "kind": "ClusterWorkflow",
                                     "parameters": {"repository": repo}} if workflow else None}
        else:  # earlier releases: flat arguments
            built = {("workflow", "workflow_name", "build_workflow"): workflow,
                     ("repository_url", "repo_url", "git_repository", "repository"): repo_url,
                     ("branch", "git_branch"): branch}
        self.server.call(tool, fit_args(self.server, tool, {
            _NS: scope[_NS], _PROJECT: scope[_PROJECT],
            (*_COMPONENT, "name"): scope[_COMPONENT],  # 1.3 names the new component `name`
            ("component_type", "componentType", "type"): component_type,
            **built,
            ("auto_deploy", "autoDeploy"): False,
            ("auto_build", "autoBuild"): False,
            **({("parameters", "component_parameters", "componentParameters"): dict(parameters)} if parameters else {}),
        }))
        return "created"

    # -- builds
    def run_workflow(self, *, component, ref, kind, project=None, namespace=None) -> dict:
        res = self._call(("trigger_workflow_run",), {
            **self._scope(component, project, namespace), ("commit", "revision", "git_commit", "ref"): ref})
        run_id = _get(res, "name", "metadata.name", "workflow_run", "workflowRun.name") if isinstance(res, dict) else res
        if not run_id:
            raise McpError(f"openchoreo: trigger_workflow_run returned no run name: {str(res)[:200]}")
        return {"run_id": str(run_id), "component": component, "ref": ref, "kind": kind, "project": project,
                "status": "running", "url": self._console(project, component, namespace)}

    def run_status(self, *, run_id, component, project=None, namespace=None) -> dict:
        res = self._call(("get_workflow_run_status", "get_workflow_run"), {
            **self._scope(component, project, namespace), _RUN: run_id})
        res = res if isinstance(res, dict) else {"status": res}
        if _condition(res, "WorkflowFailed") == "True":
            status = "failed"
        elif _condition(res, "WorkflowSucceeded") == "True":
            status = "succeeded"
        else:
            raw = str(_get(res, "status.phase", "phase", "status") or "").lower()
            status = ("succeeded" if raw in ("succeeded", "success", "completed")
                      else "failed" if raw in ("failed", "error") else "running")
        failed = [t for t in _get(res, "status.tasks", "tasks") or []
                  if isinstance(t, dict) and str(t.get("phase", "")).lower() in ("failed", "error")]
        message = "; ".join(f"{t.get('name')}: {t.get('message', '')}".strip(": ") for t in failed)
        tasks = [{"name": t.get("name", ""), "phase": t.get("phase", ""), "message": t.get("message", "")}
                 for t in _get(res, "status.tasks", "tasks") or [] if isinstance(t, dict)]
        return {"status": status, "message": message, "tasks": tasks,
                "started_at": str(_get(res, "status.startedAt", "startedAt", "status.startTime") or ""),
                "finished_at": str(_get(res, "status.completedAt", "status.finishedAt", "completedAt",
                                        "status.completionTime") or "")}

    # -- deployments
    def _bindings(self, component, project, namespace) -> list[dict]:
        return _list(self._call(("list_release_bindings",), self._scope(component, project, namespace)))

    @staticmethod
    def _env_of(b: dict) -> str:
        return str(_get(b, "environment", "spec.environment", "environmentName") or "")

    @staticmethod
    def _release_of(b: dict) -> str:
        return str(_get(b, "release", "spec.releaseName", "spec.release", "releaseName") or "")

    def ensure_traits(self, *, component, traits, project=None, namespace=None) -> list[str]:
        """Patch the component's traits list with the ones it lacks, keeping every existing trait."""
        from ..ops.alert_rules import missing

        scope = self._scope(component, project, namespace)
        comp = self._call(("get_component",), scope) or {}
        have = list(_get(comp, "spec.traits", "traits") or [])
        add = missing(have, traits)
        if add:
            self._call(("patch_component",), {_NS: scope[_NS], _COMPONENT: scope[_COMPONENT],
                                              ("traits",): have + add})
        return [t["instanceName"] for t in add]

    def set_parameters(self, *, component, parameters, project=None, namespace=None) -> str:
        """patch_component replaces the whole parameters object, so read it and merge first."""
        scope = self._scope(component, project, namespace)
        comp = self._call(("get_component",), scope) or {}
        have = dict(_get(comp, "spec.parameters", "parameters") or {})
        merged = {**have, **parameters}
        if merged == have:
            return "unchanged"
        self._call(("patch_component",), {_NS: scope[_NS], _COMPONENT: scope[_COMPONENT], ("parameters",): merged})
        return "updated"

    def _latest_release(self, component, project, namespace) -> str:
        comp = self._call(("get_component",), self._scope(component, project, namespace))
        latest = _get(comp, "status.latestRelease.name", "latestRelease.name", "latest_release")
        if latest:
            return str(latest)
        res = self._call(("create_component_release",), self._scope(component, project, namespace))
        name = _get(res, "name", "metadata.name")
        if not name:
            raise McpError(f"openchoreo: {self.name(component)} has no release to deploy")
        return str(name)

    def release_image(self, *, component, project=None, namespace=None, release: str = "") -> dict:
        """A release of the component (its latest unless named) and the image it runs, pinned by
        digest: what a lite VM deploys (lite.builds.OpenChoreoBuilds, lite.golive). {"release", "image"}."""
        scope = self._scope(component, project, namespace)
        if not release:
            comp = self._call(("get_component",), scope) or {}
            release = str(_get(comp, "status.latestRelease.name", "latestRelease.name", "latest_release") or "")
        if not release:
            raise McpError(f"openchoreo: {self.name(component)} has no release yet")
        res = self._call(("get_component_release", "get_release"), {**scope, _RELEASE: release})
        image = _digest_in(res)
        if not image:
            raise McpError(f"openchoreo: release {release} names no image pinned by digest")
        return {"release": release, "image": image}

    def promote(self, *, component, env, actor, actor_type, project=None, namespace=None,
                pipeline=PIPELINE) -> dict:
        check_promotion(env, actor_type, pipeline)
        bindings = {self._env_of(b): b for b in self._bindings(component, project, namespace)}
        idx = pipeline.index(env)
        if idx == 0:
            release = self._latest_release(component, project, namespace)
        else:
            prev = bindings.get(pipeline[idx - 1])
            release = self._release_of(prev) if prev else ""
            if not release:
                raise ValueError(f"{component}: nothing is deployed to {pipeline[idx - 1]} to promote")
        scope = self._scope(component, project, namespace)
        existing = bindings.get(env)
        if existing is None:
            self._call(("create_release_binding",), {**scope, _ENV: env, _RELEASE: release})
        elif self._release_of(existing) != release:
            self._call(("update_release_binding",), {
                **scope, _ENV: env, ("binding", "release_binding", "name", "binding_name"): _get(existing, "name", "metadata.name"),
                _RELEASE: release, ("release_state", "state"): "Active"})
        with self._lock:
            cur = self._requested.get(component)
            if cur is None or (cur in pipeline and pipeline.index(cur) < idx):
                self._requested[component] = env
        return {"component": component, "env": env, "release": release, "actor": actor, "actor_type": actor_type}

    def deployment(self, *, component, env, project=None, namespace=None) -> dict:
        b = next((x for x in self._bindings(component, project, namespace) if self._env_of(x) == env), None)
        if b is None:
            return {"state": "absent"}
        ready = _condition(b, "Ready")
        raw = str(_get(b, "status.status", "status.state", "state") or
                  (b.get("status") if isinstance(b.get("status"), str) else "") or "").lower()
        if ready == "True" or raw in ("ready", "active", "deployed"):
            state = "ready"
        elif raw in ("failed", "error") or _condition(b, "Failed") == "True":
            state = "failed"
        else:
            state = "progressing"
        return {"state": state, "release": self._release_of(b), "url": _get(b, "status.endpoints.0.url") or ""}

    # -- the product's own environments
    def data_plane(self, *, name, namespace=None) -> dict:
        try:
            dp = self._call(("get_data_plane", "get_dataplane"), {**self._ns(namespace),
                                                                   ("name", "data_plane", "dataplane", "data_plane_name"): name})
        except McpError:
            return {"state": "absent", "name": name}
        out = {"state": "ready" if dp else "absent", "name": name}
        spec: dict = dp if isinstance(dp, dict) else {}
        spec = spec["spec"] if isinstance(spec.get("spec"), dict) else spec
        ref = spec.get("observabilityPlaneRef") or spec.get("observability_plane_ref")
        if isinstance(ref, dict):  # only when the record says: absent from an older server's answer
            out["observability"] = str(ref.get("name", ""))
        return out

    def ensure_project(self, *, project, pipeline, namespace=None) -> str:
        scope = {**self._ns(namespace), _PROJECT: project}
        found = self._get_or_find(("get_project",), "list_projects", scope, project, namespace)
        if found:
            return untyped(found) or "exists"
        self._call(("create_project",), {**scope, ("deployment_pipeline", "deploymentPipeline", "pipeline"): pipeline,
                                          # The platform's project type: each environment's namespace in the
                                          # mesh, mTLS STRICT, deny by default (platform/openchoreo/project-type.yaml)
                                          ("type_name",): PROJECT_TYPE, ("type_kind",): "ClusterProjectType"})
        return "created"

    def ensure_environment(self, *, name, data_plane, production, actor, namespace=None, labels=None) -> str:
        if production and not str(actor).startswith("human:"):
            raise PermissionError("Agents cannot create production environments (VX-3)")
        if self._env(name, namespace):
            return "exists"
        self._call(("create_environment",), {
            **self._ns(namespace), ("name", "environment_name", "environmentName"): name,
            ("display_name", "displayName"): name.capitalize(),
            ("data_plane_ref", "dataPlaneRef", "data_plane", "dataPlane"): data_plane,
            ("is_production", "isProduction", "production"): bool(production),
            ("labels",): {"valxel.io/created-by": str(actor).replace(":", "-")[:63], **(labels or {})}})
        return "created"

    def ensure_pipeline(self, *, name, stages, namespace=None) -> str:
        scope = {**self._ns(namespace), ("name", "pipeline", "deployment_pipeline", "pipeline_name"): name}
        try:
            if self._call(("get_deployment_pipeline",), scope):
                return "exists"
        except McpError:
            pass
        paths = [{"sourceEnvironmentRef": a, "targetEnvironmentRefs": [{"name": b}]} for a, b in zip(stages, stages[1:])]
        self._call(("create_deployment_pipeline",), {**scope, ("promotion_paths", "promotionPaths", "paths"): paths})
        return "created"

    def configure_binding(self, *, component, env, configs, traits, project=None, namespace=None) -> dict:
        scope = self._scope(component, project, namespace)
        b = next((x for x in self._bindings(component, project, namespace) if self._env_of(x) == env), None)
        if b is None:
            raise ValueError(f"{component}: not bound in {env}")
        self._call(("update_release_binding",), {
            **scope, _ENV: env, ("binding", "release_binding", "name", "binding_name"): _get(b, "name", "metadata.name"),
            ("component_type_environment_configs", "componentTypeEnvironmentConfigs"): configs,
            ("trait_environment_configs", "traitEnvironmentConfigs"): traits})
        return {"component": component, "env": env}

    # -- change-set environments
    def create_environment(self, *, name, like, project=None, namespace=None, labels=None) -> dict:
        """An Environment on the same data plane as `like` (dev), marked as a change set's."""
        ns = self._ns(namespace)
        have = self._env(name, namespace)
        if have:
            return {"name": name, "created": str(_get(have, "metadata.creationTimestamp", "createdAt") or "")}
        base = self._env(like, namespace) or {}
        plane = _get(base, "spec.dataPlaneRef.name", "spec.dataPlaneRef", "dataPlaneRef", "data_plane", "dataPlane")
        self._call(("create_environment",), {
            **ns, ("name", "environment_name", "environmentName"): name,
            ("display_name", "displayName"): f"Change set {name}",
            ("data_plane_ref", "dataPlaneRef", "data_plane", "dataPlane"): plane if isinstance(plane, str) else (plane or {}).get("name", ""),
            ("is_production", "isProduction", "production"): False,
            ("labels",): {"valxel.io/change-set": "true", **(labels or {})}})
        return {"name": name, "created": ""}

    def _env(self, name, namespace) -> dict | None:
        return self._get_or_find(("get_environment",), "list_environments", {**self._ns(namespace), _ENV: name},
                                 name, namespace)

    def _get_or_find(self, get: tuple[str, ...], lister: str, args: dict, name: str, namespace) -> dict | None:
        """One object by name: with its get tool when the server has one, else found in its list
        (OpenChoreo 1.3 has list_projects and list_environments but no get for either). Not found,
        or the server refusing the lookup: None."""
        names = set(self.server.tool_names())
        try:
            if names & set(get):
                return self._call(get, args) or None
            if lister in names:
                return next((x for x in _list(self._call((lister,), self._ns(namespace)))
                             if _get(x, "name", "metadata.name") == name), None)
        except McpError:
            return None
        return None

    def delete_environment(self, *, name, project=None, namespace=None) -> None:
        self._call(("delete_environment",), {**self._ns(namespace), _ENV: name})

    def list_environments(self, *, namespace=None) -> list[dict]:
        out = []
        for e in _list(self._call(("list_environments",), self._ns(namespace))):
            out.append({"name": str(_get(e, "name", "metadata.name") or ""),
                        "created": str(_get(e, "metadata.creationTimestamp", "createdAt", "created") or ""),
                        "labels": dict(_get(e, "metadata.labels", "labels") or {})})
        return out

    def bind_latest(self, *, component, env, actor, project=None, namespace=None) -> dict:
        """Bind the component's newest release (the build of the change set's head) to `env`,
        outside the deployment pipeline: a change-set environment is never promoted from."""
        if env in PIPELINE:
            raise ValueError(f"{env} is a pipeline environment: promote to it instead")
        release = self._latest_release(component, project, namespace)
        scope = self._scope(component, project, namespace)
        existing = next((b for b in self._bindings(component, project, namespace) if self._env_of(b) == env), None)
        if existing is None:
            self._call(("create_release_binding",), {**scope, _ENV: env, _RELEASE: release})
        elif self._release_of(existing) != release:
            self._call(("update_release_binding",), {
                **scope, _ENV: env, ("binding", "release_binding", "name", "binding_name"): _get(existing, "name", "metadata.name"),
                _RELEASE: release, ("release_state", "state"): "Active"})
        return {"component": component, "env": env, "release": release, "actor": actor, "actor_type": "agent"}

    def unbind(self, *, component, env, project=None, namespace=None) -> None:
        b = next((x for x in self._bindings(component, project, namespace) if self._env_of(x) == env), None)
        if b is not None:
            self._call(("delete_release_binding",), {**self._scope(component, project, namespace), _ENV: env,
                                                     ("binding", "release_binding", "name", "binding_name"): _get(b, "name", "metadata.name")})

    def environment(self, component: str) -> str | None:
        with self._lock:
            return self._requested.get(component)

    # -- the observer that answers for an environment
    OBSERVER_URL_TTL = 600.0  # seconds; a plane's observer moves only when the plane is rebuilt

    def observer_url(self, *, env: str, namespace: str | None = None) -> str:
        """The MCP endpoint of the environment's observer, found as OpenChoreo's own clients find it
        (occ's resolveObserverURL): environment -> dataPlaneRef -> the data plane's
        observabilityPlaneRef -> its observerURL. '' when any link is missing or the control plane
        won't say; kept for OBSERVER_URL_TTL either way."""
        key = (namespace or self.default_namespace, env)
        cached = self._observer_urls.get(key)
        if cached and cached[1] > self._clock():
            return cached[0]
        url = ""
        try:
            url = self._resolve_observer_url(env, namespace)
        except McpError:
            log.info("%s: couldn't find its observer", env, exc_info=True)
        self._observer_urls[key] = (url, self._clock() + self.OBSERVER_URL_TTL)
        return url

    def _resolve_observer_url(self, env: str, namespace: str | None) -> str:
        rec = self._env(env, namespace) or {}
        dp_ref = _get(rec, "dataPlaneRef", "spec.dataPlaneRef") or {}
        if not isinstance(dp_ref, dict) or not dp_ref.get("name"):
            return ""
        dp = self._call(("get_dataplane", "get_data_plane"), self._plane_args(dp_ref, namespace)) or {}
        op_ref = _get(dp, "spec.observabilityPlaneRef", "observabilityPlaneRef") or {}
        if not isinstance(op_ref, dict) or not op_ref.get("name"):
            return ""
        op = self._call(("get_observability_plane",), self._plane_args(op_ref, namespace)) or {}
        base = str(_get(op, "observerURL", "spec.observerURL") or "").rstrip("/")
        return f"{base}/mcp" if base else ""  # the observer serves MCP at /mcp beside its REST API

    def _plane_args(self, ref: dict, namespace: str | None) -> dict:
        cluster = str(ref.get("kind") or "").startswith("Cluster")
        return {("scope",): "cluster" if cluster else "namespace", ("name",): ref["name"],
                **({} if cluster else {("namespace_name", "namespace"): namespace or self.default_namespace})}

    def _observer_for(self, env: str | None, namespace: str | None) -> McpTools | None:
        if self._observers is None or not env:
            return self.observer
        url = self.observer_url(env=env, namespace=namespace)
        if not url:
            return self.observer
        with self._lock:
            if url not in self._observer_clients:
                self._observer_clients[url] = self._observers(url)
            return self._observer_clients[url]

    # -- operations
    def observe(self, *, component, env, project=None, namespace=None, minutes=60, search="", until=None) -> dict:
        """Recent logs and metrics from OpenChoreo's observability plane: its own MCP server in 1.3
        (openchoreo-observer), else tools on the main one. Neither: available=False, and triage works
        from the alerts alone. `search`: only log lines with it (a trace id, say)."""
        observer = self._observer_for(env, namespace)
        if observer is not None:
            return self._observe_observer(observer, component=component, env=env, project=project, namespace=namespace,
                                          minutes=minutes, search=search, until=until)
        scope = {**self._scope(component, project, namespace), _ENV: env,
                 ("since_minutes", "minutes", "duration_minutes", "window_minutes"): minutes,
                 **({("search_phrase", "search", "query"): search} if search else {})}
        out: dict = {"available": False, "logs": [], "metrics": {}}
        try:
            res = self._call(("get_component_logs", "query_component_logs", "get_logs"),
                             {**scope, ("limit", "max_lines"): 200})
            lines = _list(res) if not isinstance(res, str) else [{"log": x} for x in res.splitlines()]
            out["logs"] = [str(_get(x, "log", "message", "line") or x)[:500] for x in lines][:200]
            out["available"] = True
        except McpError:
            pass
        try:
            res = self._call(("get_component_metrics", "query_component_metrics", "get_metrics"), scope)
            out["metrics"] = res if isinstance(res, dict) else {"raw": str(res)[:2000]}
            out["available"] = True
        except McpError:
            pass
        return out

    def _observe_observer(self, observer: McpTools, *, component, env, project, namespace, minutes, search="",
                          until: datetime | None = None) -> dict:
        """OpenChoreo 1.3's observer: query_component_logs, query_resource_metrics and
        query_http_metrics, each over [until - minutes, until] (until: now by default)."""
        end = until or datetime.now(UTC)
        start = end - timedelta(minutes=minutes)
        base = {"namespace": namespace or self.default_namespace, "project": project or "", "component": component,
                "environment": env, "start_time": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "end_time": end.strftime("%Y-%m-%dT%H:%M:%SZ")}
        base = {k: v for k, v in base.items() if v}
        out: dict = {"available": False, "logs": [], "metrics": {}}
        try:
            res = observer.call("query_component_logs", {**base, "limit": 200, "sort_order": "desc",
                                                              **({"search_phrase": search} if search else {})})
            entries = (res or {}).get("logs") if isinstance(res, dict) else _list(res)
            out["logs"] = [(f"{e.get('timestamp', '')} {e.get('level', '')} {e.get('log', '')}".strip()
                            if isinstance(e, dict) else str(e))[:500] for e in entries or []][:200]
            out["available"] = True
        except McpError:
            log.info("%s: no logs from the observer", component, exc_info=True)
        for tool, key in (("query_resource_metrics", "resources"), ("query_http_metrics", "http")):
            try:
                res = observer.call(tool, {**base, "step": "5m"})
                if isinstance(res, dict):
                    out["metrics"][key] = {name: series[-12:] for name, series in res.items()
                                           if isinstance(series, list)}  # the last hour at 5-minute steps
                    out["available"] = True
            except McpError:
                log.info("%s: no %s metrics from the observer", component, key, exc_info=True)
        return out

    def http_history(self, *, component, env, project=None, namespace=None, days=28) -> dict:
        """The observer's query_http_metrics over `days`, at hourly steps, every point kept (observe()
        keeps only the last hour). For tuning a component's targets; available=False without an observer."""
        observer = self._observer_for(env, namespace)
        if observer is None:
            return {"available": False, "series": {}}
        end = datetime.now(UTC)
        start = end - timedelta(days=days)
        args = {"namespace": namespace or self.default_namespace, "project": project or "", "component": component,
                "environment": env, "start_time": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "end_time": end.strftime("%Y-%m-%dT%H:%M:%SZ"), "step": "1h"}
        try:
            res = observer.call("query_http_metrics", {k: v for k, v in args.items() if v})
        except McpError:
            log.info("%s: no HTTP history from the observer", component, exc_info=True)
            return {"available": False, "series": {}}
        series = {name: v for name, v in (res or {}).items() if isinstance(v, list)} if isinstance(res, dict) else {}
        return {"available": True, "series": series}

    def trace_spans(self, *, trace_id, env, project=None, namespace=None, minutes=360) -> dict:
        """The observer's query_trace_spans: every span of one request's trace in the window."""
        observer = self._observer_for(env, namespace)
        if observer is None:
            return {"available": False, "spans": []}
        end = datetime.now(UTC)
        start = end - timedelta(minutes=minutes)
        args = {"trace_id": trace_id, "namespace": namespace or self.default_namespace, "project": project or "",
                "environment": env, "start_time": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "end_time": end.strftime("%Y-%m-%dT%H:%M:%SZ"), "limit": 200, "sort_order": "asc"}
        try:
            res = observer.call("query_trace_spans", {k: v for k, v in args.items() if v != ""})
        except McpError:
            log.info("%s: no spans from the observer", trace_id, exc_info=True)
            return {"available": False, "spans": []}
        raw = (res or {}).get("spans") if isinstance(res, dict) else _list(res)
        spans = []
        for x in raw or []:
            if not isinstance(x, dict):
                continue
            raw_status = x.get("status")
            status: dict = raw_status if isinstance(raw_status, dict) else {}
            spans.append({"span_id": str(x.get("spanId") or ""), "name": str(x.get("spanName") or "")[:200],
                          "kind": str(x.get("spanKind") or ""), "parent": str(x.get("parentSpanId") or ""),
                          "start": str(x.get("startTime") or ""), "end": str(x.get("endTime") or ""),
                          "duration_ms": round(int(x.get("durationNs") or 0) / 1e6, 1),
                          "status": str(status.get("code") or "unset").lower(),
                          "message": str(status.get("message") or "")[:300]})
        return {"available": True, "spans": spans}

    def span_details(self, *, trace_id, span_id, env=None, namespace=None) -> dict:
        """The observer's get_span_details: a span's attributes and its resource attributes, from the
        observer that answers for `env` (the one its spans came from)."""
        observer = self._observer_for(env, namespace)
        if observer is None:
            return {}
        try:
            res = observer.call("get_span_details", {"trace_id": trace_id, "span_id": span_id})
        except McpError:
            return {}
        res = res if isinstance(res, dict) else {}
        return {"attributes": dict(res.get("attributes") or {}), "resource": dict(res.get("resourceAttributes") or {})}

    def rollback(self, *, component, env, actor, actor_type, project=None, namespace=None) -> dict:
        """Point the environment's release binding at the release before the current one."""
        if actor_type not in ROLLBACK_ACTORS:
            raise PermissionError("Only a person, or the tool under the remediation policy, can roll back production (VX-3)")
        scope = self._scope(component, project, namespace)
        binding = next((b for b in self._bindings(component, project, namespace) if self._env_of(b) == env), None)
        if binding is None:
            raise ValueError(f"{component} has nothing deployed to {env}")
        current = self._release_of(binding)
        names = [str(_get(r, "name", "metadata.name")) for r in _list(self._call(("list_component_releases",), scope))]
        if current not in names or names.index(current) == 0:
            raise ValueError(f"{component}: no release before {current or 'the current one'} to roll back to")
        previous = names[names.index(current) - 1]
        self._call(("update_release_binding",), {
            **scope, _ENV: env, ("binding", "release_binding", "name", "binding_name"): _get(binding, "name", "metadata.name"),
            _RELEASE: previous, ("release_state", "state"): "Active"})
        return {"component": component, "env": env, "from": current, "to": previous, "actor": actor}

    def _console(self, project, component, namespace) -> str:
        if not self.console_url:
            return ""
        return (f"{self.console_url}/catalog/{namespace or self.default_namespace}/component/"
                f"{self.name(component)}")

    # -- managed services (VX-19): OpenChoreo's MCP tools list_resources, get_resource,
    # create_resource, update_resource and *_resource_release_binding(s). Resources are
    # namespace-scoped and owned by a project; a binding pins a release to one environment.
    def _ns(self, namespace) -> dict:
        return {_NS: namespace or self.default_namespace}

    def list_resources(self, *, project, namespace=None) -> list[dict]:
        res = self._call(("list_resources",), {**self._ns(namespace), _PROJECT: project})
        return [{"name": str(_get(r, "name", "metadata.name") or ""),
                 "type": str(_get(r, "spec.type.name", "type.name", "type") or ""),
                 "parameters": dict(_get(r, "spec.parameters", "parameters") or {})} for r in _list(res)]

    def _resource(self, name, namespace) -> dict | None:
        try:
            res = self._call(("get_resource",), {**self._ns(namespace), ("name", "resource_name"): name})
        except McpError:
            return None
        return res if isinstance(res, dict) and res else None

    @staticmethod
    def _latest(res) -> str:
        return str(_get(res, "status.latestRelease.name", "latestRelease.name") or "") if isinstance(res, dict) else ""

    def apply_resource(self, *, name, type, parameters, project, namespace=None) -> dict:
        prior = self._resource(name, namespace)
        if prior:
            was = str(_get(prior, "spec.type.name", "type.name") or "")
            if was and was != type:
                raise ValueError(f"{name} is a {was}; the pipeline never replaces a resource")
            if dict(_get(prior, "spec.parameters", "parameters") or {}) == parameters:
                return {"name": name, "release": self._latest(prior), "change": "unchanged"}
            res = self._call(("update_resource",), {**self._ns(namespace), ("name",): name,
                                                    ("parameters",): parameters})
            return {"name": name, "release": self._latest(res), "change": "updated"}
        res = self._call(("create_resource",), {
            **self._ns(namespace), _PROJECT: project, ("name",): name, ("type_name", "type"): type,
            ("type_kind",): "ClusterResourceType", ("parameters",): parameters})
        return {"name": name, "release": self._latest(res), "change": "created"}

    def _resource_bindings(self, name, namespace) -> list[dict]:
        """The resource's bindings in full. OpenChoreo 1.3 lists a summary (no conditions, no
        outputs), so each is read again with get_resource_release_binding where the server has it."""
        found = _list(self._call(("list_resource_release_bindings",),
                                 {**self._ns(namespace), ("resource_name", "name"): name}))
        if "get_resource_release_binding" not in set(self.server.tool_names()):
            return found
        return [self._binding_detail(b, namespace) for b in found]

    def _binding_detail(self, summary: dict, namespace) -> dict:
        if _get(summary, "status.conditions", "conditions") is not None:
            return summary
        try:
            return self._call(("get_resource_release_binding",), {
                **self._ns(namespace), ("name", "binding_name"): _get(summary, "name", "metadata.name")}) or summary
        except McpError:
            return summary  # the summary will do

    def bind_resource(self, *, name, env, size, actor, actor_type, project, namespace=None, pipeline=PIPELINE,
                      retain=False, configs=None) -> dict:
        check_promotion(env, actor_type, pipeline)
        bindings = self._resource_bindings(name, namespace)
        existing = next((b for b in bindings if self._env_of(b) == env), None)
        idx = pipeline.index(env)
        if idx == 0:
            release = self._latest(self._resource(name, namespace))
        else:
            prev = next((b for b in bindings if self._env_of(b) == pipeline[idx - 1]), None)
            release = str(_get(prev, "spec.resourceRelease", "resourceRelease", "resource_release") or "") if prev else ""
        if not release:
            raise ValueError(f"{name}: no release to bind to {env}")
        common = {**self._ns(namespace), ("resource_release",): release,
                  ("resource_type_environment_configs",): {**(configs or {}), "size": size},
                  ("retain_policy",): "Retain" if retain else "Delete"}
        if existing:
            self._call(("update_resource_release_binding",),
                       {**common, ("name",): str(_get(existing, "name", "metadata.name"))})
        else:
            self._call(("create_resource_release_binding",), {
                **common, ("name",): f"{name}-{env}", ("project_name",): project, ("resource_name",): name,
                ("environment",): env})
        return {"name": name, "env": env, "size": size, "release": release, "actor": actor, "actor_type": actor_type}

    @staticmethod
    def _state_of(b: dict) -> str:
        ready = _condition(b, "Ready")
        if ready == "True":
            return "ready"
        failed = any(isinstance(c, dict) and c.get("status") == "False" and "fail" in str(c.get("reason", "")).lower()
                     for c in _get(b, "status.conditions") or [])
        return "failed" if failed else "progressing"

    def component_bindings(self, *, component, project=None, namespace=None) -> list[dict]:
        return [{"env": self._env_of(b), "release": self._release_of(b), "state": self._state_of(b),
                 "binding": str(_get(b, "name", "metadata.name") or "")}
                for b in self._bindings(component, project, namespace)]

    def resource_bindings_of(self, *, name, project, namespace=None) -> list[dict]:
        out = []
        for b in self._resource_bindings(name, namespace):
            outputs = []
            for o in _get(b, "status.outputs", "outputs") or []:
                if not isinstance(o, dict) or not o.get("name"):
                    continue
                if o.get("value") not in (None, ""):
                    outputs.append({"name": o["name"], "value": str(o["value"])})
                else:  # a secret or config map stays on the data plane: only where it is
                    ref = o.get("secretKeyRef") or o.get("configMapKeyRef") or {}
                    outputs.append({"name": o["name"], "secret": {"name": str(ref.get("name", "")),
                                                                  "key": str(ref.get("key", ""))}})
            out.append({"env": self._env_of(b), "release": str(_get(b, "spec.resourceRelease", "resourceRelease") or ""),
                        "state": self._state_of(b), "binding": str(_get(b, "name", "metadata.name") or ""),
                        "size": str(_get(b, "spec.resourceTypeEnvironmentConfigs.size",
                                            "resourceTypeEnvironmentConfigs.size") or ""), "outputs": outputs})
        return out

    def resource_status(self, *, name, env, project, namespace=None) -> dict:
        b = next((x for x in self._resource_bindings(name, namespace) if self._env_of(x) == env), None)
        if b is None:
            return {"state": "absent", "message": ""}
        if _condition(b, "Ready") == "True":
            return {"state": "ready", "message": ""}
        failed = [c for c in _get(b, "status.conditions") or [] if isinstance(c, dict) and c.get("status") == "False"
                  and "fail" in str(c.get("reason", "")).lower()]
        if failed:
            return {"state": "failed", "message": str(failed[0].get("message", ""))}
        return {"state": "progressing", "message": str(_get(b, "status.message") or "")}
