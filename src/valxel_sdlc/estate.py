"""The estate: a workspace's domains and programs, once it has more than one domain (ADR 0016).

A workspace is one customer's estate. With one domain it needs nothing more: its product, its
governance repo and its registry line. From the second domain on it has an estate repo, named by
the registry's `workspaces:` entry:

    <estate org>/estate-governance
      estate.yaml             name, workspace, architects (who approves programs and the domain map)
      domains/<id>.yaml       the domain map, one file per domain, L0 domains included
      programs/<id>.md        a program's record; its other documents in programs/<id>/

The domain map is the source of the domain list. The registry lists only the domains the tool
delivers to, each naming its map entry (`domain: <id>`); `check` reports where the two disagree.

The core's: the roadmap (programs), intake (inception) and the CLI read it, and it acts only
through the services it's handed.
"""

from __future__ import annotations

import re

import yaml

ESTATE_FILE = "estate.yaml"
DOMAINS_DIR = "domains"
PROGRAMS_DIR = "programs"
DEFAULT_REPO = "estate-governance"
_ID = re.compile(r"^[a-z][a-z0-9-]{0,39}$")


class EstateError(ValueError):
    """A workspace's estate is missing or can't be used for what was asked."""


def estate_of(settings, workspace: str):
    """The workspace's estate repo (a RepoPointer), or None when it has none."""
    entry = (getattr(settings, "workspaces", None) or {}).get(workspace)
    return entry.estate if entry is not None else None


def domains_in(settings, workspace: str) -> list[str]:
    """The registered products in a workspace: the domains the tool delivers to."""
    return sorted(pid for pid, e in settings.registry.items() if e.workspace == workspace)


def needs_estate(settings, workspace: str) -> bool:
    """Adding a domain to this workspace needs an estate first: it has one already and no estate."""
    return bool(workspace) and bool(domains_in(settings, workspace)) and estate_of(settings, workspace) is None


def require_for_new_domain(settings, workspace: str) -> None:
    """Refuse a workspace's second domain until its estate exists."""
    if needs_estate(settings, workspace):
        have = ", ".join(domains_in(settings, workspace))
        raise EstateError(f"{workspace} already has a domain ({have}). A second domain needs the workspace's estate "
                          f"first: `valxel estate create --workspace {workspace} --org <estate org>`, then merge its "
                          "pull requests")


def domain_id(product_id: str) -> str:
    """The map id a registered product gets: its id in lower case."""
    return product_id.lower()


def parse_domain(text: str, path: str = "") -> dict | None:
    """One domains/<id>.yaml: id, name, org, owners, product (registry id; "" at L0), level, purpose."""
    try:
        raw = yaml.safe_load(text or "") or {}
    except yaml.YAMLError:
        return None
    if not isinstance(raw, dict) or not _ID.match(str(raw.get("id") or "")):
        return None
    return {"id": str(raw["id"]), "name": str(raw.get("name") or raw["id"]), "org": str(raw.get("org") or ""),
            "owners": [str(o) for o in raw.get("owners") or []], "product": str(raw.get("product") or ""),
            "level": str(raw.get("level") or ""), "purpose": str(raw.get("purpose") or ""), "path": path}


def render_domain(d: dict) -> str:
    keep = {k: d.get(k) for k in ("id", "name", "org", "owners", "product", "level", "purpose")}
    return yaml.safe_dump({k: v for k, v in keep.items() if v not in (None, "", [])}, sort_keys=False,
                          allow_unicode=True)


def parse_estate(text: str) -> dict:
    raw = yaml.safe_load(text or "") or {}
    if not isinstance(raw, dict):
        raise EstateError(f"{ESTATE_FILE} isn't a mapping")
    return {"name": str(raw.get("name") or ""), "workspace": str(raw.get("workspace") or ""),
            "architects": [str(a) for a in raw.get("architects") or []]}


def read_estate(services, workspace: str) -> dict:
    """The estate at its repo's current head: its settings, the domain map and the sha read."""
    ptr = estate_of(services.settings, workspace)
    if ptr is None:
        raise EstateError(f"{workspace} has no estate")
    src = services.governance.source
    sha = src.resolve(ptr.org, ptr.repo, ptr.ref)
    est = parse_estate(src.read(ptr.org, ptr.repo, ESTATE_FILE, sha, optional=True) or "")
    domains = []
    for path in src.list(ptr.org, ptr.repo, DOMAINS_DIR, sha):
        d = parse_domain(src.read(ptr.org, ptr.repo, path, sha) or "", path) if path.endswith(".yaml") else None
        if d:
            domains.append(d)
    return {**est, "workspace": est["workspace"] or workspace, "repo": ptr.full_name, "sha": sha,
            "domains": sorted(domains, key=lambda d: d["id"])}


def architects(services, workspace: str) -> list[str]:
    """Who approves the workspace's programs (G1-P) and its domain map."""
    return read_estate(services, workspace)["architects"]


# --------------------------------------------------------------------------- the check


def check(services) -> list[dict]:
    """Where the registry and the domain maps disagree, one finding per problem:
    needs_estate (two or more domains, no estate), unreadable (the estate repo can't be read),
    no_domain (a registry line in an estate's workspace names no map entry), not_in_map (it names
    one that isn't there), org_differs, not_registered (a map entry names a product the registry
    doesn't have in that workspace)."""
    settings = services.settings
    out: list[dict] = []
    for ws in sorted({e.workspace for e in settings.registry.values()} | set(settings.workspaces)):
        products = domains_in(settings, ws)
        if estate_of(settings, ws) is not None:
            out += _check_estate(services, ws, products)
        elif len(products) > 1:
            out.append({"workspace": ws, "kind": "needs_estate",
                        "detail": f"{len(products)} domains ({', '.join(products)}) and no estate"})
    return out


def _check_estate(services, ws: str, products: list[str]) -> list[dict]:
    settings = services.settings
    try:
        est = read_estate(services, ws)
    except Exception as exc:  # noqa: BLE001 - one workspace's estate doesn't stop the others
        return [{"workspace": ws, "kind": "unreadable", "detail": f"{type(exc).__name__}: {exc}"}]
    out: list[dict] = []
    by_id = {d["id"]: d for d in est["domains"]}
    for pid in products:
        e = settings.registry[pid]
        mapped = by_id.get(e.domain)
        if not e.domain:
            out.append({"workspace": ws, "kind": "no_domain", "product": pid,
                        "detail": f"{pid}'s registry line names no domain map entry"})
        elif mapped is None:
            out.append({"workspace": ws, "kind": "not_in_map", "product": pid,
                        "detail": f"{pid} names domain {e.domain!r}, which isn't in {est['repo']}"})
        elif mapped["org"] and mapped["org"] != e.governance.org:
            out.append({"workspace": ws, "kind": "org_differs", "product": pid,
                        "detail": f"{pid} is in {e.governance.org}; its map entry says {mapped['org']}"})
    for d in est["domains"]:
        pid = d["product"]
        if pid and (pid not in settings.registry or settings.registry[pid].workspace != ws):
            out.append({"workspace": ws, "kind": "not_registered", "domain": d["id"],
                        "detail": f"domain {d['id']} names product {pid}, which isn't registered in {ws}"})
    return out


def describe(findings: list[dict]) -> str:
    return "\n".join(f"- {f['workspace']}: {f['detail']}" for f in findings)


# --------------------------------------------------------------------------- creating one


def creation_files(settings, workspace: str, *, name: str, architects: list[str]) -> dict[str, str]:
    """The new estate repo's first files: estate.yaml and a map entry for each existing domain."""
    files = {ESTATE_FILE: yaml.safe_dump({"name": name, "workspace": workspace, "architects": list(architects)},
                                         sort_keys=False, allow_unicode=True),
             "CODEOWNERS": "".join(f"* @{a}\n" for a in architects[:1]) + "".join(
                 f"/{d}/ @{a}\n" for d in (DOMAINS_DIR, PROGRAMS_DIR) for a in architects)}
    for pid in domains_in(settings, workspace):
        e = settings.registry[pid]
        did = e.domain or domain_id(pid)
        files[f"{DOMAINS_DIR}/{did}.yaml"] = render_domain({
            "id": did, "name": pid, "org": e.governance.org, "product": pid,
            "owners": [f"{e.governance.org}/product-owners"]})
    return files


def add_workspace(text: str, workspace: str, org: str, repo: str = DEFAULT_REPO, *, products=()) -> str:
    """registry.yaml with the workspace's estate entry, and `domain:` on its products' lines that lack one.
    Unchanged where they're there already."""
    lines = text.rstrip("\n").splitlines()
    entry = f"  {workspace}: {{ estate: {{ org: {org}, repo: {repo}, ref: main }} }}"
    if not any(ln.strip().startswith(f"{workspace}:") and "estate" in ln for ln in lines):
        try:
            start = next(n for n, ln in enumerate(lines) if ln.rstrip() == "workspaces:")
            lines.insert(start + 1, entry)
        except StopIteration:
            at = next((n for n, ln in enumerate(lines) if ln.rstrip() == "products:"), len(lines))
            lines[at:at] = ["# Workspaces with an estate: where each one's estate repo is (valxel_sdlc.estate).",
                            "workspaces:", entry, ""]
    for pid in products:
        for n, ln in enumerate(lines):
            m = re.match(rf"^(\s+{re.escape(pid)}:\s*\{{)(.*)\}}\s*$", ln)
            if m and "domain:" not in m.group(2):
                lines[n] = f"{m.group(1)}{m.group(2).rstrip()}, domain: {domain_id(pid)} }}"
    return "\n".join(lines) + "\n"


def create(services, workspace: str, org: str, *, name: str, architects: list[str], by: str,
           config_repo: str = "", repo: str = DEFAULT_REPO) -> dict:
    """Create a workspace's estate: the estate repo, a pull request with its first files, and a
    pull request adding it to the tool's registry. Each step is recorded; a failed one doesn't stop
    the others, and running it again skips what's done."""
    settings, gh = services.settings, services.github
    if not domains_in(settings, workspace):
        raise EstateError(f"No products are registered in {workspace}")
    if estate_of(settings, workspace) is not None:
        raise EstateError(f"{workspace} has an estate already: {estate_of(settings, workspace).full_name}")
    if not architects:
        raise EstateError("Name who approves the estate's programs and domain map (--architects)")
    full = f"{org}/{repo}"
    steps: list[dict] = []

    def step(label: str, fn) -> dict:
        try:
            out = {"step": label, "ok": True, **(fn() or {})}
        except Exception as exc:  # noqa: BLE001 - recorded; the rest still runs
            out = {"step": label, "ok": False, "error": f"{type(exc).__name__}: {exc}"}
        steps.append(out)
        return out

    step("estate_repo", lambda: {"repo": full, "result": gh.create_repo(
        repo=full, template=None, private=True,
        description=f"{name}: estate governance (domain map, programs, architects)")})
    files = creation_files(settings, workspace, name=name, architects=architects)
    branch = f"valxel/estate-{workspace}"

    def estate_pr() -> dict:
        for path, content in files.items():
            gh.put_file(repo=full, branch=branch, path=path, content=content, message=f"Estate: {path}")
        pr = gh.open_pr(repo=full, branch=branch, title=f"The estate of {workspace}", files=sorted(files),
                        labels=["valxel", "estate"],
                        body=(f"Starts {name}'s estate (requested by {by}): who approves its programs and domain map, "
                              f"and a domain map entry for each domain {workspace} has now. Merge, then merge the "
                              "registry pull request."))
        return {"url": pr["url"], "repo": full, "files": sorted(files)}

    step("estate_pr", estate_pr)

    def registry_pr() -> dict:
        if not config_repo:
            return {"skipped": True, "why": "VALXEL_CONFIG_REPO isn't set: add the workspace's estate entry to "
                                            "config/registry.yaml yourself",
                    "text": add_workspace("", workspace, org, repo, products=domains_in(settings, workspace))}
        current = gh.get_file(repo=config_repo, path="config/registry.yaml", ref="") or ""
        rbranch = f"valxel/estate-{workspace}"
        gh.put_file(repo=config_repo, branch=rbranch, path="config/registry.yaml",
                    content=add_workspace(current, workspace, org, repo, products=domains_in(settings, workspace)),
                    message=f"The estate of {workspace}")
        pr = gh.open_pr(repo=config_repo, branch=rbranch, title=f"Register {workspace}'s estate",
                        files=["config/registry.yaml"], labels=["valxel", "estate"],
                        body=(f"Names {full} as {workspace}'s estate and links each of its products to its domain map "
                              "entry. Merge after the estate pull request; the tool picks it up when it next loads "
                              "its config."))
        return {"url": pr["url"], "repo": config_repo}

    step("registry_pr", registry_pr)
    return {"workspace": workspace, "estate_repo": full, "steps": steps, "ok": all(s["ok"] for s in steps)}


def estate_pr(services, workspace: str, *, branch: str, files: dict[str, str], title: str, body: str,
              labels: list[str]) -> dict:
    """Write files to a branch of the workspace's estate repo and open (or update) its pull request."""
    ptr = estate_of(services.settings, workspace)
    if ptr is None:
        raise EstateError(f"{workspace} has no estate")
    gh = services.github
    for path, content in files.items():
        gh.put_file(repo=ptr.full_name, branch=branch, path=path, content=content, message=f"{title}: {path}")
    pr = gh.open_pr(repo=ptr.full_name, branch=branch, title=title, body=body, files=sorted(files), labels=labels)
    return {"url": pr["url"], "number": pr["number"], "files": sorted(files)}
