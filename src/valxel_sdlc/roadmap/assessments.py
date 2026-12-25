"""Program commitments (D8/D9). Read each domain in place. Only domain IDs, step IDs
and contract fingerprints travel with the program, never spec bodies or private answers.
"""

import hashlib
import json
from functools import cache

from ..knowledge.contracts import parse_openapi


def _products(services, workspace, est):
    if est["workspace"] != workspace:
        raise ValueError("wrong workspace")
    registry = services.settings.registry
    products = {}
    for domain in est["domains"]:
        pid = domain["product"]
        if not pid:
            continue
        if (
            pid not in registry
            or registry[pid].workspace != workspace
            or pid in products.values()
            or domain["id"] in products
        ):
            raise ValueError("ambiguous ownership")
        products[domain["id"]] = pid
    return products


def callers(services, workspace, est):
    """Only direct calls recorded by a consumer, with both ends owned in this workspace."""
    products = _products(services, workspace, est)
    owners = {pid: domain for domain, pid in products.items()}
    result = {}
    for row in services.knowledge_links.links(sorted(owners)):
        caller = row["product_id"]
        provider = row["to_product"]
        if (
            row["type"] == "calls"
            and not row["from_product"]
            and caller in owners
            and provider in owners
            and provider != caller
        ):
            result.setdefault(owners[provider], set()).add(owners[caller])
    return result


def _documents(services, pid):
    paths = services.knowledge.cfg.settings.get("openapi_paths") or ["api/openapi.yaml"]
    docs = {}
    for repo in services.snapshot(pid).product.repos:
        if repo.role != "provider":
            continue
        docs[repo.name] = ("", "")
        for path in paths:
            text = services.github.get_file(repo=repo.name, path=path, ref="")
            if text is None:
                continue
            title = parse_openapi(text)["title"]
            docs[repo.name] = (title, hashlib.sha256(text.encode()).hexdigest())
            break
    return docs


def _basis(docs, contract):
    # A business name need not identify a single API. Pin the whole provider in that case.
    matches = {
        r: digest
        for r, (title, digest) in docs.items()
        if contract.casefold() in {r.casefold(), r.split("/")[-1].casefold(), title.casefold()}
    }
    selected = matches or {r: digest for r, (_, digest) in docs.items()}
    digest = hashlib.sha256(json.dumps(selected, sort_keys=True).encode()).hexdigest()
    return {
        "digest": digest,
        "scope": "matched" if matches else "provider",
        "documents": len(selected),
        "sources": sorted(hashlib.sha256(r.encode()).hexdigest() for r, value in selected.items() if value),
        "missing": sum(not value for value in selected.values()),
    }


def assess(services, state, est, domains):
    """Bind contract steps to their actual dependency chain, even for same-named changes."""
    products = _products(services, state["workspace"], est)
    steps = {s["id"]: s for s in state["steps"]}
    shipped = set(state.get("shipped") or [])

    @cache
    def documents(pid):
        return _documents(services, pid)

    @cache
    def provider(sid):
        step = steps[sid]
        if not step["needs"]:
            return step["domain"]
        roots = {provider(parent) for parent in step["needs"]}
        if len(roots) != 1:
            raise ValueError("ambiguous contract provider")
        return roots.pop()

    rows = {}
    for sid, step in steps.items():
        if sid in shipped or not step.get("contract"):
            continue
        owner, source = step["domain"], provider(sid)
        if any(products[d] != domains[d] for d in (owner, source)):
            raise ValueError("product changed")
        basis = _basis(documents(products[source]), step["contract"])
        rows[sid] = {"domain": owner, "provider": source, "contract": step["contract"], **basis}
    return rows


def describe(sid, row):
    warning = " (incomplete contract evidence)" if row["missing"] or not row["documents"] else ""
    return (
        f"{sid}: {row['domain']} relies on {row['provider']} / {row['contract']}. "
        f"{row['scope']} scope, {row['documents'] - row['missing']} of {row['documents']} specs read, "
        f"revision {row['digest'][:12]}{warning}."
    )
