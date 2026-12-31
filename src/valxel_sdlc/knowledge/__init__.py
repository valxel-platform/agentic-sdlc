"""Design knowledge: what a product has already built and decided, given to every agent and
checked before G4, so new work builds on the existing design instead of reinventing it.

Git is the system of record (decisions and contracts live next to the code and change through
reviewed pull requests); the catalog says what is live and in flight; work trackers and diagram
tools are views, written by the pipeline, never read back as truth.
"""

from __future__ import annotations

import importlib
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from . import rules
from .contracts import semver
from .record import ADR_ID
from .selector import select

__all__ = ["KnowledgeConfig", "Knowledge", "load_knowledge", "render", "design_review", "select", "semver"]


@dataclass(frozen=True)
class KnowledgeConfig:
    sources: dict = field(default_factory=dict)  # name -> "module:Class"
    settings: dict = field(default_factory=dict)  # architecture_dir, openapi_paths, max_chars ...


def load_knowledge(path: Path) -> KnowledgeConfig | None:
    if not Path(path).exists():
        return None
    raw = yaml.safe_load(Path(path).read_text()) or {}
    return KnowledgeConfig(sources=dict(raw.get("sources") or {}), settings=dict(raw.get("settings") or {}))


class Knowledge:
    def __init__(self, cfg: KnowledgeConfig, services) -> None:
        self.cfg = cfg
        self.services = services
        self.sources = {}
        for name, dotted in cfg.sources.items():
            module, _, cls = dotted.partition(":")
            self.sources[name] = getattr(importlib.import_module(module), cls)(services)

    def collect(self, snap, only: tuple[str, ...] = ()) -> dict:
        """Plain data (it travels in checkpointed phase state). A source that fails reports its
        error instead of failing the phase; G4 shows what could not be read."""
        pack: dict = {"errors": {}, **({"selector": True} if self.cfg.settings.get("selector") else {})}
        for name, source in self.sources.items():
            if only and name not in only:
                continue
            try:
                pack[name] = source.collect(snap, self.cfg.settings)
            except Exception as exc:
                pack[name] = {}
                pack["errors"][name] = f"{type(exc).__name__}: {exc}"
        links = getattr(self.services, "knowledge_links", None)
        if self.cfg.settings.get("selector") and links is not None and not only:
            try:  # who calls whom and who builds what, among the products this one may see (knowledge/reach.py)
                pack["links"] = [{k: x[k] for k in ("type", "from_id", "to_id", "note")}
                                 for x in links.links([snap.product.product_id, *snap.dependencies])
                                 if x["type"] in ("calls", "implements")]
            except Exception as exc:  # noqa: BLE001 - named to the agent and at the gate, like any source
                pack["errors"]["links"] = f"{type(exc).__name__}: {exc}"
        return pack


# --------------------------------------------------------------------------- prompt


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: max(0, limit - 40)].rstrip() + "\n[... truncated]"


def render(pack: dict, max_chars: int = 12000) -> str:
    """The pack as a prompt section: rules, decisions and contracts first (they constrain), then the
    overview and the catalog. Bounded so a large record never crowds out the feature."""
    if not pack:
        return ""
    arch, apis, caps = pack.get("architecture") or {}, (pack.get("contracts") or {}).get("apis") or {}, pack.get("capabilities") or {}
    out = ["# Existing design (build on it; supersede a decision only with a new ADR that says so)"]
    if arch.get("repo"):
        out.append(f"Architecture record: {arch['repo']}@{str(arch.get('sha', ''))[:7]}")
    out += rules.render(pack)
    adrs = arch.get("adrs") or []
    if adrs:
        out.append("\n## Decisions (ADRs)")
        for a in sorted(adrs, key=lambda a: (a["status"] != "accepted", a["id"])):
            tail = f"; superseded by {a['superseded_by']}" if a.get("superseded_by") else ""
            repos = f" [{', '.join(r.split('/', 1)[-1] for r in a['repos'])}]" if a.get("repos") else ""
            out.append(f"- {a['id']} ({a['status']}{tail}): {a['title']}{repos}"
                       + (f"\n  {a['decision']}" if a["status"] == "accepted" and a.get("decision") else ""))
    for lane, dep in (arch.get("dependencies") or {}).items():
        accepted = [a for a in dep.get("adrs") or [] if a["status"] == "accepted"]
        if accepted:
            out.append(f"\n## Decisions of the {lane} lane this product depends on")
            out += [f"- {a['id']}: {a['title']}" for a in accepted]
    if apis:
        out.append("\n## API contracts (as merged on each repo's default branch)")
        for name, api in sorted(apis.items()):
            if api.get("version"):
                ops = ", ".join(api["operations"][:25]) + (" ..." if len(api["operations"]) > 25 else "")
                out.append(f"- {name}: {api.get('title') or 'API'} {api['version']} ({api['path']}): {ops}")
            else:
                out.append(f"- {name}: no OpenAPI document found" if api.get("missing") else
                           f"- {name}: contract unreadable ({api.get('error', 'unknown error')})")
    if caps.get("live") or caps.get("in_design"):
        out.append("\n## Capabilities")
        out += [f"- {c['id']} (live): {c['name']}" for c in caps.get("live", [])]
        for c in caps.get("in_design", []):
            changes = "; ".join(f"{x['repo'].split('/', 1)[-1]} -> {x['next']}" for x in c.get("contracts") or [])
            out.append(f"- {c['id']} (approved design, in flight: {c.get('feature', '')}): {c['name']}"
                       + (f"; changing {changes}" if changes else ""))
    rm = pack.get("roadmap") or {}
    if rm.get("goals") or rm.get("initiatives"):
        out.append("\n## Roadmap (goals and approved initiatives)")
        out += [f"- {g['id']}: {g['title']}" + (f" (measure: {g['measure']})" if g.get("measure") else "")
                for g in rm.get("goals", [])]
        for i in rm.get("initiatives", []):
            if i.get("status") in ("approved", "active"):
                out.append(f"- {i['id']} ({i.get('horizon', '?')}): {i['title']}, goal {i.get('goal') or '?'}")
    feats = (pack.get("features") or {}).get("features") or []
    if feats:
        out.append("\n## Features of this product (don't redo one; extend it)")
        for f in feats[-40:]:
            where = {"released": "released", "stopped": "stopped"}.get(f["status"], f"in progress, at {f.get('stage') or '?'}")
            out.append(f"- {f['feature_id']} ({where}): {f['title']}"
                       + (f" [{f['initiative_id']}]" if f.get("initiative_id") else ""))
    incs = (pack.get("incidents") or {}).get("incidents") or []
    if incs:
        out.append("\n## Recent production incidents (avoid repeating their causes)")
        out += [f"- {i['id']} ({i.get('severity')}, {i.get('status')}): {i['title']}"
                + (f". Cause: {i['cause']}" if i.get("cause") else "") for i in incs[:10]]
    if arch.get("overview"):
        out.append("\n## Architecture overview\n" + arch["overview"].strip())
    design = ""
    if "design" in pack:  # the design record, within the same bound (valxel_sdlc.design_record)
        from ..design_record import render as render_design

        design = render_design(pack["design"], max(0, max_chars // 3))
    return _cut("\n".join(out), max_chars - len(design)) + design + "\n"


# --------------------------------------------------------------------------- design review


def _contract_lines(hld: str) -> dict[str, str]:
    from ..agents.parse import bullets, section

    out = {}
    for b in bullets(section(hld, "Contracts")):
        name = b.split(":", 1)[0].strip()
        out[name] = b
    return out


_ARROW = re.compile(r"(v?\d+\.\d+(?:\.\d+)?)\s*(?:->|→)\s*(v?\d+\.\d+(?:\.\d+)?)")


_EXCEPTION = re.compile(r"^(.*?)\b(?:doesn.t|does not) apply\b[\s:.-]*(.*)$", re.I | re.S)


def _exception(bullet: str) -> tuple[list[str], str] | None:
    """'ADR-x doesn't apply: <why>' as (the decisions it is about, why). None when the bullet says
    anything else before it: then it is a citation."""
    m = _EXCEPTION.match(bullet)
    if not m or not (ids := ADR_ID.findall(m[1])):
        return None
    besides = re.sub(r"\([^)]*\)|\band\b|[\s*`,:;&]", "", ADR_ID.sub("", m[1]))
    return None if besides else (ids, m[2].strip())


def _not_current(ident: str, adr: dict | None) -> str:
    if not adr:
        return f"Builds on {ident}, which is not in the architecture record"
    if adr["status"] == "superseded":
        return (f"Builds on {ident}, which was superseded by {adr['superseded_by'] or 'a later ADR'}; "
                "build on the current decision or supersede it explicitly")
    return "" if adr["status"] == "accepted" else f"Builds on {ident}, which is {adr['status']}, not accepted"


def design_review(hld: str, pack: dict, feature_id: str = "") -> dict:
    """How an HLD relates to the existing design, for the evaluator and for G4 reviewers.

    findings  problems the architect must fix before G4 (deterministic)
    builds_on / supersedes / contracts / related / in_flight  what G4 shows
    """
    from ..agents.parse import bullets, parse_affected_repos, section

    arch = pack.get("architecture") or {}
    adrs = {a["id"]: a for a in arch.get("adrs") or []}
    for dep in (arch.get("dependencies") or {}).values():
        adrs.update({a["id"]: a for a in dep.get("adrs") or []})
    apis = (pack.get("contracts") or {}).get("apis") or {}
    affected = {r["name"] for r in parse_affected_repos(hld)}
    findings: list[str] = []

    # 1. The decisions it builds on must exist and be current.
    builds_on, not_applicable = [], []
    cited = bullets(section(hld, "Builds on"))
    accepted = [a for a in adrs.values() if a["status"] == "accepted"]
    if accepted and not cited:
        findings.append("HLD has no 'Builds on' section: list the existing ADRs this design relies on "
                        "(or '- None: <why>')")
    for b in cited:
        ids = ADR_ID.findall(b)
        if pack.get("selector") and (exception := _exception(b)):
            targets, why = exception
            wrong = [p for i in targets if (p := _not_current(i, adrs.get(i)))]
            if len(targets) > 1:
                wrong.append(f"{b!r} sets aside several decisions: write one decision per line, each with its reason")
            elif not why:
                wrong.append(f"{targets[0]} is said not to apply: say why ('- {targets[0]} doesn't apply: <why>')")
            findings += wrong
            if not wrong:
                not_applicable.append({"id": targets[0], "title": adrs[targets[0]]["title"], "why": why})
            continue
        if not ids and not b.lower().startswith("none"):
            findings.append(f"'Builds on' entry {b!r} names no ADR")
        for i in ids:
            a = adrs.get(i)
            if problem := _not_current(i, a):
                findings.append(problem)
            if a:
                builds_on.append({k: a[k] for k in ("id", "title", "status", "lane")})

    # 2. Overriding a decision is explicit: a new ADR that says "Supersedes ADR-x".
    supersedes = []
    for line in bullets(section(hld, "ADRs")):
        m = re.search(r"[Ss]upersedes\s+(ADR-[A-Z0-9-]+)", line)
        if not m:
            continue
        old = m.group(1).rstrip("-")
        new = (ADR_ID.findall(line) or [""])[0]
        a = adrs.get(old)
        if not a:
            findings.append(f"{new or 'An ADR'} supersedes {old}, which is not in the architecture record")
        elif a["status"] != "accepted":
            findings.append(f"{new or 'An ADR'} supersedes {old}, which is already {a['status']}")
        supersedes.append({"adr": new, "supersedes": old, "title": a["title"] if a else ""})

    # 3. Contract changes start from the version actually merged, and breaking ones need a migration.
    lines = _contract_lines(hld)
    contracts = []
    for repo in sorted(affected & set(apis)):
        api = apis[repo]
        current = api.get("version", "")
        line = lines.get(repo)
        if not current:
            contracts.append({"repo": repo, "current": "", "next": "", "breaking": False,
                              "note": "no OpenAPI document" if api.get("missing") else api.get("error", "")})
            continue
        if not line:
            findings.append(f"HLD changes {repo} but its Contracts section doesn't say what happens to its API "
                            f"(currently {current}); write '{repo}: {current} -> <next>, <change>' or 'unchanged'")
            continue
        if "unchanged" in line.lower():
            contracts.append({"repo": repo, "current": current, "next": current, "breaking": False, "note": line})
            continue
        m = _ARROW.search(line)
        if not m:
            findings.append(f"Contract change for {repo} must state the versions: '{current} -> <next>'")
            continue
        frm, to = m.group(1), m.group(2)
        if semver(frm) != semver(current):
            findings.append(f"HLD assumes {repo} is at {frm}, but its OpenAPI on the default branch is {current}")
        a, b = semver(current), semver(to)
        breaking = bool(a and b and b[0] > a[0])
        if a and b and b <= a:
            findings.append(f"Next version {to} of {repo} is not after the current {current}")
        if breaking and not section(hld, "Migration"):
            findings.append(f"{repo} {current} -> {to} is a breaking change: add a Migration section "
                            "(expand, migrate consumers, then contract) (VX-4)")
        contracts.append({"repo": repo, "current": current, "next": to, "breaking": breaking, "note": line})

    # 3b. Calls to an API: an operation its spec has, unless this design changes that API (api_contracts.py).
    from ..api_contracts import design_findings as api_calls

    findings += api_calls(hld, apis, {r for r, line in lines.items() if "unchanged" not in line.lower()})

    # 4. For reviewers: decisions on the repos this design touches that it doesn't mention.
    mentioned = {x["id"] for x in builds_on + not_applicable} | {s["supersedes"] for s in supersedes}
    related = [{k: a[k] for k in ("id", "title", "status")} for a in accepted
               if set(a["repos"]) & affected and a["id"] not in mentioned]
    if pack.get("selector"):  # the architect answers for each one too (ADR 0019): nobody read past a cut
        findings += [f"{a['id']} ({a['title']}) decides on a repo this design changes: cite it under Builds on, or "
                     f"write there '- {a['id']} doesn't apply: <why>'" for a in related]

    # 5. Other approved designs in flight that change the same APIs.
    in_flight = []
    for c in (pack.get("capabilities") or {}).get("in_design", []):
        if c.get("feature") == feature_id:
            continue
        clash = sorted({x["repo"] for x in c.get("contracts") or []} & {x["repo"] for x in contracts})
        if clash:
            in_flight.append({"feature": c.get("feature"), "title": c.get("name"), "repos": clash,
                              "contracts": c.get("contracts")})

    return {"findings": findings, "builds_on": builds_on, "supersedes": supersedes, "contracts": contracts,
            "not_applicable": not_applicable,
            "related": related, "in_flight": in_flight, "record": {"repo": arch.get("repo"), "sha": arch.get("sha")},
            "errors": dict(pack.get("errors") or {})}


def design_knowledge(services, snap) -> tuple[dict, str]:
    """The existing design as data (for checks and G4) and as a prompt section (for agents)."""
    kn = getattr(services, "knowledge", None)
    if kn is None:
        return {}, ""
    pack = kn.collect(snap)
    return pack, render(pack, int(kn.cfg.settings.get("max_chars", 12000)))

