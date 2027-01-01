"""Step 10 of #446. Offline selection baseline for ADR 0021 §3 and ADR 0022 §§5-6.

The provisional boundary is pack.domains, task.domains and task.domain. The
selector gets the entire authorized pack. Never prefilter it to the expected scope.
The fixture models an already agreed API, not the agreement or integration step.
"""
import argparse
import json
from dataclasses import dataclass

from valxel_sdlc.knowledge import select

DOMAINS = ("scheduling", "billing", "labs", "notes", "pharmacy")
PAIR = DOMAINS[:2]


def services(domain):
    return [f"clinic/{domain}-{n:02}" for n in range(1, 9)]


@dataclass
class Case:
    name: str
    role: str
    pack: dict
    scope: tuple
    focus: str = ""
    budget: int = 70000
    hold: bool = False


def product(mapped=True, heavy=False):
    rules, decisions, terms, caps, apis = [], [], [], [], {}
    domains = {}
    for d in ("all", *DOMAINS):
        repos = services(d) if d != "all" else []
        if mapped and repos:
            domains[d] = dict(name=d.title(), purpose=f"Purpose-{d}", components=repos)
        owner = f"domain:{d}" if mapped and repos else "product"
        terms.append(dict(term=f"Term-{d}", meaning=f"Meaning-{d}", owner=owner))
        if repos:
            caps.append(dict(id=f"CAP-{d.upper()}-01", name=f"Capability-{d}", owner=owner))
        for n, repo in enumerate(repos or ["product"], 1):
            suffix = f"{d.upper()}-{n:02}"
            key = f"BR-{suffix}"
            scope = dict(owner=repo, repos=[repo] if repos else [])
            why = f"Evidence for {key}."
            if heavy and repos:
                why += " Required for safety." * 45
            rules.append(dict(id=key, statement=f"Constraint-{suffix}", why=why, status="in_force", **scope))
            decisions.append(dict(id=f"ADR-{suffix}", title=f"Decision-{suffix}", status="accepted",
                                  decision=f"Rationale for ADR-{suffix}.", **scope))
            if repos:
                operation = "POST /fees" if repo == "clinic/billing-01" else f"GET /{d}/{n:02}"
                apis[repo] = dict(title=f"Interface-{suffix}", version="v1", operations=[operation])
        if mapped and repos:
            rules.append(dict(id=f"BR-{d.upper()}-00", owner=owner, repos=repos, statement=f"Shared-{d}",
                              why=f"Domain rationale-{d}.", status="in_force"))
    pack = dict(architecture=dict(rules=rules, adrs=decisions, terms=terms, components=list(apis)),
                contracts=dict(apis=apis), capabilities=dict(live=caps))
    if mapped:
        # Keep the bindings explicit and independent of the selector's reach logic.
        for suffix, binding in [
            ("CROSS-01", dict(owner="clinic/billing-01", repos=["clinic/billing-01", "clinic/scheduling-03"])),
            ("LEGACY-01", dict(repos=["clinic/scheduling-04"])),
            ("GLOBAL-01", dict(repos=[])),
        ]:
            rules.append(dict(id=f"BR-{suffix}", statement=f"Constraint-{suffix}", status="in_force",
                              why=f"Evidence for BR-{suffix}.", **binding))
            decisions.append(dict(id=f"ADR-{suffix}", title=f"Decision-{suffix}", status="accepted",
                                  decision=f"Rationale for ADR-{suffix}.", **binding))
        pack["domains"] = domains
        pack["links"] = [dict(type="calls", from_kind="repo", from_id="clinic/scheduling-01",
                              to_kind="repo", to_id="clinic/billing-01", note="POST /fees")]
    return pack


def cases():
    yield Case("no-map", "architect", product(False), DOMAINS)
    broken_map = product(False)
    broken_map["errors"] = {"domains": "invalid domains.yaml"}
    yield Case("unreadable-map", "spec", broken_map, PAIR, hold=True)
    yield Case("labs-spec", "spec", product(), ("labs",))
    yield Case("combined-spec", "spec", product(), PAIR)
    for d in DOMAINS:
        yield Case(f"design-{d}", "architect", product(), PAIR if d in PAIR else (d,), d)
    for d in PAIR:
        yield Case(f"fit-{d}", "spec", product(heavy=True), (d,), budget=13000)
    yield Case("combined-overflow", "spec", product(heavy=True), PAIR, budget=13000, hold=True)
    yield Case("design-overflow", "architect", product(), PAIR, PAIR[0], budget=600, hold=True)
    broken = product()
    broken["architecture"]["unreadable"] = [{"path": "rules/BR-BILLING-01.yaml", "error": "invalid"}]
    yield Case("unreadable", "spec", broken, PAIR, hold=True)


def expected(case):
    """Enumerate record identities and body markers without calling selector ranking or formatting."""
    arch = case.pack["architecture"]
    design = case.role == "architect"
    domains = (case.focus,) if case.focus else case.scope
    owners = {"product", *(f"domain:{d}" for d in domains), *(r for d in domains for r in services(d))}

    def applies(record):
        bindings = set(record.get("repos", []))
        if record.get("owner"):
            bindings.add(record["owner"])
        return not bindings or bool(bindings & owners)

    for r in arch["rules"]:
        yield "rule", r["id"], applies(r), (r["statement"], r["why"])
    for a in arch["adrs"]:
        yield "decision", a["id"], design and applies(a), (a["title"], a["decision"])
    for t in arch["terms"]:
        yield "term", t["term"], t["owner"] in owners, (t["meaning"],)
    for c in case.pack["capabilities"]["live"]:
        yield "capability", c["id"], c["owner"] in owners, (c["name"],)
    for repo, api in case.pack["contracts"]["apis"].items():
        yield "contract", repo, design, (api["title"] + " " + api["version"],)
        for op in api["operations"]:
            yield "contract", f"{repo} {op}", design, (op,)


def summaries(case):
    return [v["purpose"] for d, v in case.pack.get("domains", {}).items()
            if d not in ((case.focus,) if case.focus else case.scope)]


def grade_hold(case, view):
    sources = [item["source"] for item in view.unread]
    if case.name == "unreadable-map":
        evidence = "domains" in sources
    elif case.name == "unreadable":
        evidence = "architecture record rules/BR-BILLING-01.yaml" in sources
    else:
        evidence = not sources and any(word in view.why.lower() for word in ("fit", "budget", "overflow"))
    return {"pass": bool(view.unresolved and view.why.strip() and evidence), "held": view.unresolved,
            "reason": view.why, "unread": sources}


def grade(case, view):
    if case.hold:
        return grade_hold(case, view)
    missing, extra, mismatch = [], [], []
    shown = {(r["kind"], r["id"]): r["full"] for r in view.shown}
    for kind, key, wanted, markers in expected(case):
        detail = shown.pop((kind, key), None)
        if wanted and detail is not True:
            missing.append(key)
        if not wanted and detail is not None:
            extra.append(key)
        # Operations render under their API header, not as the composite metadata ID.
        tokens = markers if kind == "contract" and " " in key else (key, *markers)
        if any((t in view.text) != wanted for t in tokens):
            mismatch.append(key)
    if case.role == "architect":
        lines = view.text.splitlines()
        for repo, api in case.pack["contracts"]["apis"].items():
            for label, data in [(repo, api["title"] + " " + api["version"]),
                                (repo + " operations", ", ".join(api["operations"]))]:
                # A competing version or operation must fail even if the agreed one also appears.
                prefix = f"- {label}: "
                if [line for line in lines if line.startswith(prefix)] != [prefix + data]:
                    mismatch.append(label)
    extra.extend(key for kind, key in shown if kind not in ("domain", "component", "overview"))
    mismatch.extend(t for t in summaries(case) if t not in view.text)
    duplicate = len(view.shown) != len({(r["kind"], r["id"]) for r in view.shown})
    over = len(view.text) > case.budget
    ok = not (missing or extra or mismatch or duplicate or view.unresolved or view.unread or over)
    return {"pass": ok, "missing": missing, "extra": extra, "prompt": mismatch, "duplicate": duplicate,
            "held": view.unresolved, "chars": len(view.text), "budget": case.budget}


def run(case):
    task = {"title": "Charge a no-show fee"}
    if "domains" in case.pack:
        task["domains"] = list(case.scope)
        if case.focus:
            task["domain"] = case.focus
    return grade(case, select(case.pack, task, case.role, case.budget))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args()
    rows = {case.name: run(case) for case in cases()}
    print(json.dumps(rows, indent=2))
    return int(args.strict and not all(row["pass"] for row in rows.values()))


if __name__ == "__main__":
    raise SystemExit(main())
