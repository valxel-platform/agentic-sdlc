"""Recover (valxel-adoption/recover): the service that reads existing code and drafts an estate's
domains, catalogs, levels and plans. The tool drives it (ADR 0016): a person approves which repos it
reads, the tool mints a read-only token per org for the job, and the tool writes what comes back
to Git. Recover writes nothing to GitHub.

With VALXEL_RECOVER_URL set, the tool calls it with its own key (VALXEL_RECOVER_API_KEY, from the
secret store, never given to an agent session), naming the workspace on every request
(X-Valxel-Workspace): Recover keeps one store per workspace. In stub mode a small in-process
stand-in answers instead.
"""

from __future__ import annotations

import os
import re
import uuid
from collections.abc import Mapping
from typing import Any

import httpx

URL_ENV, KEY_ENV = "VALXEL_RECOVER_URL", "VALXEL_RECOVER_API_KEY"


class RecoverError(RuntimeError):
    """Recover refused or couldn't be reached."""


class RecoverClient:
    def __init__(self, url: str, key: str, *, timeout: float = 30.0, transport: Any = None) -> None:
        if not url.startswith(("https://", "http://localhost", "http://127.0.0.1", "http://recover")):
            raise RecoverError(f"{URL_ENV} must be https (or a local or in-cluster address): {url!r}")
        self.url, self._key, self.timeout, self.transport = url.rstrip("/"), key, timeout, transport

    def _call(self, method: str, path: str, workspace: str, **kw) -> Any:
        headers = {"Authorization": f"Bearer {self._key}", "X-Valxel-Workspace": workspace}
        try:
            with httpx.Client(timeout=self.timeout, transport=self.transport) as c:
                r = c.request(method, self.url + path, headers=headers, **kw)
        except httpx.HTTPError as exc:
            raise RecoverError(f"Recover can't be reached: {type(exc).__name__}") from exc
        if r.status_code >= 400:
            raise RecoverError(f"Recover answered {r.status_code} to {method} {path}: {r.text[:300]}")
        return r.json() if r.content else None

    def start(
        self, workspace: str, repos: list[str], credentials: dict[str, str], *, data_class: str = "general"
    ) -> dict:
        scope = [{"repo": f"https://github.com/{r}.git"} for r in repos]
        return self._call(
            "POST", "/v1/jobs", workspace, json={"scope": scope, "data_class": data_class, "credentials": credentials}
        )

    def job(self, workspace: str, job_id: str) -> dict:
        return self._call("GET", f"/v1/jobs/{job_id}", workspace)

    def draft(self, workspace: str, *, prefix: str = "", overrides: Mapping[str, str] | None = None) -> dict:
        return self._call(
            "POST", "/v1/estate/catalog/draft", workspace, json={"prefix": prefix, "overrides": dict(overrides or {})}
        )

    def plan(self, workspace: str, domain: str, program: str) -> dict:
        return self._call("GET", "/v1/estate/plan", workspace, params={"domain": domain, "program": program})


class StubRecover:
    """Stub mode's Recover: every job finishes at once, and each repo's org is its domain (the
    workspace's prefix stripped), as Recover's one-organization-per-domain layout does."""

    def __init__(self) -> None:
        self.jobs: dict[tuple[str, str], dict] = {}
        self.repos: dict[str, list[str]] = {}
        self.credentials: list[dict[str, str]] = []  # what each job was given, for tests

    def start(
        self, workspace: str, repos: list[str], credentials: dict[str, str], *, data_class: str = "general"
    ) -> dict:
        jid = uuid.uuid4().hex[:12]
        self.credentials.append(dict(credentials))
        self.repos[workspace] = sorted({*self.repos.get(workspace, []), *repos})
        job = {"job_id": jid, "stage": "done", "repos": dict.fromkeys(repos, "done"), "error": None}
        self.jobs[(workspace, jid)] = job
        return job

    def job(self, workspace: str, job_id: str) -> dict:
        try:
            return self.jobs[(workspace, job_id)]
        except KeyError as exc:
            raise RecoverError("Recover answered 404: no such job") from exc

    def draft(self, workspace: str, *, prefix: str = "", overrides: Mapping[str, str] | None = None) -> dict:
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
        catalogs = {
            did: {"domain": did, "components": [{"id": c, "status": "draft"} for c in d["components"]]}
            for did, d in domains.items()
        }
        return {"domains": domains, "catalogs": catalogs}

    def plan(self, workspace: str, domain: str, program: str) -> dict:
        return {
            "brief": {"program": program, "domain": domain, "path": "rebuild"},
            "packages": [
                {"id": f"{domain}-01-skeleton", "capabilities": [f"{domain}#skeleton"], "depends_on": []},
                {
                    "id": f"{domain}-02-core",
                    "capabilities": [f"{domain}#core"],
                    "depends_on": [f"{domain}-01-skeleton"],
                },
                {"id": f"{domain}-03-later", "capabilities": [f"{domain}#later"], "status": "outline"},
            ],
        }


def _domain(org: str, prefix: str) -> str:
    did = org[len(prefix) :] if prefix and org.startswith(prefix) else org
    return re.sub(r"[^a-z0-9-]+", "-", did.lower()).strip("-")[:40] or "unassigned"


def recover_client(env: Mapping[str, str] | None = None, *, stub: bool = False):
    """The configured Recover, the stub in stub mode, or None (adoption isn't set up here)."""
    from ..secret_ring import current

    env = env if env is not None else os.environ
    if env.get(URL_ENV):
        key = current(KEY_ENV, env)
        if not key:
            raise RecoverError(f"{URL_ENV} is set but {KEY_ENV} isn't in the secret store")
        return RecoverClient(env[URL_ENV], key)
    return StubRecover() if stub else None
