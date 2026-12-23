"""Breaking program contracts. Keep approved domain edges and add observed callers.

A program names a business contract, not necessarily a route. Query exact provider
components. Only direct callers require migration. Indirect impact is for review.
"""

from ..estate import component_map
from . import sequence


def _approved(domains, provider):
    callers = set(domains[provider].get("used_by") or ())
    callers.update(name for name, d in domains.items() if provider in (d.get("depends_on") or ()))
    return callers - {provider}


def _observed(mapper, workspace, components, owners, coverage):
    direct, indirect = set(), set()
    for component in components:
        calls = mapper.consumers(workspace, component)
        impact = mapper.impact(workspace, component)
        if calls["providers"] != [component] or impact["changed"] != [component]:
            raise ValueError("Mapper returned a different provider")
        callers = {edge["consumer"] for edge in calls["consumers"]}
        levels = impact["affected_by_level"]
        if levels:
            callers.update(levels[0])
        direct.update(callers)
        indirect.update(c for level in levels[1:] for c in level)
    touched = set(components) | direct
    repos = {row["repo"]: row for row in coverage["repos"]}
    for component in sorted(touched):
        if component not in owners:
            raise ValueError(f"no approved domain for {component}")
        repo = max((r for r in repos if component.startswith(r + "/")), key=len, default="")
        row = repos.get(repo)
        if not row or not row["commit"] or row["needs_review"] or row["not_mapped_yet"]:
            raise ValueError(f"incomplete coverage for {component}")
    return {owners[c] for c in direct}, {owners.get(c, c) for c in indirect}


def _evidence(services, workspace, est, providers, findings):
    domains = {d["id"]: d for d in est["domains"]}
    mapper = getattr(services, "estate_mapper", None)
    coverage = None
    evidence = {}
    for provider in sorted(providers):
        callers = _approved(domains, provider)
        components = domains[provider].get("components") or []
        indirect = set()
        source = "approved domain map"
        if components and mapper is not None and hasattr(mapper, "coverage"):
            try:
                if coverage is None:
                    coverage = mapper.coverage(workspace)
                observed, indirect = _observed(mapper, workspace, components, component_map(est), coverage)
                callers.update(observed - {provider})
                source += " and observed Mapper edges"
            except ValueError as exc:
                findings.append(f"{provider}: cannot verify Mapper evidence ({exc}).")
            except Exception:  # noqa: BLE001 - keep approved findings, omit remote response bodies
                findings.append(f"{provider}: cannot verify Mapper evidence. Restore access and retry.")
        evidence[provider] = callers, indirect - callers - {provider}, source
    return evidence


def _chain(steps, removal):
    """Follow dependency IDs, never a shared contract name or a slug."""
    needs = [steps[sid] for sid in removal["needs"]]
    migrations = [s for s in needs if s["kind"] == "migrate"]
    roots = {sid for s in migrations for sid in s["needs"]} if migrations else set(removal["needs"])
    if len(roots) != 1 or (migrations and len(migrations) != len(needs)):
        raise ValueError("ambiguous migration dependencies")
    expand = steps[next(iter(roots))]
    if (
        expand["kind"] != "expand"
        or expand["domain"] != removal["domain"]
        or expand["contract"] != removal["contract"]
        or any(s["contract"] != removal["contract"] or s["needs"] != [expand["id"]] for s in migrations)
    ):
        raise ValueError("inconsistent migration dependencies")
    return expand, migrations


def _unverified(state, products, steps, shipped, label):
    for step in steps:
        domain = step["domain"]
        if step["id"] not in shipped or products[domain] != state["domains"][domain]:
            yield f"{label}: unverified {step['id']} for {domain}."


def check(services, state, est, *, wave=()):
    """Check the plan, or only removals in a wave about to execute."""
    steps = {s["id"]: s for s in state["steps"]}
    shipped = set(state.get("shipped") or [])
    removals = [
        s
        for s in steps.values()
        if s.get("kind") == "contract" and s["id"] not in shipped and (not wave or s["id"] in wave)
    ]
    if not removals:
        return [], []
    findings, notes = [], []
    try:
        evidence = _evidence(services, state["workspace"], est, {s["domain"] for s in removals}, findings)
        products = {d["id"]: d["product"] for d in est["domains"]}
        for removal in removals:
            provider = removal["domain"]
            label = f"{provider} / {removal['contract']}"
            direct, indirect, source = evidence[provider]
            expand, migrations = _chain(steps, removal)
            declared = {s["domain"] for s in migrations}
            notes.append(
                f"{label} ({source}): direct consumers {', '.join(sorted(direct)) or 'unknown'}. "
                f"Declared migrations: {', '.join(sorted(declared)) or 'none'}. "
                f"Indirect impact: {', '.join(sorted(indirect)) or 'none recorded'}."
            )
            for missing in sorted(direct - declared):
                findings.append(f"{label}: missing consumer {missing}. Include its migration before removal.")
            if not direct and not declared:
                findings.append(f"{label}: no verified consumer inventory. Check the estate before removal.")
            if wave:
                findings.extend(_unverified(state, products, [expand, *migrations], shipped, label))
        if wave:
            findings.extend(sequence.check_wave(services, removals))
    except (ValueError, KeyError) as exc:
        findings.append(f"Cannot verify contract consumers. Check the estate and dependencies ({exc}).")
    except Exception:  # noqa: BLE001 - fail closed without exposing remote response bodies
        findings.append("Cannot verify contract consumers. Restore Mapper or contract checks and retry.")
    return findings, notes
