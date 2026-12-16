"""The template contract: what every role's template provides (config/template-contract.yaml).

Security, observability, the audit trail and business metrics come with a repo's template, not
with each feature, so a template without them makes every repo of its role ship without them.
The contract says which capabilities each role needs; each template says where it implements
them, in `.valxel/capabilities.yaml` (`<capability>: <path>`). `valxel repos check` reads that
from every template in platform_repos (`check`), so a template that falls behind, or a new one
that never caught up, shows up in the daily repo-standards run.

The tool's own rules read the same list (`roles_with`): who gets the feature-flag and audit
instructions, which repos may record a PRD's Instrumentation events, and which roles report a
post-deploy suite after each deploy.
"""

from __future__ import annotations

import re
from functools import cache
from pathlib import Path

import yaml

DECLARATIONS = ".valxel/capabilities.yaml"
AREAS = ("security", "observability", "audit", "business-metrics")


class ContractError(ValueError):
    pass


def parse(text: str) -> dict:
    raw = yaml.safe_load(text or "") or {}
    groups = {k: list(v) for k, v in (raw.get("groups") or {}).items()}
    caps = {}
    for name, c in (raw.get("capabilities") or {}).items():
        if c.get("area") not in AREAS:
            raise ContractError(f"{name}: area must be one of {AREAS}")
        roles = c.get("roles")
        roles = groups.get(roles) if isinstance(roles, str) else roles
        if not roles:
            raise ContractError(f"{name}: roles must be a list or a group ({', '.join(groups)})")
        try:
            re.compile(str(c.get("marker") or ""))
        except re.error as exc:
            raise ContractError(f"{name}: marker isn't a regular expression: {exc}") from exc
        if not c.get("marker"):
            raise ContractError(f"{name}: needs a marker")
        caps[name] = {"area": c["area"], "roles": tuple(roles), "says": str(c.get("says") or ""),
                      "marker": str(c["marker"])}
    event = raw.get("audit_event") or {}
    if event and not str(event.get("type") or "").strip():
        raise ContractError("audit_event: needs a type")
    if not isinstance(event.get("repos") or {}, dict):
        raise ContractError("audit_event.repos: a map of repo to the file that names the type")
    schema = event.get("schema") or {}
    if schema and not all(str(schema.get(k) or "").strip() for k in ("repo", "path", "copy")):
        raise ContractError("audit_event.schema: needs repo, path and copy")
    audit_event = {"type": str(event.get("type") or ""),
                   "repos": {str(k): str(v) for k, v in (event.get("repos") or {}).items()},
                   "schema": {k: str(schema[k]) for k in ("repo", "path", "copy")} if schema else {}}
    if audit_event["type"] and "audit" in caps and not re.search(caps["audit"]["marker"], audit_event["type"]):
        raise ContractError(f"audit: marker doesn't match audit_event.type {audit_event['type']}")
    copies = []
    for i, e in enumerate(raw.get("shared_copies") or []):
        if not all(":" in str(e.get(k) or "") for k in ("source", "copy")):
            raise ContractError(f"shared_copies[{i}]: source and copy are each <owner>/<repo>:<path>")
        copies.append({"source": str(e["source"]), "copy": str(e["copy"]), "says": str(e.get("says") or "")})
    return {"capabilities": caps, "groups": groups, "audit_event": audit_event, "shared_copies": copies}


@cache
def contract() -> dict:
    """The tool's contract: config/template-contract.yaml in the config directory (VALXEL_CONFIG_DIR,
    as for the rest of the config)."""
    import os

    from .config import _repo_root, config_file

    cfg = Path(os.environ.get("VALXEL_CONFIG_DIR") or _repo_root() / "config")
    return parse(config_file(cfg, "template-contract.yaml").read_text())


def required(role: str, c: dict | None = None) -> dict[str, dict]:
    c = c or contract()
    return {n: cap for n, cap in c["capabilities"].items() if role in cap["roles"]}


def roles_with(capability: str, c: dict | None = None) -> tuple[str, ...]:
    c = c or contract()
    return tuple((c["capabilities"].get(capability) or {}).get("roles") or ())


def check(gh, repo: str, role: str, c: dict | None = None) -> list[dict]:
    """What the template `repo` of `role` is missing: [{capability, area, problem, says}]."""
    c = c or contract()
    wanted = required(role, c)
    if not wanted:
        return []
    raw = gh.get_file(repo=repo, path=DECLARATIONS, ref="")
    try:
        declared = yaml.safe_load(raw or "") or {}
    except yaml.YAMLError:
        declared = {}
    if not isinstance(declared, dict):
        declared = {}
    out, texts = examples_check(gh, repo), {}
    for name, cap in sorted(wanted.items()):
        path = declared.get(name)
        if not path:
            problem = f"not declared in {DECLARATIONS}" if raw is not None else f"{DECLARATIONS} is missing"
            out.append({"capability": name, "area": cap["area"], "problem": problem, "says": cap["says"]})
            continue
        if path not in texts:
            texts[path] = _declared_text(gh, repo, str(path))
        text = texts[path]
        if text is None:
            why = (f"{path} doesn't exist" if ":" not in str(path)
                   else f"{path}: the template doesn't depend on {str(path).partition(':')[0]}, or the file doesn't exist")
            out.append({"capability": name, "area": cap["area"], "problem": why, "says": cap["says"]})
        elif not re.search(cap["marker"], text):
            out.append({"capability": name, "area": cap["area"], "says": cap["says"],
                        "problem": f"{path} doesn't contain /{cap['marker']}/"})
    return out


EXAMPLES_FILE = ".valxel/examples.yaml"  # what a new repo starts without (provisioning.drop_examples)


def examples_check(gh, repo: str) -> list[dict]:
    """A template's example list (.valxel/examples.yaml) must name files that exist: a new repo
    is made by removing or replacing them, and a stale entry fails that step."""
    from .provisioning import EXAMPLES_FILE

    raw = gh.get_file(repo=repo, path=EXAMPLES_FILE, ref="")
    try:
        spec = yaml.safe_load(raw or "") or {}
    except yaml.YAMLError:
        spec = None
    says = "a repo made from it starts without its example feature"
    if not isinstance(spec, dict):
        return [{"capability": "examples", "area": "observability", "says": says,
                 "problem": f"{EXAMPLES_FILE} isn't a mapping"}]
    replace = spec.get("replace") or {}
    paths = [*(spec.get("remove") or []), *replace.keys(), *replace.values()]
    return [{"capability": "examples", "area": "observability", "says": says,
             "problem": f"{EXAMPLES_FILE} lists {path}, which doesn't exist"}
            for path in paths if gh.get_file(repo=repo, path=str(path), ref="") is None]


def _declared_text(gh, repo: str, path: str) -> str | None:
    """The file a capability is declared in: the template's own, or `<owner>/<repo>:<path>` in a
    platform library the template depends on (its pyproject.toml or package.json names the
    library's repo; otherwise it counts as missing)."""
    if ":" not in path:
        return gh.get_file(repo=repo, path=path, ref="")
    library, _, inside = path.partition(":")
    manifests = [gh.get_file(repo=repo, path=m, ref="") for m in ("pyproject.toml", "package.json")]
    if not any(f"github.com/{library}" in (m or "") for m in manifests):
        return None
    return gh.get_file(repo=library, path=inside, ref="")


def audit_event_check(gh, repo: str, c: dict | None = None) -> list[dict]:
    """For a repo listed under audit_event.repos: its file must name the audit event type, so a
    producer or the sink can't drift to another name unnoticed."""
    c = c or contract()
    event = c.get("audit_event") or {}
    path = (event.get("repos") or {}).get(repo)
    if not path:
        return []
    says = f"sends or receives audit events as {event['type']}"
    text = gh.get_file(repo=repo, path=path, ref="")
    if text is None:
        return [{"capability": "audit-event-type", "area": "audit", "says": says, "problem": f"{path} doesn't exist"}]
    if not re.search(rf"(?<![\w.]){re.escape(event['type'])}(?![\w.])", text):
        return [{"capability": "audit-event-type", "area": "audit", "says": says,
                 "problem": f"{path} doesn't name {event['type']}"}]
    return audit_schema_check(gh, repo, c)


def audit_schema_check(gh, repo: str, c: dict | None = None) -> list[dict]:
    """A producer's copy of the audit event's JSON Schema must be the owner's, byte for byte: its own
    tests check its events against that copy, so a stale or edited copy would pass events the
    sink rejects."""
    c = c or contract()
    s = (c.get("audit_event") or {}).get("schema") or {}
    if not s or repo == s["repo"] or repo not in (c["audit_event"].get("repos") or {}):
        return []
    says = f"checks its audit events against {s['repo']}'s schema ({s['copy']})"
    want = gh.get_file(repo=s["repo"], path=s["path"], ref="")
    if want is None:
        return [{"capability": "audit-event-schema", "area": "audit", "says": says,
                 "problem": f"{s['repo']} has no {s['path']} to compare with"}]
    have = gh.get_file(repo=repo, path=s["copy"], ref="")
    if have is None:
        return [{"capability": "audit-event-schema", "area": "audit", "says": says, "problem": f"{s['copy']} doesn't exist"}]
    if have != want:
        return [{"capability": "audit-event-schema", "area": "audit", "says": says,
                 "problem": f"{s['copy']} differs from {s['repo']}'s {s['path']}: copy it from there"}]
    return []


def shared_copy_check(gh, c: dict | None = None) -> list[dict]:
    """Each copy under shared_copies must be its source, byte for byte: a rule generated from a
    stale copy (the cluster's egress policy) allows something else than the tool does."""
    c = c or contract()
    out = []
    for entry in c.get("shared_copies") or []:
        (src_repo, src_path), (repo, path) = (entry[k].split(":", 1) for k in ("source", "copy"))
        found = {"repo": repo, "capability": f"copy of {src_repo}:{src_path}", "area": "copies",
                 "says": entry.get("says", "")}
        want = gh.get_file(repo=src_repo, path=src_path, ref="")
        if want is None:
            out.append({**found, "problem": f"{src_repo} has no {src_path} to compare with"})
            continue
        have = gh.get_file(repo=repo, path=path, ref="")
        if have is None:
            out.append({**found, "problem": f"{path} doesn't exist"})
        elif have != want:
            out.append({**found, "problem": f"{path} differs from {src_repo}'s {src_path}: copy it from there"})
    return out


def matrix(gh, templates: dict[str, str], c: dict | None = None) -> dict[str, dict[str, str]]:
    """template -> capability -> 'ok' | 'missing' | 'n/a', for a report across all templates."""
    c = c or contract()
    out = {}
    for repo, role in sorted(templates.items()):
        gaps = {g["capability"] for g in check(gh, repo, role, c)}
        need = required(role, c)
        out[repo] = {n: ("n/a" if n not in need else "missing" if n in gaps else "ok") for n in c["capabilities"]}
    return out
