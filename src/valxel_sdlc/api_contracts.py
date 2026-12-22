"""Provider API specs in the repos that call them, the way event contracts reach the repos that
read them (datasets.py). The tool orchestrates; CI validates.

  design (G4)  `design_findings`: each call a Flows sequence makes to an API repo is an operation
               that repo's OpenAPI document has on its default branch, unless the HLD's Contracts
               line says that API changes in this feature. A quick check; no tests run.
  build        `sync`: into every repo that calls an API repo (the HLD's Endpoints 'calls'), the
               tool writes that API's spec as contracts/apis/<repo>.openapi.yaml, with
               contracts/apis/lock.yaml naming the repo, the ref and a hash of what it copied. The
               spec comes from the feature's branch when the API changes in the same change set,
               otherwise from its default branch. It writes again before review, so the copy is the
               provider's spec as built, not as it was when the consumer started.
  CI           the consumer's contract job checks its pacts against these copies; the provider's
               CI compares its own spec with its default branch for breaking changes. Neither
               reads another repo.

A consumer outside the change set keeps the copy it was built against. That stays valid: the
provider's CI blocks breaking changes, so an older copy describes a subset of what it serves.
"""

from __future__ import annotations

import hashlib
import re

import yaml

SPEC = "api/openapi.yaml"
DIR = "contracts/apis"
LOCK = f"{DIR}/lock.yaml"


def _short(name: str) -> str:
    return name.split("/", 1)[-1]


def providers(hld: str, repo: str, repos: list[dict]) -> list[str]:
    """The product repos `repo` calls, from the HLD's '## Endpoints' line for it."""
    from .agents.parse import parse_endpoints

    full = {_short(r["name"]): r["name"] for r in repos}
    calls: list[str] = next((e["calls"] for e in parse_endpoints(hld) if _short(e["repo"]) == _short(repo)), [])
    return sorted({full[_short(c)] for c in calls if _short(c) in full and full[_short(c)] != repo})


def repo_files(github, repo: str, hld: str, repos: list[dict], *, changed: set[str], branch: str) -> dict[str, str]:
    """What the tool writes into `repo`: a copy of each called API's spec and the lock. Empty when
    it calls no API repo with a spec."""
    files, lock = {}, {}
    for p in providers(hld, repo, repos):
        ref = branch if p in changed else ""
        text = github.get_file(repo=p, path=SPEC, ref=ref)
        if not text and ref:  # the feature's branch holds no spec of its own yet: what's merged
            ref, text = "", github.get_file(repo=p, path=SPEC, ref="")
        if not text:
            continue
        files[f"{DIR}/{_short(p)}.openapi.yaml"] = text
        lock[_short(p)] = {"repo": p, "ref": ref or "default branch",
                           "sha256": hashlib.sha256(text.encode()).hexdigest()}
    if files:
        files[LOCK] = ("# Written by the Valxel SDLC tool from each provider's approved spec; never edit.\n"
                       + yaml.safe_dump(lock, sort_keys=True))
    return files


def sync(github, repo: str, hld: str, repos: list[dict], *, changed: set[str], branch: str, message: str) -> list[str]:
    """Writes the copies onto `branch`; returns the paths it changed (empty when all were current)."""
    out = []
    for path, content in repo_files(github, repo, hld, repos, changed=changed, branch=branch).items():
        if github.get_file(repo=repo, path=path, ref=branch) != content:
            github.put_file(repo=repo, branch=branch, path=path, content=content, message=message)
            out.append(path)
    return out


def instruction(hld: str, repo: str, repos: list[dict]) -> str:
    """The coder's rule for a repo that calls APIs."""
    called = providers(hld, repo, repos)
    if not called:
        return ""
    names = ", ".join(_short(p) for p in called)
    return (f" This repo calls {names}: the tool writes their specs to {DIR}/ (never edit them). Call only"
            " operations and fields those specs have, and keep this repo's pact tests to what it really reads,"
            " so its contract job can check them against the specs.")


# --- the design (G4) ----------------------------------------------------------------------------

_CALL = re.compile(r"^\s*([\w.-]+)\s*-{1,2}>>[+-]?\s*([\w.-]+)\s*:\s*(GET|POST|PUT|PATCH|DELETE)\s+(/\S*)",
                   re.M | re.I)


def _matches(path: str, template: str) -> bool:
    pattern = "".join("[^/]+" if part.startswith("{") else re.escape(part)
                      for part in re.split(r"(\{[^}]+\})", template))
    return re.fullmatch(pattern, path.split("?", 1)[0].rstrip("/") or "/") is not None


def design_findings(hld: str, apis: dict, changing: set[str]) -> list[str]:
    """Calls in the HLD's Flows to an API whose spec doesn't have them. `apis` is the knowledge
    pack's {repo: {operations}}; `changing` the API repos whose Contracts line says they change."""
    from .agents.parse import section

    by_short = {_short(r): r for r in apis}
    out = []
    for caller, callee, method, path in _CALL.findall(section(hld, "Flows")):
        repo = by_short.get(callee)
        if not repo or repo in changing or not apis[repo].get("operations"):
            continue
        ops = [o.split(" ", 1) for o in apis[repo]["operations"]]
        if not any(m == method.upper() and _matches(re.sub(r"\{[^}]+\}", "x", path), t) for m, t in ops):
            out.append(f"{caller} calls {method.upper()} {path} on {callee}, which its OpenAPI on the default branch "
                       f"doesn't have: call an operation it has, or say in Contracts that {repo}'s API changes")
    return out
