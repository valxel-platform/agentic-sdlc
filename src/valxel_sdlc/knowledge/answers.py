"""Two questions about the record, answered without a model (ADR 0019, section 5):

  impact   what a change to this repo, rule, decision, dataset or capability affects
  design   the same for every repo a design changes: who uses them that the design doesn't name
  ask      what another domain knows about something, from that domain's own record

Both say what they don't know, and neither says a change is safe because nothing was found. `visible` is the
products the asker may see. Nothing of another product is in an answer; that something was left out is.
"""

from __future__ import annotations

from collections.abc import Iterable

from ..duplicates import RELATED, similarity
from .links import RECORD, map_digest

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


def _step(links: list[dict], start: set[tuple[str, str]], built: bool) -> dict[tuple[str, str], list[dict]]:
    """What the links reach from here: each thing, and the links that reach it. `built`: a capability here
    reaches the repos that build it. Off when a repo's change got us to the capability, because that doesn't
    change the capability's other repos."""
    out: dict[tuple[str, str], list[dict]] = {}
    for x in links:
        a, b = (x["from_kind"], x["from_id"]), (x["to_kind"], x["to_id"])
        back = x["type"] in REVERSED or (built and x["type"] == "implements")
        for here, there, goes in ((a, b, x["type"] in FORWARD), (b, a, back)):
            if goes and here in start and there not in start:
                out.setdefault(there, []).append(x)
    return out


def _holds(links: list[dict], me: tuple[str, str], owners: set[str]) -> dict[tuple[str, str], list[dict]]:
    """What a change to a repo or a capability has to respect: what covers it, the capabilities a repo
    implements, or its whole product."""
    if me[0] not in ("repo", "capability"):
        return {}
    over = {me, *(("product", p) for p in owners)}
    over |= {(x["to_kind"], x["to_id"]) for x in links if x["type"] == "implements" and x["from_id"] == me[1]}
    out: dict[tuple[str, str], list[dict]] = {}
    for x in links:
        if x["type"] in HOLDS and (x["to_kind"], x["to_id"]) in over:
            out.setdefault((x["from_kind"], x["from_id"]), []).append(x)
    return out


def _rows(found: dict[tuple[str, str], list[dict]], items: dict) -> list[dict]:
    return [{"kind": k[0], "id": k[1], "title": (items.get(k) or {}).get("title", ""),
             "because": [{f: x[f] for f in ("type", "label", "note", "source")} for x in by]}
            for k, by in sorted(found.items())]


def _view(services, visible: Iterable[str], workspace: str) -> dict:
    """The record as one asker sees it now. Read once for a request, and never kept for another asker."""
    products, hidden = _reach(services, visible, workspace)
    rows = services.knowledge_links.items(products)
    about = {r["product_id"]: r["source"] for r in rows if r["kind"] == RECORD}
    items: dict[tuple[str, str], dict] = {}
    for r in rows:  # a thing's own product describes it best, then whoever has a title for it
        key = (r["kind"], r["id"])
        if r["kind"] != RECORD and (key not in items or (r["title"] and not items[key]["title"])):
            items[key] = r
    return {"products": products, "rows": rows, "about": about, "items": items,
            "links": services.knowledge_links.links(products),
            "unknown": _unknown(services, products, hidden, about, workspace)}


def impact(services, target: str, *, visible: Iterable[str], workspace: str, mapped: bool = False) -> dict:
    """What a change to `target` (an id, or a repo's short name) affects. KeyError when the record of the
    products the asker sees has no such thing, or has one of a product they can't see: the two look alike."""
    return _impact(services, _view(services, visible, workspace), target, workspace, mapped)


def _impact(services, view: dict, target: str, workspace: str, mapped: bool = False) -> dict:
    products, rows, about, items = (view[k] for k in ("products", "rows", "about", "items"))
    links, unknown = view["links"], view["unknown"]
    found = _find(items, target)
    if not found:
        raise KeyError(f"Nothing in the record is called {target}")
    if len(found) > 1:
        raise ValueError(f"{target} could be {', '.join(sorted(f'{k} {i}' for k, i in found))}: use the full name")
    me = found[0]
    if me[0] == "repo":  # the calls in the code join the recorded ones, so what is behind them is found too
        live, said = _live_calls(services, workspace, me[1], products, mapped)
        links, unknown = [*links, *live], [*unknown, *said]
    owners = {r["owner"] or r["product_id"] for r in rows
              if (r["kind"], r["id"]) == me and not r["source"].get("outside")}
    direct = _step(links, {me}, built=True)
    # A rule on a capability reaches the repos that build it; a repo's capability doesn't reach its siblings.
    onward = {k for k in direct if k[0] != "product"}
    indirect = _step(links, onward, built=me[0] in ("rule", "decision"))
    domains = {("domain", d) for p in owners if me[0] == "repo" and (d := services.settings.registry[p].domain)}
    out = {
        "target": {"kind": me[0], "id": me[1], "title": items[me]["title"]},
        "direct": _rows(direct, items),
        "indirect": _rows({k: v for k, v in indirect.items() if k != me and k not in direct}, items),
        "domains": _rows(_step([x for x in links if x["type"] == "depends_on"], domains, built=False), items),
        "holds": _rows(_holds(links, me, owners), items),
        "unknown": unknown,
        "as_of": [{"product": p, **{k: about[p][k] for k in ("repo", "commit", "at")}} for p in products if p in about],
    }
    out["summary"] = _summary(out)
    return out


def design(services, state: dict, *, visible: Iterable[str]) -> dict:
    """What the design at G4 affects beyond the repos it names: a row for each repo and the changed repo it
    uses, because it may use one directly and reach another through others. Looked up for the person reading it,
    never kept with the decision: another reader may see fewer products."""
    from ..agents.parse import parse_affected_repos

    ref = (state.get("artifacts") or {}).get("HLD")
    named = [r["name"] for r in parse_affected_repos(services.artifacts.load(ref))] if ref else []
    workspace = services.settings.registry[state["product_id"]].workspace
    if not named:
        return {"repos": [], "affected": [], "domains": [], "new": [], "unknown": []}
    view = _view(services, visible, workspace)
    affected: list[dict] = []
    domains: dict[str, dict] = {}
    unknown = dict.fromkeys(view["unknown"])
    new = []
    for repo in named:
        try:
            r = _impact(services, view, repo, workspace)
        except KeyError:
            new.append(repo)
            continue
        unknown |= dict.fromkeys(r["unknown"])
        domains |= {d["id"]: d for d in r["domains"]}
        affected += [{**x, "how": how, "uses": repo} for how in ("direct", "indirect") for x in r[how]
                     if x["kind"] == "repo" and x["id"] not in named]
    return {"repos": named, "affected": sorted(affected, key=lambda x: (x["id"], x["how"], x["uses"])),
            "domains": [domains[d] for d in sorted(domains)], "new": new, "unknown": list(unknown)}


def _unknown(services, products: list[str], hidden: int, about: dict, workspace: str) -> list[str]:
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
    return [*out, *_map_changed(services, workspace, about)]


def _map_changed(services, workspace: str, about: dict) -> list[str]:
    """Whether the domain map still says what it said when the records were read."""
    from .. import estate

    ptr = estate.estate_of(services.settings, workspace)
    was = [a["estate"] for a in about.values()]
    if ptr is None:
        same = not any(was)
    else:
        try:
            now = services.governance.source.resolve(ptr.org, ptr.repo, ptr.ref)
            same = all(x and x["commit"] == now for x in was)
            if not same:  # its repo moves for other reasons too
                digest = map_digest(estate.read_estate(services, workspace))
                same = all(x and x["digest"] == digest for x in was)
        except Exception:  # noqa: BLE001 - say so; the answer itself is still useful
            return ["can't tell whether the workspace's domain map has changed since it was read"]
    return [] if same else ["the workspace's domain map has changed since it was read"]


def _live_calls(services, workspace: str, repo: str, products: list[str], mapped: bool) -> tuple[list[dict], list[str]]:
    """The callers Estate Mapper sees in the code now, as links, and what it couldn't say. It may take minutes
    to start, so only when asked."""
    from .. import estate

    mapper = getattr(services, "estate_mapper", None)
    if mapper is None or estate.estate_of(services.settings, workspace) is None:
        return [], []
    if not mapped:
        return [], ["Estate Mapper wasn't asked what the code calls today"]
    try:
        est = estate.read_estate(services, workspace)
        product = {d["id"]: d["product"] for d in est["domains"]}
        owner = {c: product.get(d, "") for c, d in estate.component_map(est).items()}
        parts = [c for c in owner if c.startswith(repo + "/")]
        edges = [e for c in parts for e in mapper.consumers(workspace, c)["consumers"]]
    except Exception:  # noqa: BLE001 - never expose what a remote service answered
        return [], ["Estate Mapper couldn't be asked what the code calls today"]
    said = [] if parts else [f"Estate Mapper has no component of {repo} in the domain map"]
    out, left, loose = [], 0, 0
    for e in edges:
        caller, seen = "/".join(e["consumer"].split("/")[:2]), (e.get("evidence") or [{}])[0]
        if owner.get(e["consumer"]) not in products:
            left += 1
        elif caller != repo:
            # Only a call tied to the commit it was read at is a fact about the code (ADR 0019).
            commit = seen.get("commit") or e.get("commit") or ""
            loose += not (seen and commit)
            out.append({"type": "calls", "from_kind": "repo", "from_id": caller, "to_kind": "repo", "to_id": repo,
                        "label": "implemented" if seen and commit else "observed", "note": e.get("detail") or "",
                        "source": {"repo": caller, "path": f"{seen['path']}:{seen['line']}" if seen else "",
                                   "commit": commit}})
    if left:
        said.append(f"{left} caller{'s' if left > 1 else ''} Estate Mapper found belong to products you can't see, "
                    "or to no domain")
    if loose:
        said.append(f"Estate Mapper didn't say which commit it read {loose} of its calls from")
    return out, said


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
    # What is in design is a plan: neither its capability nor the rules and terms it brings are answers yet.
    pack["capabilities"] = {"live": (pack.get("capabilities") or {}).get("live") or [], "in_design": []}
    live = {c["id"] for c in pack["capabilities"]["live"]}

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
