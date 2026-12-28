"""Who must keep a rule or a decision (ADR 0021, section 1): one component, or the whole `product`.

The architect names it in the HLD, G4 approves it, and the release writes it. A record's `repos` are always the
repos it binds (none: the whole product), so whoever reads records needs nothing new. Without an owner a record
binds what it always did."""

from __future__ import annotations

import re

from ..agents.parse import adr_lines, hld_adrs, parse_new_repos, sections
from .rules import _ID, known, parse, recorded

PRODUCT = "product"
_NAME = r"[\w.-]+/[\w.-]+(?:/[\w.-]+)*"
_OWNER = re.compile(rf"{PRODUCT}|domain:[a-z0-9][a-z0-9-]*|{_NAME}")
_LINE = re.compile(rf"^- ({_ID})\s*:\s*(.*)$", re.M)


def valid(owner: str) -> bool:
    return bool(_OWNER.fullmatch(owner))


def repo_of(owner: str) -> str:
    return "/".join(owner.split("/")[:2]) if "/" in owner else ""


def reach(owner: str, repos: list[str]) -> list[str]:
    """The repos a record binds. The product's binds all of it, and so does a domain's until domains are read:
    never less than its owner said."""
    if not owner:
        return list(repos)
    return list(dict.fromkeys([repo_of(owner), *repos])) if "/" in owner else []


def _said(text: str) -> dict:
    """'<owner>[; also <repo>, <repo>] [(why)]' as {owner, also}."""
    owner, _, also = re.sub(r"\([^)]*\)|`", "", text).partition(";")
    others = re.sub(r"^\s*also\b", "", also).split(",")
    return {"owner": owner.strip(), "also": [x.strip() for x in others if x.strip()]}


def named(hld: str) -> dict[str, dict]:
    """Each rule and new decision the HLD names an owner for. One named differently twice is a `clash`: picking
    either would quietly narrow what the other said, so a section written twice is read twice."""
    text = "\n".join(sections(hld, "Rule owners")).replace("\u2010", "-").replace("\u2011", "-")
    adrs = [a for body in sections(hld, "ADRs") for a in adr_lines(body)]
    lines = [*_LINE.findall(text), *((a["id"], x) for a in adrs for x in a.get("owners") or [a.get("owner")])]
    said: dict[str, list[dict]] = {}
    for i, rest in lines:
        if rest is not None and (one := _said(rest)) not in said.setdefault(i, []):
            said[i].append(one)
    return {i: all_[0] if len(all_) == 1 else {"owner": "", "also": [], "clash": [x["owner"] for x in all_]}
            for i, all_ in said.items() if all_}


def wrong(said: dict, repos: set[str], components: set[str] | None) -> str:
    """Why this can't be recorded. `components`: the parts of repos the product's catalog.yaml names; None when
    it couldn't be read, and then no part can be checked."""
    if said.get("clash"):
        return f"it has more than one owner line ({' and '.join(said['clash'])}): keep one"
    if said["owner"] == PRODUCT and not said["also"]:
        return ""
    if repo_of(said["owner"]) in said["also"]:  # `repos` can't say both, so the rest of the repo would be dropped
        whole = repo_of(said["owner"])
        return f"it names both {said['owner']} and all of {whole}: the owner is the whole repo, or its part"
    return next((w for name in (said["owner"], *said["also"]) if (w := _misplaced(name, repos, components))), "")


def _misplaced(name: str, repos: set[str], components: set[str] | None) -> str:
    whole = repo_of(name) if re.fullmatch(_NAME, name) else ""
    checks = (
        (name == PRODUCT, "the whole product keeps it already: name nothing else beside 'product'"),
        (name.startswith("domain:"),
         f"{name}: this product has no domains yet, so name a component or 'product'"),
        (not whole, f"{name!r} isn't 'product' or a component, <org>/<repo>"),
        (whole not in repos, f"{name} isn't one of this product's repos"),
        (name != whole and components is None,
         f"{name} can't be checked: the product's catalog.yaml couldn't be read"),
        (name != whole and name not in (components or ()), f"{name} isn't a component in the product's catalog.yaml"))
    return next((why for bad, why in checks if bad), "")


def parts(pack: dict) -> set[str] | None:
    found = (pack.get("architecture") or {}).get("components")
    return None if found is None else set(found)


def decide(hld: str, repos: set[str], components: set[str] | None) -> dict:
    """What approving G4 approves, checked once: other features and the release both use this. An owner that
    doesn't hold is `refused` with the reason, and its record keeps the binding it had."""
    said = named(hld)
    why = {i: w for i, s in said.items() if (w := wrong(s, repos, components))}
    return {"owners": {i: s for i, s in said.items() if i not in why}, "refused": why}


def lost(record: dict, repos: set[str], components: set[str] | None) -> str:
    """Why a recorded owner can't be placed any more, or never could: it would bind nothing, unseen."""
    if "/" not in record["owner"]:
        return ""
    return wrong({"owner": record["owner"], "also": [r for r in record["repos"] if r != repo_of(record["owner"])]},
                 repos, components)


def product_repos(snap, hld: str) -> set[str]:
    return {r.name for r in snap.product.repos} | {r["name"] for r in parse_new_repos(hld)}


def review(hld: str, prd: str, pack: dict, repos: set[str]) -> list[dict]:
    """A row for each new rule and decision, and for each rule the spec relies on that nobody owns: `problem`
    is what the architect has to fix, `gap` what a person should know."""
    from ..agents.parse import parse_affected_repos

    owners, spec = named(hld), parse(prd)
    changed, had = {r["name"] for r in parse_affected_repos(hld)}, known(pack)
    rows = []
    new = [(r["id"], r["statement"], r["supersedes"]) for r in spec["rules"]] + [
        (a["id"], a["title"], []) for a in hld_adrs(hld)]
    for i, title, old in new:
        row = {"id": i, "title": title, "owner": "", "also": [], "problem": "", "gap": "", "evidence": ""}
        if said := owners.get(i):
            row |= said | {"problem": wrong(said, repos, parts(pack))}
            if "/" in said["owner"] and not row["problem"]:
                row["evidence"] = "changed by this design" if repo_of(said["owner"]) in changed else (
                    "not changed by this design")
            before = {had[x]["owner"] for x in old if had.get(x, {}).get("owner")} - {said["owner"]}
            if before:
                was = f"the rule it replaces was {', '.join(sorted(before))}'s"
                row["evidence"] = "; ".join(x for x in (row["evidence"], was) if x)
        else:
            row["gap"] = "no owner: it will bind every repo this design changes"
        rows.append(row)
    for i in dict.fromkeys(spec["relies_on"]):
        if (r := recorded(pack).get(i)) and not r.get("owner"):
            where = ", ".join(x.split("/", 1)[-1] for x in r["repos"]) or "the whole product"
            rows.append({"id": i, "title": r["statement"], "owner": "", "also": [], "problem": "", "evidence": "",
                         "gap": f"in the record without an owner: it binds {where}"})
    for i in owners.keys() - {r["id"] for r in rows}:
        where = "the first ADRs section has no decision" if i.startswith("ADR-") else "the spec has no new rule"
        rows.append({"id": i, "title": "", **owners[i], "problem": f"{where} with this id", "gap": "", "evidence": ""})
    return rows


def problems(hld: str, prd: str, pack: dict, repos: set[str]) -> list[str]:
    """What the architect has to fix: an owner that can't be recorded, or a new rule nobody owns."""
    form = "'- <id>: <org>/<repo>' or '- <id>: product'"
    return [f"Rule owners: {r['id']}: {r['problem']}" for r in review(hld, prd, pack, repos) if r["problem"]] + [
        f"Rule owners: say who keeps {r['id']} ({form})" for r in review(hld, prd, pack, repos)
        if r["gap"].startswith("no owner") and r["id"].startswith("BR-")]
