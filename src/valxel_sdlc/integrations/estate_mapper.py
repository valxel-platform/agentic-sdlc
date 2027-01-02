"""Estate Mapper (valxel-adoption/estate-mapper): the service that reads existing code and drafts an estate's
domains, catalogs, levels and plans. The tool drives it (ADR 0016): a person approves which repos it
reads, the tool mints a read-only token per org for the job, and the tool writes what comes back
to Git. Estate Mapper writes nothing to GitHub.

With VALXEL_ESTATE_MAPPER_URL set, every call carries a token the tool signs for it (signing.py), good for
four minutes, one workspace and one scope. A token only works while Estate Mapper holds the grant it names:

    a job's grant   the repos a person approved, for starting that job only. `start` writes it and returns
                    its `grant_id`; `withdraw` takes it back, and the job stops at its next check.
    a read grant    the tool's own reading of a workspace's map and jobs, one per workspace per hour.

Nothing signed here is given to an agent session. In stub mode a small in-process stand-in answers instead.

In the tool's cluster Estate Mapper is stateless (its store is Postgres) and runs no pods until it's needed
(the chart's estateMapper section, VALXEL_ESTATE_MAPPER_DEPLOYMENT). Before calling it the tool starts one pod
and waits for it; each mapping it starts adds a pod, up to VALXEL_ESTATE_MAPPER_MAX_PODS; and once no
mapping has been running for VALXEL_ESTATE_MAPPER_IDLE_S, the watcher scales it back to none
(`EstateMapperScale.idle`). The tool may change only the Deployment's pod count (the chart's Role on
deployments/scale), never what runs in it.
"""

from __future__ import annotations

import os
import re
import time
import uuid
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

import httpx

from .. import telemetry
from ..signing import Signer, jwt_rs256

URL_ENV, ISSUER_ENV, ENVIRONMENT_ENV = (
    "VALXEL_ESTATE_MAPPER_URL", "VALXEL_ESTATE_MAPPER_ISSUER", "VALXEL_ESTATE_MAPPER_ENVIRONMENT")
CLIENT_ID = "valxel-sdlc"  # Estate Mapper's VALXEL_ESTATE_MAPPER_TOOL_CLIENT_ID: the one client that writes grants
PUBLISHER_ID = "valxel-obs"  # the observability MCP's runtime publisher (estate_publisher.py)
TOKEN_S = 240  # Estate Mapper refuses a token that lasts more than 300
PUBLISH_GRANT_S = 600  # one publish, with the wait for its turn and the rejoin
JOB_GRANT_S = 12 * 3600  # the longest a job may run; it's withdrawn when the job ends
SCALE_ENV, MAX_ENV, IDLE_ENV = (
    "VALXEL_ESTATE_MAPPER_DEPLOYMENT", "VALXEL_ESTATE_MAPPER_MAX_PODS", "VALXEL_ESTATE_MAPPER_IDLE_S")


class EstateMapperError(RuntimeError):
    """Estate Mapper refused or couldn't be reached."""


class JobUnconfirmed(EstateMapperError):
    """A job may be running: neither its start nor the withdrawal of its grant was confirmed."""

    def __init__(self, reason: str, grant_id: str) -> None:
        super().__init__(reason)
        self.grant_id = grant_id


class EstateMapperScale:
    """Estate Mapper's pod count, through the cluster's API: `namespace/deployment`, its scale subresource only."""

    def __init__(self, ref: str, max_pods: int = 4, idle_s: float = 900.0, *, kube: Any = None) -> None:
        self.ns, _, self.name = ref.partition("/")
        if not (self.ns and self.name):
            raise EstateMapperError(f"{SCALE_ENV} must be <namespace>/<deployment>: {ref!r}")
        self.max_pods, self.idle_s = max(1, max_pods), idle_s
        if kube is None:
            from ..dataplanes import KubernetesJobs

            kube = KubernetesJobs({"namespace": self.ns})
        self.kube = kube
        self.last_used = time.monotonic()

    def _path(self) -> str:
        return f"/apis/apps/v1/namespaces/{self.ns}/deployments/{self.name}/scale"

    def pods(self) -> int:
        got = self.kube._call("GET", self._path()) or {}
        return int((got.get("spec") or {}).get("replicas") or 0)

    def set(self, n: int) -> int:
        n = max(0, min(n, self.max_pods))
        if n != self.pods():
            self.kube._call("PATCH", self._path(), {"spec": {"replicas": n}})
        return n

    def at_least(self, n: int) -> int:
        """Never fewer pods than now: a pod taken away mid-job would interrupt it."""
        return self.set(max(self.pods(), n))

    def idle(self, running: int) -> int:
        """The watcher's tick: none once nothing has run for idle_s, else unchanged. Another process may have
        started the pods, so the time counts from when this one last saw none."""
        if running or self.pods() == 0:
            self.last_used = time.monotonic()
            return self.pods()
        if time.monotonic() - self.last_used >= self.idle_s:
            return self.set(0)
        return self.pods()


class EstateMapperClient:
    def __init__(self, url: str, signer: Signer, *, issuer: str, environment: str, timeout: float = 30.0,
                 transport: Any = None, scale: EstateMapperScale | None = None, ready_s: float = 180.0) -> None:
        at = urlsplit(url)
        if at.scheme != "https" and (at.scheme, at.hostname) not in {
                ("http", h) for h in ("localhost", "127.0.0.1", "estate-mapper")}:
            raise EstateMapperError(f"{URL_ENV} must be https (or a local or in-cluster address): {url!r}")
        self.url, self.timeout, self.transport = url.rstrip("/"), timeout, transport
        self._signer, self._issuer, self._audience = signer, issuer, f"urn:valxel:estate-mapper:{environment}"
        self._tokens: dict[tuple[str, str, str], tuple[str, float]] = {}  # (workspace, scope, grant) -> token, until
        self._read: dict[str, str] = {}  # workspace -> the read grant this process knows is there
        self.scale, self.ready_s = scale, ready_s
        self._up_until = 0.0

    def _up(self) -> None:
        """At least one pod, answering: started from none when the tool needs Estate Mapper."""
        if self.scale is None or time.monotonic() < self._up_until:
            return
        self.scale.last_used = time.monotonic()
        if self.scale.pods() == 0:
            self.scale.set(1)
        deadline = time.monotonic() + self.ready_s
        while True:
            try:
                with httpx.Client(timeout=5, transport=self.transport) as c:
                    if c.get(self.url + "/healthz").status_code == 200:
                        self._up_until = time.monotonic() + 60
                        return
            except httpx.HTTPError:
                pass
            if time.monotonic() > deadline:
                raise EstateMapperError(f"Estate Mapper didn't start within {self.ready_s:.0f}s")
            time.sleep(2)

    def _token(self, workspace: str, scope: str, grant_id: str) -> str:
        key, now = (workspace, scope, grant_id), int(time.time())
        token, until = self._tokens.get(key, ("", 0.0))
        if until - now < 60:
            until = now + TOKEN_S
            token = self._signed(CLIENT_ID, CLIENT_ID, workspace, scope, grant_id, now, until)
            self._tokens = {k: v for k, v in self._tokens.items() if v[1] > now} | {key: (token, until)}
        return token

    def _signed(self, client: str, sub: str, workspace: str, scope: str, grant_id: str, now: int, until: int) -> str:
        return jwt_rs256({"iss": self._issuer, "aud": self._audience, "sub": sub, "client_id": client,
                          "workspace": workspace, "grant_id": grant_id, "scope": scope, "iat": now, "exp": until},
                         self._signer)

    def _grant(self, workspace: str, grant_id: str, scopes: list[str], expires: int, repos: list[str],
               client: str = CLIENT_ID, sub: str = CLIENT_ID) -> None:
        self._call("PUT", f"/v1/grants/{grant_id}", workspace, "grants.manage", grant_id, json={
            "client_id": client, "sub": sub, "expires": expires, "scopes": scopes, "repos": repos})

    def publisher_token(self, workspace: str, publisher: str) -> str:
        """A token and its grant for `publisher` to send `workspace`'s runtime facts once, straight to Estate
        Mapper: it reads nothing and starts nothing. Estate Mapper is up when this returns."""
        grant_id = f"publish-{uuid.uuid4().hex}"
        self._grant(workspace, grant_id, ["runtime.publish"], int(time.time()) + PUBLISH_GRANT_S, [],
                    client=PUBLISHER_ID, sub=publisher)
        now = int(time.time())
        return self._signed(PUBLISHER_ID, publisher, workspace, "runtime.publish", grant_id, now, now + TOKEN_S)

    def withdraw(self, workspace: str, grant_id: str) -> None:
        """Take a job's grant back, for good: the job stops at its next check. Safe to repeat."""
        self._call("DELETE", f"/v1/grants/{grant_id}", workspace, "grants.manage", grant_id)

    def _reading(self, workspace: str) -> str:
        """The workspace's read grant for this hour and the next. Every process writes the same one, so a
        second write changes nothing and Estate Mapper keeps at most one an hour."""
        expires = (int(time.time()) // 3600 + 2) * 3600
        grant_id = f"read-{expires}"
        if self._read.get(workspace) != grant_id:
            self._grant(workspace, grant_id, ["estate.read", "jobs.read"], expires, [])
            self._read[workspace] = grant_id
        return grant_id

    def _call(self, method: str, path: str, workspace: str, scope: str = "estate.read", grant_id: str = "",
              **kw) -> Any:
        self._up()
        token = self._token(workspace, scope, grant_id or self._reading(workspace))
        headers = {**kw.pop("headers", {}), "Authorization": f"Bearer {token}"}
        try:
            with httpx.Client(timeout=self.timeout, transport=self.transport) as c:
                r = c.request(method, self.url + path, headers=headers, **kw)
        except httpx.HTTPError as exc:
            raise EstateMapperError(f"Estate Mapper can't be reached: {type(exc).__name__}") from exc
        # A grant written or withdrawn is a 204 and nothing else: a proxy's page or redirect confirms nothing.
        if r.status_code != 204 if scope == "grants.manage" else not r.is_success:
            raise EstateMapperError(f"Estate Mapper answered {r.status_code} to {method} {path}: {r.text[:300]}")
        try:
            return r.json() if r.content else None
        except ValueError as exc:
            raise EstateMapperError(f"Estate Mapper's answer to {method} {path} wasn't JSON") from exc

    def coverage(self, workspace: str) -> dict:
        return self._call("GET", "/v1/estate/coverage", workspace)

    def consumers(self, workspace: str, component: str) -> dict:
        return self._call("GET", "/v1/query/consumers", workspace, params={"of": component})

    def impact(self, workspace: str, component: str) -> dict:
        return self._call("GET", "/v1/query/impact", workspace, params={"of": component, "depth": 2})

    def start(
        self, workspace: str, repos: list[str], credentials: dict[str, str], *, data_class: str = "general"
    ) -> dict:
        """Start a job on `repos`, which a person approved, under a grant for exactly those. An unclear answer
        takes the grant back; if that isn't confirmed either, JobUnconfirmed says which grant to go on withdrawing."""
        urls = [f"https://github.com/{r}.git" for r in repos]
        if self.scale is not None:  # one more mapping running: one more pod, up to the cap
            self._up()
            self.scale.at_least(self.scale.pods() + 1)
        # The job's spans join this trace (Estate Mapper's telemetry.py).
        trace = {"traceparent": tp} if (tp := telemetry.current_traceparent()) else {}
        grant_id = f"job-{uuid.uuid4().hex}"
        self._grant(workspace, grant_id, ["jobs.start"], int(time.time()) + JOB_GRANT_S, urls)
        try:
            job = self._call(
                "POST",
                "/v1/jobs",
                workspace,
                "jobs.start",
                grant_id,
                json={"scope": [{"repo": u} for u in urls], "data_class": data_class, "credentials": credentials},
                headers=trace,
            )
            if not (isinstance(job, dict) and job.get("job_id")):
                raise EstateMapperError("Estate Mapper's answer named no job")
        except EstateMapperError as exc:
            try:
                self.withdraw(workspace, grant_id)  # it may have started: nobody would be waiting for it
            except EstateMapperError:
                raise JobUnconfirmed(str(exc), grant_id) from exc
            raise
        return {**job, "grant_id": grant_id}

    def job(self, workspace: str, job_id: str) -> dict:
        return self._call("GET", f"/v1/jobs/{job_id}", workspace, "jobs.read")

    def draft(self, workspace: str, *, prefix: str = "", overrides: Mapping[str, str] | None = None,
              existing: dict | None = None) -> dict:
        return self._call(
            "POST", "/v1/estate/catalog/draft", workspace,
            json={"prefix": prefix, "overrides": dict(overrides or {}), "existing": existing or {}}
        )

    def plan(self, workspace: str, domain: str, program: str, *, components: dict[str, str], revision: str) -> dict:
        return self._call("POST", "/v1/estate/plan", workspace, json={
            "domain": domain, "program": program, "components": components, "revision": revision,
        })


class StubEstateMapper:
    """Stub mode's Estate Mapper: every job finishes at once, and each repo's org is its domain (the
    workspace's prefix stripped), as Estate Mapper's one-organization-per-domain layout does."""

    def __init__(self) -> None:
        self.jobs: dict[tuple[str, str], dict] = {}
        self.repos: dict[str, list[str]] = {}
        self.credentials: list[dict[str, str]] = []  # what each job was given, for tests
        self.withdrawn: list[tuple[str, str]] = []

    def start(
        self, workspace: str, repos: list[str], credentials: dict[str, str], *, data_class: str = "general"
    ) -> dict:
        jid = uuid.uuid4().hex[:12]
        self.credentials.append(dict(credentials))
        self.repos[workspace] = sorted({*self.repos.get(workspace, []), *repos})
        job = {"job_id": jid, "stage": "done", "repos": dict.fromkeys(repos, "done"), "error": None,
               "grant_id": f"job-{jid}"}
        self.jobs[(workspace, jid)] = job
        return job

    def job(self, workspace: str, job_id: str) -> dict:
        try:
            return self.jobs[(workspace, job_id)]
        except KeyError as exc:
            raise EstateMapperError("Estate Mapper answered 404: no such job") from exc

    def withdraw(self, workspace: str, grant_id: str) -> None:
        self.withdrawn.append((workspace, grant_id))

    def draft(self, workspace: str, *, prefix: str = "", overrides: Mapping[str, str] | None = None,
              existing: dict | None = None) -> dict:
        domains: dict[str, dict] = {}
        for repo in self.repos.get(workspace, []):
            org = repo.split("/", 1)[0]
            did = (overrides or {}).get(repo) or _domain(org, prefix)
            d = domains.setdefault(
                did,
                {
                    "id": did,
                    "org": org,
                    "level": "L0",
                    "record_supports": "L1",
                    "repos": [],
                    "components": [],
                    "depends_on": {},
                    "used_by": {},
                },
            )
            d["repos"].append({"repo": repo, "commit": "0" * 40})
            d["components"].append(repo)
        catalogs: dict[str, dict] = {
            did: {"domain": did, "components": [{"id": c, "status": "draft"} for c in d["components"]]}
            for did, d in domains.items()
        }
        for did, cat in catalogs.items():
            old = (existing or {}).get(did, {})
            kept = {item["id"]: item for item in old.get("components", [])}
            cat["components"] = [kept.get(item["id"], item) for item in cat["components"]]
            if "capabilities" in old:
                cat["capabilities"] = old["capabilities"]
        return {"domains": domains, "catalogs": catalogs}

    def plan(self, workspace: str, domain: str, program: str, *, components: dict[str, str], revision: str) -> dict:
        scope = {"components": sorted(c for c, owner in components.items() if owner == domain)}
        return {
            "brief": {"program": program, "domain": domain, "path": "rebuild", "mapping_revision": revision},
            "packages": [
                {"id": f"{domain}-01-skeleton", "status": "released", "scope": scope,
                 "capabilities": [f"{domain}#skeleton"], "depends_on": []},
                {
                    "id": f"{domain}-02-core", "status": "released", "scope": scope,
                    "capabilities": [f"{domain}#core"],
                    "depends_on": [f"{domain}-01-skeleton"],
                },
                {"id": f"{domain}-03-later", "capabilities": [f"{domain}#later"], "status": "outline"},
            ],
        }


def _domain(org: str, prefix: str) -> str:
    did = org[len(prefix) :] if prefix and org.startswith(prefix) else org
    return re.sub(r"[^a-z0-9-]+", "-", did.lower()).strip("-")[:40] or "unassigned"


def estate_mapper_client(env: Mapping[str, str] | None = None, *, stub: bool = False):
    """The configured Estate Mapper, the stub in stub mode, or None (adoption isn't set up here)."""
    from ..signing import estate_mapper_signer

    env = env if env is not None else os.environ
    if env.get(URL_ENV):
        if missing := [k for k in (ISSUER_ENV, ENVIRONMENT_ENV) if not env.get(k)]:
            raise EstateMapperError(f"{URL_ENV} is set but {' and '.join(missing)} isn't")
        scale = None
        if env.get(SCALE_ENV):
            scale = EstateMapperScale(env[SCALE_ENV], int(env.get(MAX_ENV) or 4), float(env.get(IDLE_ENV) or 900))
        return EstateMapperClient(env[URL_ENV], estate_mapper_signer(env), issuer=env[ISSUER_ENV],
                                  environment=env[ENVIRONMENT_ENV], scale=scale)
    return StubEstateMapper() if stub else None
