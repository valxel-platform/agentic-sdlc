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

import hashlib
import json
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


def require_for_new_domain(settings, workspace: str, estate_org: str = "") -> None:
    """Refuse a workspace's second domain unless its estate exists, or the request names the org its
    estate is to be created in (an inception's setup creates it, against the product gate)."""
    if needs_estate(settings, workspace) and not estate_org:
        have = ", ".join(domains_in(settings, workspace))
        raise EstateError(
            f"{workspace} already has a domain ({have}). A second domain needs the workspace's "
            "estate: name the GitHub org to create it in (estate_org) and who approves its "
            "programs (architects; the workspace's Architecture group by default)"
        )


def domain_id(product_id: str) -> str:
    """The map id a registered product gets: its id in lower case."""
    return product_id.lower()


LEVELS = ("L0", "L1", "L2", "L3", "L4")


_KNOWN = ("id", "name", "org", "owners", "product", "level", "purpose")


def parse_domain(text: str, path: str = "") -> dict | None:
    """One domains/<id>.yaml: id, name, org, owners, product (registry id; "" at L0), level, purpose,
    and whatever Estate Mapper recorded beside them (repos, depends_on, record_supports, ...), kept as is.
    Estate Mapper's older drafts said `organization` for `org`."""
    try:
        raw = yaml.safe_load(text or "") or {}
    except yaml.YAMLError:
        return None
    if not isinstance(raw, dict) or not _ID.match(str(raw.get("id") or "")):
        return None
    level = str(raw.get("level") or "L0").upper()
    out = {k: v for k, v in raw.items() if k not in (*_KNOWN, "organization")}
    return {
        **out,
        "id": str(raw["id"]),
        "name": str(raw.get("name") or raw["id"]),
        "org": str(raw.get("org") or raw.get("organization") or ""),
        "owners": [str(o) for o in raw.get("owners") or []],
        "product": str(raw.get("product") or ""),
        "level": level if level in LEVELS else "L0",
        "purpose": str(raw.get("purpose") or ""),
        "path": path,
    }


def render_domain(d: dict) -> str:
    known = {k: d.get(k) for k in _KNOWN}
    rest = {k: v for k, v in d.items() if k not in (*_KNOWN, "path", "organization")}
    return yaml.safe_dump(
        {k: v for k, v in {**known, **rest}.items() if v not in (None, "", [], {})}, sort_keys=False, allow_unicode=True
    )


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


def component_map(est: dict) -> dict[str, str]:
    """Use exact component membership, including split monorepos and owner edits."""
    owners = {}
    for d in est["domains"]:
        components = d.get("components", [])
        if not isinstance(components, list):
            raise EstateError(f"Invalid component list for {d['id']}")
        for component in components:
            if not isinstance(component, str) or not component.strip() or component in owners:
                raise EstateError(f"Invalid or duplicate component assignment in {d['id']}")
            owners[component] = d["id"]
    return owners


def _catalog(text: str, domain: str) -> dict:
    try:
        value = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise EstateError(f"Invalid catalog YAML for {domain}") from exc
    if not isinstance(value, dict) or value.get("domain") != domain or not isinstance(value.get("components"), list):
        raise EstateError(f"Expected a catalog for {domain}")
    return value


def _current_rules(component: dict):
    """An edit may have been merged since the last remap. Its old citations no longer apply."""
    from collections import Counter

    remaining = Counter(component.get("rule_base") or [])
    rules = component.get("rules") or []
    for item in rules if isinstance(rules, list) else [rules]:
        rule = {"text": item} if isinstance(item, str) else item
        if not isinstance(rule, dict) or not isinstance(rule.get("text"), str):
            yield {"text": "", "status": "unreadable"}
            continue
        text = rule["text"]
        known = "rule_base" in component and text not in component.get("unattributed_rules", [])
        if rule.get("origin") == "owner" or (known and not remaining[text]):
            stale = {"label", "commit", "sources", "evidence", "other_evidence"}
            yield {**{k: v for k, v in rule.items() if k not in stale}, "origin": "owner"}
        else:
            remaining[text] -= 1
            yield rule


def _linked_rule(src, ptr, sha, rid):
    from .knowledge.rules import parse_rule

    if not isinstance(rid, str) or not re.fullmatch(r"BR-[A-Z0-9]+(?:-[A-Z0-9]+)*", rid):
        return {"id": rid, "status": "unreadable"}
    path = f"rules/{rid}.yaml"
    try:
        raw = src.read(ptr.org, ptr.repo, path, sha, optional=True)
        if raw is None:
            return {"id": rid, "status": "missing"}
        return parse_rule(raw, path)
    except Exception:  # noqa: BLE001 - report the broken link and continue at the pinned revision
        return {"id": rid, "status": "unreadable"}


def catalog_report(services, product: str) -> dict:
    """Read only one governance revision. Owner links never promote an observation."""
    entry = services.settings.entry(product)
    ptr = entry.governance
    src = services.governance.source
    sha = src.resolve(ptr.org, ptr.repo, ptr.ref)
    domain = entry.domain or domain_id(product)
    catalog = _catalog(src.read(ptr.org, ptr.repo, "catalog.yaml", sha) or "", domain)
    links = {}
    rows = []
    for component in catalog["components"]:
        if component.get("status") == "removed":
            continue
        revision = component.get("commit")
        checks = {(c["rule"], c["path"]): c["status"] for c in (component.get("rule_test_checks") or [])
                  if revision and c.get("commit") == revision}
        for rule in _current_rules(component):
            text = rule["text"]
            rid = rule.get("business_rule")
            link = None
            if isinstance(rid, str):
                if rid not in links:
                    links[rid] = _linked_rule(src, ptr, sha, rid)
                link = links[rid]
            elif rid is not None:
                link = {"id": rid, "status": "unreadable"}
            tests = [{"path": p, "status": checks.get((text, p), "unknown")} for p in (rule.get("tests") or [])]
            rows.append({"component": component["id"], "commit": revision, "rule": rule,
                         "business_rule": link, "test_files": tests})
    return {"domain": domain, "repository": ptr.full_name, "revision": sha, "rules": rows}


def _mapping_catalog(text, did):
    """Reject malformed owner edits before they reach Mapper's workspace-wide merge."""
    catalog = _catalog(text, did)
    # The Mapper request is JSON. Reject unsupported YAML values locally.
    json.dumps(catalog, allow_nan=False)
    _validate_entries(catalog, "capabilities", ("id",))
    seen = set()
    for component in catalog["components"]:
        cid = component.get("id") if isinstance(component, dict) else None
        if not isinstance(cid, str) or not cid or cid in seen:
            raise EstateError(f"Invalid or duplicate component in {did}")
        seen.add(cid)
        for field, keys in (
            ("capabilities", ("id",)), ("provides", ("kind", "name")), ("consumes", ("kind", "name", "provider")),
            ("tables", ("name",)), ("external_dependencies", ("id",)), ("exposed", ("via", "paths")),
        ):
            _validate_entries(component, field, keys)
        for key in ("rule_base", "unattributed_rules"):
            items = component.get(key) or []
            if not isinstance(items, list) or any(not isinstance(t, str) for t in items):
                raise EstateError(f"Invalid {key} for {cid}")
        for key in ("rules", "previously_observed", "observed_rules"):
            _validate_rows(component.get(key), cid)
    return catalog


def _validate_entries(record, field, keys):
    items = record.get(field, [])
    if not isinstance(items, list) or any(not isinstance(item, dict) or not item.keys() >= set(keys) for item in items):
        raise EstateError(f"Invalid {field} in catalog")
    for item in items:
        if field == "exposed" and not isinstance(item["paths"], list):
            raise EstateError("Invalid exposure paths in catalog")
        if field == "capabilities" and not isinstance(item.get("uses", []), list):
            raise EstateError("Invalid capability uses in catalog")


def _validate_rows(rows, cid):
    if rows is None:
        return
    if not isinstance(rows, list):
        raise EstateError(f"Invalid rule list for {cid}")
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("text"), str):
            raise EstateError(f"Invalid rule for {cid}")
        paths = row.get("tests")
        if paths is not None and (
            not isinstance(paths, list) or any(not isinstance(p, str) or not p.strip() for p in paths)
        ):
            raise EstateError(f"Invalid test links for {cid}")


def _domain_input(services, workspace, ptr, est, d, catalogs, targets, staging):
    src = services.governance.source
    did, product = d["id"], d["product"]
    text = None
    entry = services.settings.registry.get(product)
    if product and (not entry or not entry.domain):
        staging[did] = product
    elif product and entry:
        if entry.workspace != workspace or entry.domain != did:
            raise EstateError(f"Registry disagrees with {workspace}/{did} for {product}")
        gov = entry.governance
        sha = src.resolve(gov.org, gov.repo, gov.ref)
        text = src.read(gov.org, gov.repo, "catalog.yaml", sha, optional=True)
        targets[did] = {"repo": gov.full_name, "base": sha, "initial": text is None, "product": product}
    if text is None:
        path = f"{DOMAINS_DIR}/{did}/catalog.yaml"
        text = src.read(ptr.org, ptr.repo, path, est["sha"], optional=True)
    if text is not None:
        catalogs[did] = _mapping_catalog(text, did)


def redraft_inputs(services, workspace: str, accepted: dict):
    """Keep the reviewed assignments even when one owner's catalog cannot be used."""
    ptr = estate_of(services.settings, workspace)
    if not ptr:
        domains = list(accepted.get("domains", {}).values())
        return component_map({"domains": domains}), accepted.get("catalogs", {}), {}, {}, {}, {}
    est = read_estate(services, workspace)
    if est["workspace"] != workspace:
        raise EstateError("The domain map belongs to another workspace")
    catalogs: dict = {}
    targets: dict = {}
    staging: dict = {}
    held = {}
    for d in est["domains"]:
        try:
            _domain_input(services, workspace, ptr, est, d, catalogs, targets, staging)
        except Exception as exc:  # noqa: BLE001 - isolate a single unreadable domain
            did = d["id"]
            held[did] = str(exc) or type(exc).__name__
            targets.pop(did, None)
            staging.pop(did, None)
    return component_map(est), catalogs, targets, est, staging, held


def mapping_base(services, ptr) -> str:
    """Start the proposal on the current destination branch, even if governance pins another ref."""
    if services.settings.governance_source == "github":
        return services.github.head_sha(repo=ptr.full_name)
    return services.governance.source.resolve(ptr.org, ptr.repo, ptr.ref)


def pending_catalog(gh, repo: str, domain: str) -> dict | None:
    pattern = rf"valxel/ESTATE-MAP-\d+-{re.escape(domain)}"
    return next((pr for pr in gh.open_pull_requests(repo=repo)
                 if not pr.get("fork") and re.fullmatch(pattern, pr["branch"])), None)


def catalog_plan(services, state: dict, did: str, target: dict) -> tuple[dict, str]:
    """Preflight a single catalog without publishing anything."""
    entry = services.settings.registry.get(target["product"])
    repo = target["repo"]
    catalog = state["catalogs"][did]
    if (not entry or entry.workspace != state["workspace"] or entry.domain != did
            or entry.governance.full_name != repo or catalog.get("domain") != did):
        return {}, "Catalog destination changed"
    gov = entry.governance
    base = mapping_base(services, gov)
    src = services.governance.source
    if base != target["base"]:
        before = src.read(gov.org, gov.repo, "catalog.yaml", target["base"], optional=True)
        current = src.read(gov.org, gov.repo, "catalog.yaml", base, optional=True)
        if current != before:
            return {}, f"{repo}/catalog.yaml changed during review"
    branch = f"valxel/{state['mapping_id']}-{did}"
    pending = pending_catalog(services.github, repo, did) if state.get("mode") == "refresh" else None
    if pending and pending["branch"] != branch:
        return {}, f"Catalog awaiting review at {pending['url']}"
    return dict(repo=repo, base=base, branch=branch, title=f"{state['mapping_id']} — review {did} catalog",
                files={"catalog.yaml": yaml.safe_dump(catalog, sort_keys=False, allow_unicode=True)},
                body="Review corrections, source revisions and test links. Merging accepts the catalog only. "
                     "Business rules still require their own approval."), ""


def mapping_pr(gh, *, repo, branch, base, files, title, body) -> str:
    """Create one commit from the checked revision. Leave an existing review untouched on retry."""
    for pr in gh.open_pull_requests(repo=repo):
        if not pr.get("fork") and pr["branch"] == branch:
            return pr["url"]
    if not gh.commit_files(repo=repo, branch=branch, base=base, files=files, message=title):
        raise EstateError(f"{repo}/{branch} has independent edits")
    return gh.open_pr(repo=repo, branch=branch, title=title, files=sorted(files), labels=["valxel", "mapping"],
                      body=body)["url"]


def mapping_id(est: dict, domain: str, package: dict) -> str:
    """Bind approval to the package's component owners and product. Source pins stay on the package."""
    scope = set((package.get("scope") or {}).get("components") or [])
    scope.update(package.get("source_commits") or {})
    matches = [d for d in est["domains"] if d["id"] == domain]
    if len(matches) != 1 or not scope:
        return ""
    for d in est["domains"]:
        owned = scope.intersection(d.get("components") or [])
        if owned != (scope if d["id"] == domain else set()):
            return ""
    data = [domain, matches[0]["product"], sorted(scope)]
    return hashlib.sha256(json.dumps(data).encode()).hexdigest()


def released_package(services, workspace: str, est: dict, migration: dict) -> bool:
    """Only an exact reviewed package for this map can lift a draft's preparation hold."""
    domain = migration.get("domain")
    if (not domain or est["workspace"] != workspace or not migration.get("map_id")
            or mapping_id(est, domain, migration["package"]) != migration["map_id"]):
        return False
    pkg = migration["package"]
    program = migration["program"]
    if not all(re.fullmatch(r"[a-z0-9][a-z0-9-]*", v) for v in (program, pkg["id"])):
        return False
    ptr = estate_of(services.settings, workspace)
    path = f"{PROGRAMS_DIR}/{program}/packages/{pkg['id']}.yaml"
    try:
        text = services.governance.source.read(ptr.org, ptr.repo, path, est["sha"], optional=True)
        if text is None:
            return pkg.get("status") == "released" and not pkg.get("blocked_by")
        record = yaml.safe_load(text)
    except (yaml.YAMLError, OSError, ValueError):
        return False
    if not isinstance(record, dict) or record.get("blocked_by") or record.get("status") != "released":
        return False
    return bool(record.get("mapping_id") == migration["map_id"] and record.get("evidence")
                and all(record.get(k) == v for k, v in pkg.items() if k not in ("status", "blocked_by")))


def domain_entry(services, workspace: str, domain: str) -> dict:
    """One entry of the workspace's domain map."""
    for d in read_estate(services, workspace)["domains"]:
        if d["id"] == domain:
            return d
    raise EstateError(f"{workspace}'s domain map has no domain {domain}")


def to_set_up(services, workspace: str) -> list[dict]:
    """The domains raised above L0 with no product yet: each needs an inception to set it up."""
    if estate_of(services.settings, workspace) is None:
        return []
    return [d for d in read_estate(services, workspace)["domains"] if d["level"] != "L0" and not d.get("product")]


def setup_context(services, workspace: str, domain: str) -> tuple[dict, str]:
    """A raised domain to set up: its map entry, and what Estate Mapper found in its code (repos, catalog)
    as text for the agents. That text came from the customer's code, so callers wrap it as untrusted."""
    d = domain_entry(services, workspace, domain)
    if d.get("product"):
        raise EstateError(f"domain {domain} is already set up as {d['product']}")
    if d["level"] == "L0":
        raise EstateError(f"domain {domain} is at L0: its owners raise it before it's set up in the tool")
    ptr = estate_of(services.settings, workspace)
    src = services.governance.source
    sha = src.resolve(ptr.org, ptr.repo, ptr.ref)
    catalog = src.read(ptr.org, ptr.repo, f"{DOMAINS_DIR}/{domain}/catalog.yaml", sha, optional=True) or ""
    repos = [str(r.get("repo") or "") if isinstance(r, dict) else str(r) for r in d.get("repos") or []]
    deps = ", ".join(d.get("depends_on") or []) or "nothing"
    text = (f"Existing code for domain {domain} (raised to {d['level']}), as Estate Mapper read it.\n"
            f"Repos: {', '.join(repos) or 'none listed'}\nDepends on: {deps}\n"
            f"Purpose: {d.get('purpose') or 'not recorded'}\n\nCatalog:\n{catalog[:20000] or 'none recorded'}")
    return d, text


def architects(services, workspace: str) -> list[str]:
    """Who approves the workspace's programs (G1-P) and its domain map."""
    return read_estate(services, workspace)["architects"]


# --------------------------------------------------------------------------- the check


def check(services) -> list[dict]:
    """Where the registry and the domain maps disagree, one finding per problem:
    needs_estate (two or more domains, no estate), unreadable (the estate repo can't be read),
    no_domain (a registry line in an estate's workspace names no map entry), not_in_map (it names
    one that isn't there), org_differs, not_registered (a map entry names a product the registry
    doesn't have in that workspace), needs_setup (a domain raised above L0 with no product yet)."""
    settings = services.settings
    out: list[dict] = []
    for ws in sorted({e.workspace for e in settings.registry.values()} | set(settings.workspaces)):
        products = domains_in(settings, ws)
        if estate_of(settings, ws) is not None:
            out += _check_estate(services, ws, products)
        elif len(products) > 1:
            out.append(
                {
                    "workspace": ws,
                    "kind": "needs_estate",
                    "detail": f"{len(products)} domains ({', '.join(products)}) and no estate",
                }
            )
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
            out.append(
                {
                    "workspace": ws,
                    "kind": "no_domain",
                    "product": pid,
                    "detail": f"{pid}'s registry line names no domain map entry",
                }
            )
        elif mapped is None:
            out.append(
                {
                    "workspace": ws,
                    "kind": "not_in_map",
                    "product": pid,
                    "detail": f"{pid} names domain {e.domain!r}, which isn't in {est['repo']}",
                }
            )
        elif mapped["org"] and mapped["org"] != e.governance.org:
            out.append(
                {
                    "workspace": ws,
                    "kind": "org_differs",
                    "product": pid,
                    "detail": f"{pid} is in {e.governance.org}; its map entry says {mapped['org']}",
                }
            )
    for d in est["domains"]:
        pid = d["product"]
        if pid and (pid not in settings.registry or settings.registry[pid].workspace != ws):
            out.append(
                {
                    "workspace": ws,
                    "kind": "not_registered",
                    "domain": d["id"],
                    "detail": f"domain {d['id']} names product {pid}, which isn't registered in {ws}",
                }
            )
        elif not pid and d["level"] != "L0":
            out.append(
                {
                    "workspace": ws,
                    "kind": "needs_setup",
                    "domain": d["id"],
                    "detail": f"domain {d['id']} is raised to {d['level']} and isn't set up in the tool yet",
                }
            )
    return out


def describe(findings: list[dict]) -> str:
    return "\n".join(f"- {f['workspace']}: {f['detail']}" for f in findings)


# --------------------------------------------------------------------------- creating one


def creation_files(
    settings,
    workspace: str,
    *,
    name: str,
    architects: list[str],
    domains: list[dict] | None = None,
    catalogs: dict[str, dict] | None = None,
) -> dict[str, str]:
    """The new estate repo's first files: estate.yaml, and a map entry for each domain: those the
    registry has in the workspace (delivered domains), and those Estate Mapper drafted (`domains`, at L0,
    with their catalogs beside them until each domain has a governance repo of its own)."""
    files = {
        ESTATE_FILE: yaml.safe_dump(
            {"name": name, "workspace": workspace, "architects": list(architects)}, sort_keys=False, allow_unicode=True
        ),
        "CODEOWNERS": "".join(f"* {_owner(a)}\n" for a in architects[:1])
        + "".join(f"/{d}/ {_owner(a)}\n" for d in (DOMAINS_DIR, PROGRAMS_DIR) for a in architects),
    }
    by_id: dict[str, dict] = {}
    for d in domains or []:
        if _ID.match(str(d.get("id") or "")):
            by_id[d["id"]] = {**d, "level": d.get("level") or "L0"}
    for pid in domains_in(settings, workspace):
        e = settings.registry[pid]
        did = e.domain or domain_id(pid)
        by_id[did] = {
            **by_id.get(did, {}),
            "id": did,
            "name": by_id.get(did, {}).get("name") or pid,
            "org": e.governance.org,
            "product": pid,
            "owners": by_id.get(did, {}).get("owners") or [f"{e.governance.org}/product-owners"],
        }
    for did, d in sorted(by_id.items()):
        files[f"{DOMAINS_DIR}/{did}.yaml"] = render_domain(d)
        if cat := (catalogs or {}).get(did):
            files[f"{DOMAINS_DIR}/{did}/catalog.yaml"] = yaml.safe_dump(cat, sort_keys=False, allow_unicode=True)
    return files


def _owner(who: str) -> str:
    """A CODEOWNERS owner: a team or login (@org/team), or a workspace group, which GitHub can't name."""
    return f"@{who}" if not who.startswith("group:") else f"# {who}"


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


def create(
    services,
    workspace: str,
    org: str,
    *,
    name: str,
    architects: list[str],
    by: str,
    registry_repo: str = "",
    repo: str = DEFAULT_REPO,
    domains: list[dict] | None = None,
    catalogs: dict[str, dict] | None = None,
    backed_by: str = "",
) -> dict:
    """Create a workspace's estate: the estate repo, a pull request with its first files, and a
    pull request adding it to the tool's registry. Each step is recorded; a failed one doesn't stop
    the others, and running it again skips what's done.

    `backed_by` is the thread whose approval stands behind it (a mapping's domain map gate, or an
    inception's product gate): the provisioning worker creates the repo only against that approval
    (security S4). Without it (an operator's `valxel estate create`), the GitHub client it's given
    creates the repo."""
    settings, gh = services.settings, services.github
    if not domains_in(settings, workspace) and not domains:
        raise EstateError(f"No products are registered in {workspace}, and no mapped domains were given")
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

    description = f"{name}: estate governance (domain map, programs, architects)"
    queued = getattr(services.provisioner, "create_estate_repo", None) if backed_by else None
    step(
        "estate_repo",
        lambda: {
            "repo": full,
            "result": queued(workspace=workspace, repo=full, description=description, backed_by=backed_by)
            if callable(queued)
            else gh.create_repo(repo=full, template=None, private=True, description=description),
        },
    )
    files = creation_files(settings, workspace, name=name, architects=architects, domains=domains, catalogs=catalogs)
    branch = f"valxel/estate-{workspace}"

    def estate_pr() -> dict:
        for path, content in files.items():
            gh.put_file(repo=full, branch=branch, path=path, content=content, message=f"Estate: {path}")
        pr = gh.open_pr(
            repo=full,
            branch=branch,
            title=f"The estate of {workspace}",
            files=sorted(files),
            labels=["valxel", "estate"],
            body=(
                f"Starts {name}'s estate (requested by {by}): who approves its programs and domain map, "
                f"and a domain map entry for each domain {workspace} has now. Merge, then merge the "
                "registry pull request."
            ),
        )
        return {"url": pr["url"], "repo": full, "files": sorted(files)}

    step("estate_pr", estate_pr)

    def registry_pr() -> dict:
        if not registry_repo:
            return {
                "skipped": True,
                "why": "VALXEL_REGISTRY_REPO isn't set: add the workspace's estate entry to "
                "the registry yourself",
                "text": add_workspace("", workspace, org, repo, products=domains_in(settings, workspace)),
            }
        current = gh.get_file(repo=registry_repo, path="registry.yaml", ref="") or ""
        rbranch = f"valxel/estate-{workspace}"
        gh.put_file(
            repo=registry_repo,
            branch=rbranch,
            path="registry.yaml",
            content=add_workspace(current, workspace, org, repo, products=domains_in(settings, workspace)),
            message=f"The estate of {workspace}",
        )
        pr = gh.open_pr(
            repo=registry_repo,
            branch=rbranch,
            title=f"Register {workspace}'s estate",
            files=["registry.yaml"],
            labels=["valxel", "estate"],
            body=(
                f"Names {full} as {workspace}'s estate and links each of its products to its domain map "
                "entry. Merge after the estate pull request; the tool picks it up within a minute."
            ),
        )
        return {"url": pr["url"], "repo": registry_repo}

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
