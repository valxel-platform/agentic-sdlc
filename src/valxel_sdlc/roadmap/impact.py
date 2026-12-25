"""Breaking program contracts. Keep approved domain edges and add observed callers.

A program names a business contract, not necessarily a route. Query exact provider
components. Only direct callers require migration. Indirect impact is for review.
"""

import re
from dataclasses import dataclass, field

from ..estate import component_map
from . import assessments, sequence


def _approved(domains, provider):
    callers = set(domains[provider].get("used_by") or ())
    callers.update(name for name, d in domains.items() if provider in (d.get("depends_on") or ()))
    return callers - {provider}


@dataclass
class Evidence:
    direct: set[str]
    indirect: set[str] = field(default_factory=set)
    calls: dict[str, set[str]] = field(default_factory=dict)
    tables: set[str] = field(default_factory=set)
    observed: bool = False


def _observed(mapper, workspace, components, owners, evidence):
    for component in components:
        calls = mapper.consumers(workspace, component)
        impact = mapper.impact(workspace, component)
        if calls["providers"] != [component] or impact["changed"] != [component]:
            raise ValueError("Mapper returned a different provider")
        for edge in calls["consumers"]:
            _caller(owners, evidence, edge["consumer"], component, edge.get("detail", ""))
        levels = impact["affected_by_level"]
        if levels:
            for caller in levels[0]:
                _caller(owners, evidence, caller, component, "")
        evidence.indirect.update(owners.get(c, c) for level in levels[1:] for c in level)
        for table, members in (impact.get("shared_tables") or {}).items():
            users = sorted({owners.get(c, c) for c in members})
            evidence.tables.add(f"{table} ({', '.join(users)})")
    evidence.observed = True


def _caller(owners, evidence, caller, provider, detail):
    if caller not in owners:
        raise ValueError(f"no approved domain for {caller}")
    domain = owners[caller]
    evidence.direct.add(domain)
    evidence.calls.setdefault(domain, set()).add(f"{caller} -> {provider} {detail}".strip())


def _repo(component, repos):
    return max((r for r in repos if component.startswith(r + "/")), key=len, default=component.rsplit("/", 1)[0])


def _coverage(owners, coverage, notes):
    """A snapshot cannot report callers from a repository it never scanned."""
    repos = {row["repo"]: row for row in coverage["repos"]}
    gaps = {}
    for repo in sorted({_repo(c, repos) for c in owners}):
        row = repos.get(repo)
        if not row or not row.get("commit"):
            gaps[repo] = f"{repo}: missing mapping snapshot or commit. Run Estate Mapper."
            continue
        notes.append(f"{repo} at {row['commit']}, mapped {row.get('mapped_at') or 'at unknown time'}.")
        pending = len(row["not_mapped_yet"])
        if pending or row["needs_review"]:
            gaps[repo] = (
                f"{repo}: incomplete coverage, {row['needs_review']} need review, "
                f"{pending} not mapped. Re-run Estate Mapper."
            )
    return repos, gaps


def _unresolved(coverage, provider, components, contract):
    # Free-text targets include HTTP paths, service names and configuration keys.
    targets = {provider, *(c.rsplit("/", 1)[-1] for c in components)}
    for edge in coverage.get("unresolved_internal", []):
        detail = str(edge.get("detail") or "").strip()
        relevant = not detail or any(
            re.search(r"(?<![a-z0-9])" + re.escape(t) + r"(?![a-z0-9])", detail, re.I) for t in targets if t
        )
        # A name alone (e.g. orders in purchase-orders) is ambiguous. Only architects
        # may dismiss that exact call. A matching provider or component stays blocking.
        match = re.search(r"(?<![a-z0-9])" + re.escape(contract) + r"(?![a-z0-9])", detail, re.I)
        yield relevant, bool(match), f"Unresolved internal call from {edge['caller']} to {detail or 'unknown'}."


def _evidence(services, workspace, domains, owners, provider, findings):
    observed = Evidence(_approved(domains, provider))
    components = domains[provider].get("components") or []
    if components and callable(getattr(getattr(services, "estate_mapper", None), "coverage", None)):
        try:
            _observed(services.estate_mapper, workspace, components, owners, observed)
        except ValueError as exc:
            findings.append(f"{provider}: cannot verify Mapper evidence ({exc}).")
        except Exception:  # noqa: BLE001 - do not expose remote response bodies
            findings.append(f"{provider}: cannot verify Mapper evidence. Restore access and retry.")
    observed.direct.discard(provider)
    observed.indirect -= observed.direct | {provider}
    return observed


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


def _exception_basis(domains, owners, provider, consumer, evidence):
    # A dark deployment changes the commit. Compare the relationships, not snapshot metadata.
    relevant = {provider, consumer}
    components = {c: owner for c, owner in owners.items() if owner in relevant}
    return {
        "products": {d: domains[d]["product"] for d in relevant},
        "components": components,
        "calls": sorted(evidence.calls.get(consumer, ())),
        "observed": evidence.observed,
        "used_by": (domains[provider].get("used_by") or {}).get(consumer)
        if isinstance(domains[provider].get("used_by"), dict)
        else consumer in (domains[provider].get("used_by") or []),
        "depends_on": provider in (domains[consumer].get("depends_on") or []),
    }


def _retired_consumers(evidence, previous, exceptions):
    # Only a verified loss of calls can retire an approved exception.
    if not evidence.observed:
        return set()
    return {
        domain
        for domain, row in previous.items()
        if domain not in evidence.direct and row.get("calls") and exceptions.get(domain) == dict(row, calls=[])
    }


def _assess(removal, evidence, declared, label, notes, findings, retired):
    source = "approved domain map" + (" and observed Mapper edges" if evidence.observed else "")
    notes.append(
        f"{label} ({source}): direct consumers {', '.join(sorted(evidence.direct)) or 'unknown'}. "
        f"Declared migrations: {', '.join(sorted(declared)) or 'none'}. "
        f"Indirect impact: {', '.join(sorted(evidence.indirect)) or 'none recorded'}."
    )
    if evidence.tables:
        notes.append(f"{label} shared tables (advisory): {', '.join(sorted(evidence.tables))}.")
    reasons = removal.get("unaffected") or {}
    for domain, reason in sorted(reasons.items()):
        notes.append(f"{label}: {domain} unaffected — {reason}")
        if domain in declared or not reason.strip() or domain not in evidence.direct | retired:
            findings.append(f"{label}: invalid unaffected consumer {domain}.")
    for domain in sorted(retired):
        notes.append(f"{label}: {domain} no longer calls the provider. Its approved exception is no longer needed.")
    for domain in sorted(evidence.direct):
        if detail := evidence.calls.get(domain):
            notes.append(f"{label}: {domain} calls {', '.join(sorted(detail))}.")
        if domain not in declared and domain not in reasons:
            findings.append(f"{label}: missing consumer {domain}. Include its migration or justify why unaffected.")
    if not evidence.direct and not declared and not retired:
        findings.append(f"{label}: no verified consumer inventory. Check the estate before removal.")


@dataclass
class Report:
    findings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    basis: dict = field(default_factory=dict)
    reconsider: list[str] = field(default_factory=list)
    dismissals: list[str] = field(default_factory=list)
    architects: list[str] = field(default_factory=list)

    @property
    def blockers(self):
        return self.findings + self.reconsider + self.dismissals


@dataclass
class Inventory:
    domains: dict
    owners: dict
    coverage: dict
    repos: dict
    gaps: dict
    snapshots: list[str] = field(default_factory=list)


def _inventory(services, state, est, report):
    domains = {d["id"]: d for d in est["domains"]}
    owners = component_map(est)
    mapper = getattr(services, "estate_mapper", None)
    inventory = Inventory(domains, owners, {}, {}, {})
    if owners and callable(getattr(mapper, "coverage", None)):
        try:
            coverage = mapper.coverage(state["workspace"])
            commits = []
            repos, gaps = _coverage(owners, coverage, commits)
            inventory = Inventory(domains, owners, coverage, repos, gaps, commits)
        except Exception:  # noqa: BLE001 - preserve approved edges, never include remote errors
            report.findings.append("Cannot verify Mapper coverage. Restore access and retry.")
    return inventory


def check(services, state, est, *, wave=()):
    """Check all planned removals, or only those in a wave about to execute."""
    steps = {s["id"]: s for s in state["steps"]}
    shipped = set(state.get("shipped") or [])
    removals = [
        s
        for s in steps.values()
        if s.get("kind") == "contract" and s["id"] not in shipped and (not wave or s["id"] in wave)
    ]
    report = Report(architects=list(est.get("architects") or []))
    if not removals:
        return report
    try:
        inventory = _inventory(services, state, est, report)
        providers = {r["domain"] for r in removals}
        evidence = {
            p: _evidence(services, state["workspace"], inventory.domains, inventory.owners, p, report.findings)
            for p in sorted(providers)
        }
        if state.get("assess_domains"):
            recorded = assessments.callers(services, state["workspace"], est, providers, report.notes)
            for provider, facts in evidence.items():
                for caller in sorted(recorded.get(provider, ())):
                    facts.direct.add(caller)
                    facts.indirect.discard(caller)
                    facts.calls.setdefault(caller, set()).add(f"{caller} -> {provider} (domain record)")
        for removal in removals:
            _review(state, inventory, evidence[removal["domain"]], removal, steps, wave, report)
        report.notes.extend(inventory.snapshots)
        if wave:
            report.findings.extend(sequence.check_wave(services, removals))
    except (ValueError, KeyError) as exc:
        report.findings.append(f"Cannot verify contract consumers. Check the estate and dependencies ({exc}).")
    except Exception:  # noqa: BLE001 - fail closed without exposing remote response bodies
        report.findings.append("Cannot verify contract consumers. Restore Mapper or contract checks and retry.")
    report.findings = list(dict.fromkeys(report.findings))
    report.notes = list(dict.fromkeys(report.notes))
    return report


def _review(state, inventory, evidence, removal, steps, wave, report):
    domains, owners = inventory.domains, inventory.owners
    provider = removal["domain"]
    label = f"{provider} / {removal['contract']}"
    expand, migrations = _chain(steps, removal)
    declared = {s["domain"] for s in migrations}
    questions = _questions(inventory, provider, removal["contract"], evidence.direct | declared, wave, report)
    sid = removal["id"]
    exceptions = {
        d: _exception_basis(domains, owners, provider, d, evidence)
        for d in removal.get("unaffected", {})
        if d in domains
    }
    approved = (state.get("exception_basis") or {}).get(sid, {}) if wave else {}
    # Earlier checkpoints also stored commit IDs. A new SHA alone changes no exception.
    previous = {
        d: {k: v for k, v in row.items() if k != "commits"} for d, row in approved.get("exceptions", {}).items()
    }
    retired = _retired_consumers(evidence, previous, exceptions)
    _assess(removal, evidence, declared, label, report.notes, report.findings, retired)
    # Preserve the approval across retries for unrelated changes.
    for domain in retired:
        exceptions[domain] = previous[domain]
    report.basis[sid] = {
        "exceptions": exceptions,
        "mapped": bool(inventory.coverage),
        "questions": sorted(questions) if wave else [],
    }
    if wave:
        if approved.get("mapped") and not inventory.coverage:
            report.findings.append(f"{label}: Mapper coverage used at approval is unavailable. Restore it and retry.")
        if exceptions != previous:
            report.reconsider.append(f"{label}: exception evidence changed. Retry for architect review at G1-P.")
        for question in sorted(questions - set(approved.get("questions") or [])):
            report.dismissals.append(f"{label}: {question}")
        products = {d: row["product"] for d, row in domains.items()}
        shipped = set(state.get("shipped") or [])
        report.findings.extend(_unverified(state, products, [expand, *migrations], shipped, label))


def _questions(inventory, provider, contract, consumers, wave, report):
    involved = {provider} | consumers
    touched = {_repo(c, inventory.repos) for c, d in inventory.owners.items() if d in involved}
    questions = set()
    for repo, gap in inventory.gaps.items():
        report.notes.append(gap)
        row = inventory.repos.get(repo, {})
        if repo not in touched and row.get("commit") and row.get("needs_review") and not row["not_mapped_yet"]:
            questions.add(f"{gap} Snapshot {row['commit']}.")
        elif wave or repo in touched:
            report.findings.append(gap)
    components = inventory.domains[provider].get("components", [])
    for relevant, match, message in _unresolved(inventory.coverage, provider, components, contract):
        report.notes.append(message)
        if wave and relevant:
            report.findings.append(message)
        elif match:
            questions.add(message)
    return questions
