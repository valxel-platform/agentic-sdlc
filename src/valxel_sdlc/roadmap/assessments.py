"""Program commitments (D8/D9). Read each domain in place. Only domain IDs, step IDs
and contract fingerprints travel with the program, never spec bodies or private answers.
"""

import hashlib
import json
from functools import cache

import yaml

from ..knowledge.contracts import METHODS, parse_openapi


class OwnershipError(ValueError):
    """Safe to surface to program participants."""


def _products(services, workspace, est, required):
    if est["workspace"] != workspace:
        raise OwnershipError("wrong workspace")
    registry = services.settings.registry
    products = {}
    owners = {}
    assignments = {}
    for domain in est["domains"]:
        pid = domain["product"]
        assignments.setdefault(domain["id"], []).append(pid)
        if pid and pid in registry and registry[pid].workspace == workspace:
            owners.setdefault(pid, []).append(domain["id"])
    for name in sorted(required):
        matches = assignments.get(name, [])
        if len(matches) != 1:
            raise OwnershipError(f"{name}: missing or duplicate domain assignment")
        pid = matches[0]
        if pid not in owners:
            raise OwnershipError(f"{name}: product not registered in this workspace")
        if len(owners[pid]) != 1:
            raise OwnershipError(f"{name}: ambiguous ownership")
        products[name] = pid
    return products, owners


def callers(services, workspace, est, providers, notes):
    """Discover omitted callers, validating assignments only for relevant direct edges."""
    products, owners = _products(services, workspace, est, providers)
    targets = {pid: name for name, pid in products.items()}
    result = {}
    rows = services.knowledge_links.links(sorted(owners))
    if not rows:
        notes.append("No domain records read from links. Rebuild links and verify callers manually.")
    for row in rows:
        caller = row["product_id"]
        provider = row["to_product"]
        if (
            row["type"] == "calls"
            and not row["from_product"]
            and caller in owners
            and provider in targets
            and provider != caller
        ):
            names = owners[caller]
            if len(names) != 1:
                raise OwnershipError(f"{', '.join(sorted(names))}: ambiguous ownership of recorded caller")
            result.setdefault(targets[provider], set()).add(names[0])
    if result:
        _products(services, workspace, est, set.union(*result.values()))
    return result


def _hash(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _parts(repo, text):
    """Keep keyed fingerprints only, so program previews can count edits without exposing names."""
    doc = yaml.safe_load(text)
    schemas = (doc.get("components") or {}).get("schemas") or doc.get("definitions") or {}
    operations = {
        (path, method): body
        for path, item in (doc.get("paths") or {}).items()
        if isinstance(item, dict)
        for method, body in item.items()
        if method in (*METHODS, "trace")
    }
    return {
        kind: {_hash(json.dumps([repo, key])): _hash(yaml.safe_dump(value)) for key, value in items.items()}
        for kind, items in (("operations", operations), ("schemas", schemas))
    }


def _documents(services, pid):
    paths = services.knowledge.cfg.settings.get("openapi_paths") or ["api/openapi.yaml"]
    docs = {}
    for repo in services.snapshot(pid).product.repos:
        if repo.role != "provider":
            continue
        docs[repo.name] = ("", "", {})
        for path in paths:
            text = services.github.get_file(repo=repo.name, path=path, ref="")
            if text is None:
                continue
            title = parse_openapi(text)["title"]
            docs[repo.name] = (title, _hash(text), _parts(repo.name, text))
            break
    return docs


def _basis(docs, contract):
    # A business name need not identify a single API. Pin the whole provider in that case.
    matches = {
        r: digest
        for r, (title, digest, _) in docs.items()
        if contract.casefold() in {r.casefold(), r.split("/")[-1].casefold(), title.casefold()}
    }
    selected = matches or {r: digest for r, (_, digest, _) in docs.items()}
    digest = hashlib.sha256(json.dumps(selected, sort_keys=True).encode()).hexdigest()
    return {
        "digest": digest,
        "parts": {
            kind: {k: v for r in selected for k, v in docs[r][2].get(kind, {}).items()}
            for kind in ("operations", "schemas")
        },
        "scope": "matched" if matches else "provider",
        "documents": len(selected),
        "sources": sorted(hashlib.sha256(r.encode()).hexdigest() for r, value in selected.items() if value),
        "missing": sum(not value for value in selected.values()),
    }


def assess(services, state, est, domains):
    """Bind contract steps to their actual dependency chain, even for same-named changes."""
    required = {s["domain"] for s in state["steps"] if s.get("contract")}
    products, _ = _products(services, state["workspace"], est, required)
    steps = {s["id"]: s for s in state["steps"]}
    shipped = set(state.get("shipped") or [])

    @cache
    def documents(pid):
        return _documents(services, pid)

    @cache
    def basis_for(pid, contract):
        return _basis(documents(pid), contract)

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
        for name in (owner, source):
            if products[name] != domains.get(name):
                raise OwnershipError(f"{name}: product changed")
        basis = basis_for(products[source], step["contract"])
        rows[sid] = {"domain": owner, "provider": source, "contract": step["contract"], **basis}
    return rows


def changed(old, new):
    # Older checkpoints lack the breakdown. Compare all original commitment fields.
    return any(old.get(k) != value for k, value in new.items() if k != "parts")


def describe(sid, row):
    warning = " (incomplete contract evidence)" if row["missing"] or not row["documents"] else ""
    role = "provides" if row["domain"] == row["provider"] else f"relies on {row['provider']} /"
    return (
        f"{sid}: {row['domain']} {role} {row['contract']}. "
        f"{row['scope']} scope, {row['documents'] - row['missing']} of {row['documents']} specs read, "
        f"revision {row['digest'][:12]}{warning}."
    )


def delta(old, new):
    if "parts" not in old:
        return "Earlier revision has no operation or schema breakdown."
    before, after = old["parts"], new["parts"]
    a, b = before["operations"], after["operations"]
    added, removed = len(b.keys() - a.keys()), len(a.keys() - b.keys())
    edited = sum(a[k] != b[k] for k in a.keys() & b.keys())
    x, y = before["schemas"], after["schemas"]
    touched = sum(x.get(k) != y.get(k) for k in x.keys() | y.keys())
    if not (added or removed or edited or touched):
        return "Other OpenAPI edits or inventory changes only."
    return f"Operations added {added}, removed {removed}, modified {edited}. Schemas touched {touched}."


def wave_owner(steps, wave, row, dark):
    if not dark:
        return "Changed before dispatch."
    owners = [
        f"{s['id']} ({s['kind']})"
        for s in steps
        if s["id"] in wave and s["domain"] == row["provider"] and s.get("contract") == row["contract"]
    ]
    if not owners:
        return "No provider step for this contract in the current wave."
    return f"Current wave provider step: {', '.join(owners)}. Verify the diff against the planned change."
