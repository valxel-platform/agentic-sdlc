"""What the product gate's approval creates: the product's governance record and its registry entry,
each as a pull request, so the platform owners review the setup before it takes effect.

    <org>/<prefix>governance     product.yaml, constitution.md, context.md, CODEOWNERS,
                                 architecture/brief.md, architecture/product-architecture.md,
                                 architecture/overview.md, architecture/decisions/ADR-<PID>-<n>.md,
                                 architecture/diagrams/*.drawio (draw.io products),
                                 roadmap/goals.yaml, roadmap/initiatives/<PID>-INI-<n>.md
    the deployment's registry    registry.yaml gains the product's line (VALXEL_REGISTRY_REPO)

Once both merge (the tool reads its registry within a minute), the product is like any other: the Roadmap page
shows its initiatives with their candidate features to start, and each feature creates the repos
the product architecture names when its design passes G4. An existing product gets one pull
request to its own governance repo instead (the architecture, the brief and its roadmap).

Every step is safe to repeat; a failure is recorded and the rest carries on.
"""

from __future__ import annotations

import os
import re
from datetime import datetime, timezone

import yaml

from ..knowledge import proposals
from ..outcomes import stub_from_measure
from ..roadmap.record import render_initiative
from . import Vision, formats
from .formats import ids  # the core's; delivery's provisioning queue reads it too

TEAMS = {"g1": "product-owners", "g2": "product-owners", "g3": "design", "g4": "architects",
         "g5": "tech-leads", "security": "security", "g6": "release-managers"}
BRANCH = "valxel/inception"


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def product_yaml(vision: Vision, brief: str) -> str:
    from .. import capacity, environments

    i = ids(brief)
    tier = capacity.tier(brief)[0] or 3
    org, pid = i["org"], i["product_id"]
    approvers = {gate: [f"{org}/{team}"] for gate, team in TEAMS.items()}
    approvers["traceability"] = [f"{org}/product-owners", f"{org}/qa"]
    doc = {
        "product_id": pid, "name": vision.name, "constitution": "constitution.md", "context": "context.md",
        "depends_on": [],
        "runtime": {"openchoreo_project": pid.lower(), "pipeline": ["dev", "staging", "production"],
                    **environments.runtime_entry(pid, tier, environments.default_mode(), _today()),
                    **_runtime_cloud(vision)},
        # A first-year envelope spread over its features: the per-feature ceiling starts at a tenth of it.
        "budget_usd": max(50, round(i["budget_usd"] / 10)),
        "repos": [],
        "repo_prefix": i["prefix"],  # the first features propose the repos the architecture names
        "approvers": approvers,
        "high_risk_paths": ["src/auth/", "migrations/"],
    }
    head = (f"# {vision.name} governance manifest, read by the Valxel SDLC tool.\n"
            "# Written from the product brief approved at the product gate; changes are pull requests.\n"
            "# Repos are added here as features create them (the product architecture lists them).\n")
    return head + yaml.safe_dump(doc, sort_keys=False, allow_unicode=True)


def _runtime_cloud(vision: Vision) -> dict:
    """runtime.cloud (and, for a product that shares, the workspace's clusters as its data planes),
    when the accounts are known (cloud/onboarding.py, resolve_cloud)."""
    from ..cloud import onboarding

    c = vision.cloud or {}
    accounts = c.get("accounts") or {}
    if not (c.get("provider") and c.get("region") and all(accounts.get(k) for k in onboarding.PLANES)):
        return {}
    placement = c.get("placement") or "dedicated"
    out: dict = {"cloud": onboarding.runtime_cloud(c["provider"], accounts, c["region"], placement)}
    if placement == "shared" and c.get("workspace"):
        out["cloud"]["workspace"] = c["workspace"]
        out["data_planes"] = {k: onboarding.shared_plane(c["workspace"], k) for k in onboarding.PLANES}
    return out


def resolve_cloud(services, vision: Vision, brief: str) -> tuple[Vision, dict | None]:
    """A product that shares gets its workspace's two accounts, unless its brief puts it in a data
    class that never shares (PHI, payments): then it needs accounts of its own, and the product gate
    waits for them. Returns the vision to set up with, and a step saying why, when it changed."""
    from dataclasses import replace

    from ..cloud import onboarding

    c = dict(vision.cloud or {})
    if c.get("placement") != "shared":
        return vision, None
    dc = ids(brief)["data_class"]
    noun = onboarding.noun(c.get("provider", ""))
    if onboarding.needs_dedicated(dc):
        why = (f"{dc} data never shares clusters: the product needs two {noun}s of its own. Set runtime.cloud in "
               "product.yaml (placement: dedicated) and connect them; the product gate waits for them")
        return (replace(vision, cloud={"provider": c.get("provider"), "placement": "dedicated", "later": True}),
                {"step": "cloud_placement", "ok": True, "skipped": True, "why": why})
    ws = vision.workspace or f"wrkspc-{ids(brief)['product_id'].lower()}"
    wsx = getattr(services, "workspaces", None)
    shared = onboarding.shared_accounts((wsx.get(ws) if wsx is not None else None) or {})
    if not shared:
        why = (f"{ws} has no shared {noun}s yet: an admin sets them in the workspace's settings, then "
               "`valxel environments --product` carries on")
        return (replace(vision, cloud={**c, "workspace": ws, "later": True}),
                {"step": "cloud_placement", "ok": True, "skipped": True, "why": why})
    return replace(vision, cloud={**c, **shared, "workspace": ws}), None


def constitution_md(vision: Vision, brief: str) -> str:
    i = ids(brief)
    pid = i["product_id"]
    articles = [f"- **{pid}-1** Every goal in roadmap/goals.yaml is measured as its brief says, and the measure is "
                "reported after each release that moves it. (Policy)"]
    if i["data_class"] in ("phi", "payments"):
        articles.append(f"- **{pid}-2** {i['data_class'].upper() if i['data_class'] == 'phi' else 'Payment'} data is "
                        "read and changed only by the components the product architecture names, and every read or "
                        "change is audited. (Policy, Test)")
    for n, c in enumerate(formats.bullets(brief, "Compliance"), len(articles) + 1):
        if not c.lower().startswith("none"):
            articles.append(f"- **{pid}-{n}** {c} (Policy)")
    return (f"---\nname: {pid.lower()}\nversion: 0.1.0\n---\n# {vision.name} constitution\n\n"
            "Starter draft from the product brief. The product council adds and changes articles by pull request.\n\n"
            + "\n".join(articles) + "\n")


def context_md(vision: Vision, brief: str, architecture: str) -> str:
    from ..agents.parse import section

    users = "\n".join(f"- {u['id']}: {u['who']}" for u in formats.users(brief))
    comps = "\n".join(f"- {c['name']} ({'new kind, on the ' + c['role'] + ' template' if c.get('new') else c['role']}):"
                      f" {c['does']}" for c in formats.components(architecture) if c.get("name"))
    return (f"# {vision.name}\n\n{section(brief, 'Problem')}\n\n## Users\n\n{users}\n\n## Components\n\n{comps}\n\n"
            "The product architecture (architecture/product-architecture.md) is the reference for every feature's "
            "design; a design that departs from it proposes an amendment with an ADR.\n")


def goals_yaml(brief: str) -> tuple[str, dict]:
    pid = ids(brief)["product_id"]
    rows, mapping = [], {}
    for n, g in enumerate([g for g in formats.goals(brief) if g.get("id")], 1):
        gid = f"GOAL-{pid}-{n}"
        mapping[g["id"]] = gid
        # Entered by hand until someone wires a query (valxel_sdlc.outcomes): measurable from day one.
        rows.append({"id": gid, "title": g["goal"], "measure": g["measure"], "period": "",
                     "metric": stub_from_measure(g["measure"])})
    return yaml.safe_dump({"goals": rows}, sort_keys=False, allow_unicode=True), mapping


def initiative_files(brief: str, roadmap: str, approved_by: str, launch: dict | None = None) -> dict[str, str]:
    """Each initiative's record. The first is the launch: its date and must-have features as the
    product gate approved them (T-100)."""
    launch = launch or {}
    pid = ids(brief)["product_id"]
    _, goal_ids = goals_yaml(brief)
    out = {}
    for n, ini in enumerate([i for i in formats.initiatives(roadmap) if i.get("id")], 1):
        iid = f"{pid}-INI-{n}"
        goals = [goal_ids.get(g, g) for g in ini["goals"]]
        record = {"id": iid, "title": ini["title"], "goal": goals[0] if goals else "", "horizon": ini["horizon"],
                  "status": "approved", "budget_usd": ini["budget_usd"], "lanes": [pid],
                  # The first is the launch; later ones ship each feature at G6 unless given a release.
                  "release_model": "launch" if n == 1 else "each",
                  "owner": "", "scope": "product", "approved_by": approved_by, "approved_at": _today()}
        must = set(launch.get("must") or []) if n == 1 else set()
        if n == 1 and launch.get("target_date"):
            record["target_date"] = launch["target_date"]
        after = ", ".join(f"{pid}-INI-{a.split('-')[-1]}" for a in ini["after"]) or "none"
        body = (f"## Outcome\n\nMoves {', '.join(goals) or 'the product goals'}. Comes after: {after}.\n\n"
                "## Candidate features\n\n"
                + "\n".join(f"- {f['title']}{' (must)' if f['title'] in must else ''}: {f['does']} "
                            f"(builds {', '.join(f['builds'])})"
                            for f in ini["features"] if f.get("title")) + "\n")
        out[f"roadmap/initiatives/{iid}.md"] = render_initiative(record, body=body)
    return out


def capacity_file(brief: str, architecture: str, plat: dict | None) -> str:
    """runtime/capacity.yaml from the approved documents ('' when the plan has no components)."""
    from .. import capacity

    plat = plat or {}
    p = capacity.plan(brief, architecture, plat.get("capacity"), plat.get("catalog") or {},
                      data_class=formats.data_class(brief)[0] or "general")
    return capacity.capacity_yaml(p, ids(brief)["product_id"]) if p["components"] else ""


def recorded_decisions(services, product_id: str) -> set[str]:
    """The ids and file names taken in an existing product's architecture record, at its governance
    repo's current head. Raises when the record can't be read."""
    from ..knowledge.record import parse_adr

    gov, src = services.settings.entry(product_id).governance, services.governance.source
    sha = src.resolve(gov.org, gov.repo, gov.ref)
    taken = set()
    for path in src.list(gov.org, gov.repo, "architecture/decisions", sha):
        adr = parse_adr(src.read(gov.org, gov.repo, path, sha) or "", path)
        taken |= {path.rsplit("/", 1)[-1].removesuffix(".md"), *([adr["id"]] if adr else [])}
    return taken


def recorded_rules(services, product_id: str) -> dict[str, dict]:
    """An existing product's rules. Raises when one can't be read: its number must not be given out again."""
    from ..knowledge.rules import parse_rule

    gov, src = services.settings.entry(product_id).governance, services.governance.source
    sha = src.resolve(gov.org, gov.repo, gov.ref)
    texts = {path: src.read(gov.org, gov.repo, path, sha) or ""
             for path in src.list(gov.org, gov.repo, "rules", sha) if path.endswith((".yaml", ".yml"))}
    return {r["id"]: {**r, "text": text} for path, text in texts.items() for r in [parse_rule(text, path)]}


def decision_clashes(services, vision: Vision, architecture: str) -> list[str]:
    """Founding ADRs whose number the product's record has taken, read again just before setup writes."""
    if not vision.existing:
        return []
    taken = recorded_decisions(services, vision.product_id)
    return sorted({a["id"] for a in formats.adrs(architecture)} & taken)


def decision_files(architecture: str) -> dict[str, str]:
    """The approved architecture's founding ADRs as records, where features read decisions and cite them."""
    from ..knowledge.record import render_adr

    repos = [c["repo"] for c in formats.components(architecture) if c.get("repo")]
    out = {}
    for a in formats.adrs(architecture):
        if not a["id"]:
            continue
        decision, alternatives, consequences = formats.adr_parts(a["text"])
        out[f"architecture/decisions/{a['id']}.md"] = render_adr(
            {"id": a["id"], "title": decision[:120], "status": "accepted", "date": _today(), "repos": repos},
            context="Decided at product inception. See architecture/product-architecture.md.", decision=decision,
            alternatives=alternatives, consequences=consequences or "See architecture/product-architecture.md.")
    return out


def rule_files(brief: str, approved_by: str, have: dict[str, dict] | None = None) -> dict[str, str]:
    """The rules the brief states, as BR-<product id>-<n>, numbered after the ones the product has (`have`)."""
    from ..knowledge.rules import mark_superseded, parse_rule, render_rule

    pid, have = ids(brief)["product_id"], have or {}
    stated = {" ".join(r["statement"].split()).rstrip(".") for r in have.values()}
    n = max((int(m[1]) for i in have if (m := re.fullmatch(rf"BR-{pid}-(\d+)", i))), default=0)
    refused = {proposals.same_words(a["statement"]) for a in proposals.outcome(brief, "")}  # dropped, or still open
    new = {r["statement"].rstrip("."): r for r in proposals.results(brief, "Business rules")
           if not r["statement"].lower().startswith("none") and proposals.same_words(r["statement"]) not in refused}
    files = {f"rules/BR-{pid}-{k}.yaml": render_rule(
        {"id": f"BR-{pid}-{k}", "statement": b, "why": new[b]["why"], "area": new[b]["area"], "supersedes": new[b]["replaces"]}, feature_id="",
        capabilities=[], repos=[], owner="product", approved={"by": approved_by, "at": _today(), "gate": "product"})
        for k, b in enumerate([b for b in new if b not in stated], n + 1)}
    for path, text in list(files.items()):  # the owner said it replaces one: that one stops holding
        for old in (have[i] for i in parse_rule(text, path)["supersedes"] if i in have):
            files[old["path"]] = mark_superseded(old["text"], path.rsplit("/", 1)[-1].removesuffix(".yaml"))
    return files


def overview_md(vision: Vision, architecture: str) -> str:
    """The current design, as features first read it. Each release logs its changes here (knowledge.writeback)."""
    from ..agents.parse import section

    parts = "".join(f"\n## {h}\n\n{body}\n" for h in ("Context", "Components", "NFRs")
                    if (body := section(architecture, h).strip()))
    return (f"# {vision.name}: architecture overview\n\nFrom the approved product architecture "
            f"(architecture/product-architecture.md).\n{parts}")


def governance_files(vision: Vision, brief: str, architecture: str, roadmap: str, approved_by: str,
                     research: str = "", plat: dict | None = None, launch: dict | None = None,
                     rules: dict[str, dict] | None = None) -> dict[str, str]:
    i = ids(brief)
    goals, _ = goals_yaml(brief)
    sized = capacity_file(brief, architecture, plat)
    files = {
        **({"runtime/capacity.yaml": sized} if sized else {}),
        "architecture/brief.md": brief,
        "architecture/product-architecture.md": architecture,
        **decision_files(architecture),
        **rule_files(brief, approved_by, rules),
        "roadmap/goals.yaml": goals,
        **initiative_files(brief, roadmap, approved_by, launch),
        **({"architecture/research.md": research} if research else {}),
    }
    if not vision.existing:
        from ..design_record import starter_files

        files |= starter_files()  # the design record starts here; releases add screens and components
        files |= {"product.yaml": product_yaml(vision, brief), "constitution.md": constitution_md(vision, brief),
                  "context.md": context_md(vision, brief, architecture),
                  "architecture/overview.md": overview_md(vision, architecture),
                  "CODEOWNERS": f"* @{i['org']}/product-owners\n"}
    return files


def starter_contracts(services) -> dict[str, str]:
    """A new product's contracts (audit records, product-event and flag-cohort lines), copied from
    the platform's as a starting point. From then on they're the product's: it changes them in its
    governance repo, and its components are held to its copy, never the platform's."""
    from ..repo_files import contracts_for, managed_content

    out = {}
    for path, source in contracts_for(services.settings.repos, None).items():
        try:
            text = managed_content(services.github, source)
        except Exception:  # noqa: BLE001 - the product can add it later
            text = None
        if text:
            out[path] = text
    return out


def registry_line(brief: str, workspace: str = "", domain: str = "") -> str:
    """The product's registry entry: in the workspace that started it (sign-up), or a workspace of its own.
    In a workspace with an estate it names its domain map entry (valxel_sdlc.estate)."""
    i = ids(brief)
    ws = workspace or f"wrkspc-{i['product_id'].lower()}"
    return (f"  {i['product_id']}: {{ kind: product, org: {i['org']}, repo: {i['prefix']}governance, ref: main, "
            f"data_class: {i['data_class']}, workspace: {ws}" + (f", domain: {domain}" if domain else "") + " }")


def add_to_registry(text: str, line: str) -> str:
    """registry.yaml with the product's line at the end of `products:` (unchanged if present)."""
    pid = line.strip().split(":", 1)[0]
    lines = text.rstrip("\n").splitlines()
    if any(ln.strip().startswith(f"{pid}:") for ln in lines):
        return text
    try:
        start = next(n for n, ln in enumerate(lines) if ln.rstrip() == "products:")
    except StopIteration:
        return text.rstrip("\n") + "\n\nproducts:\n" + line + "\n"
    end = start + 1
    while end < len(lines) and (lines[end].startswith(" ") or not lines[end].strip()):
        end += 1
    while end - 1 > start and not lines[end - 1].strip():
        end -= 1
    return "\n".join(lines[:end] + [line] + lines[end:]) + "\n"


def run(services, vision: Vision, *, brief: str, architecture: str, roadmap: str, approved_by: str,
        thread_id: str, registry_repo: str | None = None, research: str = "", launch: dict | None = None) -> dict:
    """Open the pull requests that record the approved product. Returns what was done, step by step."""
    gh = services.github
    i = ids(brief)
    steps: list[dict] = []
    try:
        from .run import platform

        plat = platform(services)
    except Exception:
        plat = {}
    vision, placed = resolve_cloud(services, vision, brief)
    if placed:
        steps.append(placed)
    files = governance_files(vision, brief, architecture, roadmap, approved_by, research, plat, launch,
                             recorded_rules(services, vision.product_id) if vision.existing else None)
    if not vision.existing:
        files.update(starter_contracts(services))
    from .diagrams import drawio_files

    files.update(drawio_files(services, vision, architecture))

    def step(name: str, fn) -> dict:
        try:
            out = {"step": name, "ok": True, **(fn() or {})}
        except Exception as exc:  # recorded; the rest still runs
            out = {"step": name, "ok": False, "error": f"{type(exc).__name__}: {exc}"}
        steps.append(out)
        return out

    if vision.existing:
        gov = services.settings.entry(vision.product_id).governance.full_name
    else:
        gov = i["governance_repo"]
        description = f"{vision.name}: governance (product.yaml, constitution, roadmap, architecture)"
        queued = getattr(services.provisioner, "create_governance_repo", None)  # security S4: the worker creates it
        step("governance_repo", lambda: {"repo": gov, "result": queued(
            product_id=i["product_id"], repo=gov, private=False, description=description, inception_id=thread_id)
            if callable(queued) else gh.create_repo(repo=gov, template=None, private=False, description=description)})

    if not vision.existing:
        sec = i["security_repo"]
        sec_description = (f"{vision.name}: security (security.yaml: who may call whom in the mesh, clients "
                           "and scopes; reviewed by the product's security owners)")
        queued_sec = getattr(services.provisioner, "create_security_repo", None)
        from ..product_security import template as security_template

        step("security_repo", lambda: {"repo": sec, "result": queued_sec(
            product_id=i["product_id"], repo=sec, description=sec_description, inception_id=thread_id)
            if callable(queued_sec) else gh.create_repo(repo=sec, template=security_template(), private=True,
                                                        description=sec_description)})

    def governance_pr() -> dict:
        for path, content in files.items():
            gh.put_file(repo=gov, branch=BRANCH, path=path, content=content, message=f"{thread_id}: {path}")
        pr = gh.open_pr(repo=gov, branch=BRANCH, title=f"{thread_id}: {vision.name}", labels=["valxel", "inception"],
                        files=sorted(files),
                        body=(f"The product brief, architecture and roadmap approved by the product council "
                              f"({approved_by}).\n\nMerge to record them; "
                              + ("the registry pull request makes the tool read this repo." if not vision.existing
                                 else "the roadmap's initiatives then appear on the Roadmap page.")))
        return {"url": pr["url"], "repo": gov, "files": sorted(files)}

    step("governance_pr", governance_pr)

    if not vision.existing:
        from .. import estate

        registry_repo = registry_repo if registry_repo is not None else os.environ.get("VALXEL_REGISTRY_REPO", "")
        est = estate.estate_of(services.settings, vision.workspace) if vision.workspace else None
        starting = est is None and estate.needs_estate(services.settings, vision.workspace)
        domain = (vision.domain or estate.domain_id(i["product_id"])) if est is not None or starting else ""
        line = registry_line(brief, vision.workspace, domain)
        if starting:  # its second domain: the product gate approved the workspace's estate too (ADR 0016)
            def start_estate() -> dict:
                res = estate.create(
                    services, vision.workspace, vision.estate_org, name=f"{vision.workspace} estate",
                    architects=list(vision.architects) or [f"group:{vision.workspace}/architecture"],
                    by=approved_by, registry_repo=registry_repo, backed_by=thread_id,
                    domains=[{"id": domain, "name": vision.name, "org": i["org"], "product": i["product_id"],
                              "owners": [f"{i['org']}/product-owners"]}])
                if not res["ok"]:
                    raise RuntimeError("; ".join(f"{s['step']}: {s['error']}" for s in res["steps"] if not s["ok"]))
                return {"repo": res["estate_repo"], "steps": res["steps"]}

            step("estate", start_estate)
        if est is not None:  # the workspace's domain map gains the product before the registry does
            def domain_map_pr() -> dict:
                path = f"{estate.DOMAINS_DIR}/{domain}.yaml"
                entry = {"id": domain, "name": vision.name, "org": i["org"], "product": i["product_id"],
                         "owners": [f"{i['org']}/product-owners"]}
                if vision.domain:  # a mapped domain: its repos, dependencies and level stay as recorded
                    old = estate.domain_entry(services, vision.workspace, domain)
                    entry = {**old, "product": i["product_id"], "name": old.get("name") or vision.name,
                             "owners": old.get("owners") or entry["owners"]}
                text = estate.render_domain(entry)
                br = f"valxel/domain-{domain}"
                gh.put_file(repo=est.full_name, branch=br, path=path, content=text, message=f"{thread_id}: {path}")
                pr = gh.open_pr(repo=est.full_name, branch=br, title=f"Domain {domain}: {vision.name}", files=[path],
                                labels=["valxel", "inception"],
                                body=(f"Adds {vision.name} ({i['product_id']}) to {vision.workspace}'s domain map, "
                                      f"approved at its product gate by {approved_by}. Merge before the registry "
                                      "pull request."))
                return {"url": pr["url"], "repo": est.full_name, "domain": domain}

            step("domain_map_pr", domain_map_pr)

        def registry_pr() -> dict:
            # Its second domain: the estate first (created above when the inception named its org).
            estate.require_for_new_domain(services.settings, vision.workspace, vision.estate_org)
            if not registry_repo:
                return {"skipped": True, "line": line,
                        "why": "VALXEL_REGISTRY_REPO isn't set: add the line to the registry yourself"}
            current = gh.get_file(repo=registry_repo, path="registry.yaml", ref="") or ""
            gh.put_file(repo=registry_repo, branch=f"valxel/register-{i['product_id'].lower()}",
                        path="registry.yaml", content=add_to_registry(current, line),
                        message=f"Register {i['product_id']} ({thread_id})")
            pr = gh.open_pr(repo=registry_repo, branch=f"valxel/register-{i['product_id'].lower()}",
                            title=f"Register {i['product_id']}: {vision.name}", files=["registry.yaml"],
                            labels=["valxel", "inception"],
                            body=(f"Adds {i['product_id']} to the registry, reading {gov}.\n\nMerge after the "
                                  "governance pull request; the tool picks it up within a minute."))
            return {"url": pr["url"], "repo": registry_repo, "line": line}

        step("registry_pr", registry_pr)
        from .. import capacity, environments

        tier = capacity.tier(brief)[0] or 3
        zones = int(((plat.get("capacity") or capacity.DEFAULTS)["tiers"].get(tier) or {}).get("zones", 2))
        template = ""
        try:
            p = services.settings.platform
            folder = services.settings.platform_resources_path.rsplit("/", 1)[0]
            template = services.governance.source.read(p.org, p.repo, f"{folder}/openchoreo/clusters.yaml",
                                                       plat.get("sha") or p.ref, optional=True) or ""
        except Exception:
            template = ""
        steps.extend(environments.setup(services, product_id=i["product_id"], tier=tier, approver=approved_by,
                                        template=template, zones=zones, thread_id=thread_id,
                                        awake=(plat.get("capacity") or capacity.DEFAULTS).get("awake")
                                        or environments.AWAKE, mode=environments.default_mode(),
                                        cloud=_runtime_cloud(vision).get("cloud"),
                                        planes=_runtime_cloud(vision).get("data_planes")))
        teams = sorted({f"{i['org']}/{t}" for t in (*TEAMS.values(), "qa")})
        steps.append({"step": "teams", "ok": True, "skipped": True, "teams": teams,
                      "why": "The approver teams product.yaml names; an org admin creates any that are missing"})
    return {"product_id": i["product_id"], "governance_repo": gov, "steps": steps,
            "ok": all(s["ok"] for s in steps)}
