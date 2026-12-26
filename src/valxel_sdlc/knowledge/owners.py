"""Who must keep a rule or a decision (ADR 0021, section 1): one component, or the whole `product`.

The architect names it in the HLD, G4 approves it, and the release writes it. A record's `repos` are always the
repos it binds (none: the whole product), so whoever reads records needs nothing new. Without an owner a record
binds what it always did."""

from __future__ import annotations

import re

from ..agents.parse import hld_adrs, parse_new_repos, section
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
    """Each rule and new decision the HLD names an owner for."""
    text = section(hld, "Rule owners").replace("\u2010", "-").replace("\u2011", "-")
    return {**{i: _said(rest) for i, rest in _LINE.findall(text)},
            **{a["id"]: _said(a["owner"]) for a in hld_adrs(hld) if a.get("owner")}}


def wrong(said: dict, repos: set[str], components: set[str] | None = None) -> str:
    """Why this can't be recorded. `components`: the product's parts of repos, None when they weren't read."""
    for name, what in [(said["owner"], "owner"), *((x, "also") for x in said["also"])]:
        if name == PRODUCT and what == "owner" and not said["also"]:
            continue
        if name == PRODUCT:
            return "the whole product keeps it already: name nothing else beside 'product'"
        if name.startswith("domain:"):
            return f"{name}: this product has no domains yet, so name a component or 'product'"
        if not re.fullmatch(_NAME, name):
            return f"{what} {name!r} isn't 'product' or a component, <org>/<repo>"
        if repo_of(name) not in repos:
            return f"{name} isn't one of this product's repos"
        if name != repo_of(name) and components is not None and name not in components:
            return f"{name} isn't a component in the product's catalog.yaml"
    return ""


def approved(hld: str, repos: set[str]) -> dict[str, dict]:
    """What a release records: the owners that hold. One that doesn't is left out, so its record keeps the
    binding it had, and `wrong` says why."""
    return {i: s for i, s in named(hld).items() if not wrong(s, repos)}


def product_repos(snap, hld: str) -> set[str]:
    return {r.name for r in snap.product.repos} | {r["name"] for r in parse_new_repos(hld)}


def review(hld: str, prd: str, pack: dict, repos: set[str]) -> list[dict]:
    """A row for each new rule and decision, and for each rule the spec relies on that nobody owns: `problem`
    is what the architect has to fix, `gap` what a person should know."""
    from ..agents.parse import parse_affected_repos

    owners, spec = named(hld), parse(prd)
    parts = set((pack.get("architecture") or {}).get("components") or [])
    changed, had = {r["name"] for r in parse_affected_repos(hld)}, known(pack)
    rows = []
    new = [(r["id"], r["statement"], r["supersedes"]) for r in spec["rules"]] + [
        (a["id"], a["title"], []) for a in hld_adrs(hld)]
    for i, title, old in new:
        row = {"id": i, "title": title, "owner": "", "also": [], "problem": "", "gap": "", "evidence": ""}
        if said := owners.get(i):
            row |= said | {"problem": wrong(said, repos, parts)}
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
        rows.append({"id": i, "title": "", **owners[i], "problem": "the spec has no new rule with this id", "gap": "",
                     "evidence": ""})
    return rows


def problems(hld: str, prd: str, pack: dict, repos: set[str]) -> list[str]:
    """What the architect has to fix: an owner that can't be recorded, or a new rule nobody owns."""
    form = "'- <id>: <org>/<repo>' or '- <id>: product'"
    return [f"Rule owners: {r['id']}: {r['problem']}" for r in review(hld, prd, pack, repos) if r["problem"]] + [
        f"Rule owners: say who keeps {r['id']} ({form})" for r in review(hld, prd, pack, repos)
        if r["gap"].startswith("no owner") and r["id"].startswith("BR-")]
