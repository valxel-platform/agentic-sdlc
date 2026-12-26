"""ADR 0021 step 2. Compare the real selector with independently specified role expectations."""

import argparse
import json
from dataclasses import dataclass

from valxel_sdlc.knowledge import select

BILL, MEMBER, LEDGER, STOCK = "clinic/billing", "clinic/member", "clinic/ledger", "clinic/stock"
POST = f"{LEDGER} POST /entries"
GET = f"{LEDGER} GET /balances"
REFUND = f"{BILL} POST /refunds"
RULE = "BR-CLN-1"
ALL = "BR-CLN-2"
CALLER = "BR-CLN-3"
ALSO = "BR-CLN-4"
ADR = "ADR-CLN-1"
INC = "INC-CLN-1"
CAP = "CAP-CLN-1"


@dataclass
class Case:
    name: str
    role: str
    pack: dict
    task: dict
    full: tuple[str, ...] = ()
    titles: tuple[str, ...] = ()
    budget: int = 12000
    hold: bool = False


def rule(key, owner, title, also=()):
    repos = [] if owner in ("", "product") else ["/".join(owner.split("/")[:2])]
    return dict(
        id=key, owner=owner, repos=[*repos, *also], statement=title, why=f"Evidence for {key}.", status="in_force"
    )


def edge(source, target, operation):
    return dict(type="calls", from_kind="repo", from_id=source, to_kind="repo", to_id=target, note=operation)


def clinic():
    rules = [
        rule(RULE, BILL, "Refund the original card"),
        rule(ALL, "product", "Audit every change"),
        rule(CALLER, MEMBER, "Check membership age"),
        rule(ALSO, LEDGER, "Retain settlement reference", (BILL,)),
        rule("BR-CLN-5", STOCK, "Restock packaging inventory"),
        rule("BR-CLN-6", LEDGER, "Close ledger daily"),
    ]
    decisions = [
        dict(id=key, title=title, decision=f"Rationale for {key}.", status="accepted", owner=repo, repos=[repo])
        for key, title, repo in [(ADR, "Use refund keys", BILL), ("ADR-CLN-2", "Ledger keys", LEDGER)]
    ]
    apis = {BILL: ["POST /refunds"], LEDGER: ["POST /entries", "GET /balances"], STOCK: ["GET /boxes"]}
    incidents = [
        dict(id=key, component=repo, title=title, cause=f"Cause for {key}.")
        for key, repo, title in [(INC, BILL, "Double refund"), ("INC-CLN-2", STOCK, "Box shortage")]
    ]
    return {
        "architecture": {"rules": rules, "adrs": decisions},
        "contracts": {"apis": {repo: dict(title=repo, version="1", operations=ops) for repo, ops in apis.items()}},
        "incidents": {"incidents": incidents},
        "links": [
            edge(MEMBER, BILL, "POST /refunds"),
            edge(BILL, LEDGER, "POST /entries"),
            edge(LEDGER, STOCK, "GET /boxes"),
        ],
    }


def cases():
    task = {"title": "Refund a card", "repos": [BILL]}
    local = (RULE, ALL, ALSO, ADR, INC, BILL, REFUND)
    coder = (*local, LEDGER, POST)
    yield Case("billing", "coder", clinic(), task, coder)
    yield Case("billing-review", "reviewer", clinic(), task, coder, (CALLER,))
    yield Case("billing-plan", "planner", clinic(), task, (RULE, ALL, ALSO, BILL, REFUND, LEDGER, POST), (ADR,))
    yield Case("billing-incident", "ops", clinic(), task, (INC, ADR))
    # The same product before architecture, without a domain map, is a single domain.
    early = {"title": "Refund the original card", "repos": []}
    all_rules = (RULE, ALL, CALLER, ALSO, "BR-CLN-5", "BR-CLN-6")
    discovery = clinic()
    discovery["capabilities"] = {"live": [{"id": CAP, "name": "Refund a card"}]}
    yield Case("discovery", "discovery", discovery, early, (RULE, CAP), all_rules[1:], 70000)
    yield Case("spec", "spec", clinic(), early, all_rules, budget=70000)
    yield Case(
        "architecture",
        "architect",
        clinic(),
        early,
        (*all_rules, ADR, "ADR-CLN-2", INC, "INC-CLN-2", BILL, REFUND, LEDGER, POST, GET, STOCK, f"{STOCK} GET /boxes"),
        budget=70000,
    )
    repo = "clinic/core"
    parts = [repo + "/billing", repo + "/membership"]
    split = {
        "architecture": {
            "components": parts,
            "rules": [rule(RULE, parts[0], "Refunds"), rule(CALLER, parts[1], "Renewals")],
        }
    }
    yield Case("one-part", "coder", split, dict(task, repos=[repo], components=[parts[0]]), (RULE,))
    yield Case("ambiguous-part", "coder", split, dict(task, repos=[repo]), hold=True)
    # The component inventory and the owner conflict. Do not silently discard the obligation.
    wrong = {"architecture": {"components": parts, "rules": [rule(RULE, repo + "/absent", "Refunds")]}}
    yield Case("unknown-owner", "coder", wrong, dict(task, repos=[repo], components=[parts[0]]), hold=True)
    legacy = rule(RULE, "", "Preserve the original binding")
    legacy["capabilities"] = [CAP]
    yield Case(
        "missing-implements",
        "coder",
        {"architecture": {"rules": [legacy, rule(CALLER, MEMBER, "Renewals")]}, "links": []},
        task,
        (RULE,),
    )
    api = clinic()
    api["links"][1]["note"] = ""
    yield Case("unknown-operation", "coder", api, task, (*coder, GET))
    large = rule(RULE, BILL, "Refunds")
    large["why"] = "Required detail. " * 200
    yield Case("oversized-body", "coder", {"architecture": {"rules": [large]}}, task, budget=800, hold=True)
    unread = {"architecture": {"unreadable": [{"path": "rules/BR-CLN-1.yaml", "error": "invalid"}]}}
    yield Case("unreadable", "spec", unread, early, hold=True)


def key(ident):
    kind = {"BR": "rule", "ADR": "decision", "INC": "incident", "CAP": "capability"}.get(
        ident.split("-")[0], "contract"
    )
    return kind, ident


def prompt_mismatches(case, selection):
    # Check actual prompt content too. An omitted record can still be named in the footer.
    mismatch = []
    arch = case.pack.get("architecture", {})
    for rows, field in [
        (arch.get("rules", []), "why"),
        (arch.get("adrs", []), "decision"),
        (case.pack.get("incidents", {}).get("incidents", []), "cause"),
    ]:
        for row in rows:
            i = row["id"]
            title = row.get("title") or row["statement"]
            wanted = i in case.full + case.titles
            if (
                (i in selection.text) != wanted
                or (title in selection.text) != wanted
                or (row[field].strip() in selection.text) != (i in case.full)
            ):
                mismatch.append(i)
    for cap in case.pack.get("capabilities", {}).get("live", []):
        if cap["id"] not in selection.text or cap["name"] not in selection.text:
            mismatch.append(cap["id"])
    for repo, api in case.pack.get("contracts", {}).get("apis", {}).items():
        if (repo in selection.text) != (repo in case.full):
            mismatch.append(repo)
        for op in api["operations"]:
            if (op in selection.text) != (f"{repo} {op}" in case.full):
                mismatch.append(op)
    return mismatch


def grade(case, selection):
    if case.hold:
        return {"pass": selection.unresolved, "expected_hold": True, "held": selection.unresolved}
    expected = {key(i): True for i in case.full} | {key(i): False for i in case.titles}
    seen = {(r["kind"], r["id"]): r["full"] for r in selection.shown}
    missing = sorted(i for k, i in expected.keys() - seen.keys())
    extra = sorted(i for k, i in seen.keys() - expected.keys())
    detail = sorted(i for k, i in expected.keys() & seen.keys() if expected[k, i] != seen[k, i])
    mismatch = prompt_mismatches(case, selection)
    ok = not (
        missing
        or extra
        or detail
        or mismatch
        or selection.unresolved
        or selection.unread
        or len(selection.text) > case.budget
        or len(seen) != len(selection.shown)
    )
    return {
        "pass": ok,
        "missing": missing,
        "unrelated": extra,
        "wrong_detail": detail,
        "prompt_mismatch": mismatch,
        "held": selection.unresolved,
    }


def report():
    return {c.name: grade(c, select(c.pack, c.task, c.role, c.budget)) for c in cases()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args()
    rows = report()
    print(json.dumps(rows, indent=2))
    return int(args.strict and not all(r["pass"] for r in rows.values()))


if __name__ == "__main__":
    raise SystemExit(main())
