"""Two questions about the record, answered without a model (ADR 0019, section 5):

  impact   what a change to this repo, rule, decision, dataset or capability affects
  ask      what another domain knows about something, from that domain's own record

Both say what they don't know, and neither says a change is safe because nothing was found. `visible` is the
products the asker may see. Nothing of another product is in an answer; that something was left out is.
"""

from __future__ import annotations

from collections.abc import Iterable

from ..duplicates import RELATED, similarity
from .links import RECORD

# A change to one end of a link reaches the other: from its `from` end, or (REVERSED) from its `to` end.
FORWARD = ("governs", "decides", "verified_by", "publishes", "writes", "implements")
REVERSED = ("calls", "reads", "depends_on")
HOLDS = ("governs", "decides", "affects")  # what a change to a repo has to respect
SHARED = ("rule", "term", "decision", "contract", "capability")  # what a domain answers with
MAX_ANSWERS = 12


def _reach(services, visible: Iterable[str], workspace: str) -> tuple[list[str], int]:
    """The workspace's products the asker may see, and how many more it has."""
    reg = services.settings.registry
    there = [p for p, e in reg.items() if e.workspace == workspace]
    mine = sorted(set(visible) & set(there))
    return mine, len(there) - len(mine)


def _find(items: dict[tuple[str, str], dict], target: str) -> list[tuple[str, str]]:
    said = target.strip().casefold()
    exact = [k for k in items if k[1].casefold() == said and k[0] != "product"]
    return exact or [k for k in items if k[0] == "repo" and k[1].split("/", 1)[-1].casefold() == said]


def _step(links: list[dict], start: set[tuple[str, str]], first: bool) -> dict[tuple[str, str], list[dict]]:
    """What the links reach from here: each thing, and the links that reach it."""
    out: dict[tuple[str, str], list[dict]] = {}
    for x in links:
        a, b = (x["from_kind"], x["from_id"]), (x["to_kind"], x["to_id"])
        # A capability is built by its repos, but a repo's change doesn't change the capability's other repos.
        back = x["type"] in REVERSED or (first and x["type"] == "implements" and b[0] == "capability" and b in start)
        for here, there, goes in ((a, b, x["type"] in FORWARD), (b, a, back)):
            if goes and here in start and there not in start and there[0] != "product":
                out.setdefault(there, []).append(x)
    return out


def _row(node: tuple[str, str], by: list[dict], items: dict) -> dict:
    return {"kind": node[0], "id": node[1], "title": (items.get(node) or {}).get("title", ""),
            "because": [{k: x[k] for k in ("type", "label", "note", "source")} for x in by]}


def impact(services, target: str, *, visible: Iterable[str], workspace: str, mapped: bool = False) -> dict:
    """What a change to `target` (an id, or a repo's short name) affects. KeyError when the record of the
    products the asker sees has no such thing."""
    products, hidden = _reach(services, visible, workspace)
    rows = services.knowledge_links.items(products)
    about = {r["product_id"]: r["source"] for r in rows if r["kind"] == RECORD}
    items: dict[tuple[str, str], dict] = {}
    for r in rows:  # a thing's own product describes it best, then whoever has a title for it
        key = (r["kind"], r["id"])
        if r["kind"] != RECORD and (key not in items or (r["title"] and not items[key]["title"])):
            items[key] = r
    found = _find(items, target)
    if not found:
        raise KeyError(f"Nothing in the record is called {target}")
    if len(found) > 1:
        raise ValueError(f"{target} could be {', '.join(sorted(f'{k} {i}' for k, i in found))}: use the full name")
    me = found[0]
    links = services.knowledge_links.links(products)
    owners = {r["product_id"] for r in rows if (r["kind"], r["id"]) == me and r["source"].get("own")}
    holds = [x for x in links if x["type"] in HOLDS and me[0] == "repo"
             and (x["to_kind"], x["to_id"]) in (me, *(("product", p) for p in owners))]
    direct = _step(links, {me}, first=True)
    domains = {("domain", d) for p in owners if (d := services.settings.registry[p].domain)}
    by_domain = _step([x for x in links if x["type"] == "depends_on"], domains, first=False)
    seen = {me, *direct}
    indirect = {k: v for k, v in _step(links, set(direct), first=False).items() if k not in seen}
    out = {
        "target": {"kind": me[0], "id": me[1], "title": items[me]["title"]},
        "direct": [_row(k, v, items) for k, v in sorted(direct.items())],
        "indirect": [_row(k, v, items) for k, v in sorted(indirect.items())],
        "domains": [_row(k, v, items) for k, v in sorted(by_domain.items())],
        "holds": [_row((x["from_kind"], x["from_id"]), [x], items) for x in holds],
        "unknown": _unknown(services, products, hidden, about),
        "as_of": [{"product": p, **{k: v for k, v in about[p].items() if k != "gaps"}} for p in products if p in about],
    }
    if me[0] == "repo":
        _ask_mapper(services, workspace, me[1], products, out, mapped)
    out["summary"] = _summary(out)
    return out


def _unknown(services, products: list[str], hidden: int, about: dict) -> list[str]:
    out = []
    if hidden:
        out.append(f"{hidden} more product{'s' if hidden > 1 else ''} in this workspace you can't see: "
                   "anything there that uses it isn't listed")
    if any(services.settings.registry[p].kind == "shared" for p in products):
        out.append("products in other workspaces that use a shared service aren't listed")
    for p in products:
        if p not in about:
            out.append(f"{p}: its record hasn't been read yet")
            continue
        out += [f"{p}: {g}" for g in about[p]["gaps"]]
        gov = services.settings.registry[p].governance
        try:
            if services.governance.source.resolve(gov.org, gov.repo, gov.ref) != about[p]["commit"]:
                out.append(f"{p}: its record has changed since it was read on {about[p]['at'][:10]}")
        except Exception:  # noqa: BLE001 - say so; the answer itself is still useful
            out.append(f"{p}: can't tell whether its record has changed since it was read")
    return out


def _ask_mapper(services, workspace: str, repo: str, products: list[str], out: dict, mapped: bool) -> None:
    """The callers Estate Mapper sees in the code now. It may take minutes to start, so only when asked."""
    from .. import estate

    mapper = getattr(services, "estate_mapper", None)
    if mapper is None or estate.estate_of(services.settings, workspace) is None:
        return
    if not mapped:
        out["unknown"].append("Estate Mapper wasn't asked what the code calls today")
        return
    try:
        est = estate.read_estate(services, workspace)
        product = {d["id"]: d["product"] for d in est["domains"]}
        owner = {c: product.get(d, "") for c, d in estate.component_map(est).items()}
        parts = [c for c in owner if c.startswith(repo + "/")]
        edges = [e for c in parts for e in mapper.consumers(workspace, c)["consumers"]]
    except Exception:  # noqa: BLE001 - never expose what a remote service answered
        out["unknown"].append("Estate Mapper couldn't be asked what the code calls today")
        return
    if not parts:
        out["unknown"].append(f"Estate Mapper has no component of {repo} in the domain map")
    rows = {r["id"]: r for r in out["direct"] if r["kind"] == "repo"}
    left = 0
    for e in edges:
        if owner.get(e["consumer"]) not in products:
            left += 1
            continue
        caller, seen = "/".join(e["consumer"].split("/")[:2]), (e.get("evidence") or [{}])[0]
        if caller == repo:
            continue
        if caller not in rows:
            rows[caller] = {"kind": "repo", "id": caller, "title": "", "because": []}
            out["direct"].append(rows[caller])
        rows[caller]["because"].append({
            "type": "calls", "label": "implemented" if seen else "observed", "note": e.get("detail") or "",
            "source": {"repo": caller, "path": f"{seen['path']}:{seen['line']}" if seen else "", "commit": ""}})
    if left:
        out["unknown"].append(f"{left} caller{'s' if left > 1 else ''} Estate Mapper found belong to products you "
                              "can't see, or to no domain")


def _summary(out: dict) -> str:
    n, more, gaps = len(out["direct"]), len(out["indirect"]), len(out["unknown"])
    said = (f"{n} thing{'s' if n != 1 else ''} affected directly, {more} through {'it' if n == 1 else 'them'}" if n
            else "Nothing recorded depends on it. That doesn't mean nothing does")
    return f"{said}; {gaps} thing{'s' if gaps != 1 else ''} not known"


# --------------------------------------------------------------------------- asking another domain


def ask(services, product_id: str, question: str, *, visible: Iterable[str]) -> dict:
    """What a product's own record says about something: the closest of what it shares, each with its label and
    where it comes from. What it plans, builds or had go wrong isn't shared, nor what it knows of others."""
    from .selector import NAMED, named, records, unread

    if product_id not in set(visible):
        raise PermissionError(f"You can't see {product_id}")
    snap = services.snapshot(product_id)
    pack = services.knowledge.collect(snap, only=("architecture", "contracts", "capabilities"))
    arch = pack.get("architecture") or {}
    arch["dependencies"] = {}
    apis = (pack.get("contracts") or {}).get("apis") or {}
    pack["contracts"] = {"apis": {k: a for k, a in apis.items() if a.get("lane") == product_id}}
    live = {c["id"] for c in (pack.get("capabilities") or {}).get("live") or []}

    def score(title: str, text: str) -> float:
        return similarity(question, "", title, text)

    found = []
    for r in records(pack, {}):
        if r.kind not in SHARED or r.withheld:
            continue
        near = score(r.title, r.full) + (NAMED if named(r.id, question) else 0)
        label = "implemented" if r.kind == "contract" or r.id in live else "approved"
        text = r.full.removeprefix("- ")
        found.append((near, {"id": r.id, "kind": r.kind, "text": r.id if r.group else text, "label": label,
                             "where": r.where, "commit": arch.get("sha", "") if r.kind != "contract" else ""}))
    missing = [f"{u['source']}: couldn't be read" for u in unread(pack)]
    try:
        found += [(score("", x["text"]), x) for x in _observed(services, product_id)]
    except Exception:  # noqa: BLE001 - the approved record still answers
        missing.append("its catalog of what the code does couldn't be read")
    close = sorted((x for x in found if x[0] >= RELATED), key=lambda x: x[0], reverse=True)
    return {"product": product_id, "question": question, "answers": [row for _, row in close[:MAX_ANSWERS]],
            "more": max(0, len(close) - MAX_ANSWERS), "unread": missing,
            "record": {"repo": arch.get("repo", ""), "commit": arch.get("sha", "")}}


def _observed(services, product_id: str) -> list[dict]:
    """The rules Estate Mapper inferred that the domain's owner keeps in catalog.yaml: evidence, not approval.
    One tied to a business rule is left to that rule."""
    from ..estate import catalog_report

    gov, src = services.settings.entry(product_id).governance, services.governance.source
    if src.read(gov.org, gov.repo, "catalog.yaml", src.resolve(gov.org, gov.repo, gov.ref), optional=True) is None:
        return []
    out = []
    for row in catalog_report(services, product_id)["rules"]:
        if row["rule"]["text"] and not row["business_rule"]:
            out.append({"id": "", "kind": "rule", "text": row["rule"]["text"], "label": "observed",
                        "where": f"{gov.full_name}/catalog.yaml ({row['component']})", "commit": row["commit"] or ""})
    return out
