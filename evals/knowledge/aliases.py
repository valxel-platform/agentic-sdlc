"""Step 8 of #446. Run python -m evals.knowledge.aliases [--blind FILE] [--strict].

The built-in probes exercise the mechanism only. For an independent run, ask a person
who has not seen the glossary or record titles for natural requests about returning
a charge, receiving merchandise back and an unrelated meaning of "return". Have a
reviewer label them after collection. Supply private JSON pairs [label, request]
using card, stock and neither. Only row numbers and results are printed.
"""

import argparse
import json
from pathlib import Path

from valxel_sdlc import knowledge

from .paraphrase import FIXED, UNRELATED

CARD, STOCK = "PAY-CAP-31", "OPS-CAP-42"
TARGETS = {CARD, STOCK}
EXPECTED = {"card": CARD, "stock": STOCK, "neither": None}
STALE = "PAY-CAP-9999"
PROBES = [
    ("card", "Let the cashier give the shopper their money back"),
    ("stock", "Allow the depot to take goods back"),
    ("card", "Issue a refund from the help desk"),
    ("stock", "Start a restock from the help desk"),
    ("stock", "Log a depot intake for the supervisor"),
    ("neither", "Return to the previous page after saving"),
    ("neither", "Show the money backdrop in the banner"),
    ("neither", "Find an archived voucher"),
]


def pack():
    # Both targets sit beyond the budget when tied. No target title shares an alias word.
    live = [{"id": f"INV-CAP-{i}", "name": f"{UNRELATED[i % len(UNRELATED)]} {i}"} for i in range(400)]
    live.extend([{"id": CARD, "name": "Reverse a settled card payment"},
                 {"id": STOCK, "name": "Register inbound merchandise"}])
    terms = [
        {"term": "Refund", "meaning": "Compensate purchaser", "aliases": ["money back", "return"],
         "records": [CARD]},
        {"term": "Restock", "meaning": "Replenish inventory", "aliases": ["take goods back", "return"],
         "records": [STOCK]},
        {"term": "Inbound merchandise", "meaning": "Physical receipts", "aliases": ["depot intake"]},
        {"term": "Obsolete", "meaning": "Legacy entry", "aliases": ["archived voucher"], "records": [STALE]},
    ]
    return {"architecture": {"terms": terms}, "capabilities": {"live": live}}


def grade(selection, expected):
    def ids(rows):
        return {r["id"] for r in rows if r["kind"] == "capability"}

    shown, omitted = ids(selection.shown), ids(selection.left_out)
    wanted = {expected} if expected else set()
    actual = shown & TARGETS
    known = shown | omitted
    complete = known >= TARGETS and STALE not in known and not (shown & omitted)
    fits = not selection.unresolved and len(selection.text) <= FIXED
    return {"pass": complete and fits and actual == wanted, "missing": sorted(wanted - actual),
            "unexpected": sorted(actual - wanted), "complete": complete, "fits": fits}


def validate(data):
    if not isinstance(data, list) or not all(
        isinstance(pair, list) and len(pair) == 2 and all(isinstance(x, str) and x.strip() for x in pair)
        for pair in data
    ):
        raise ValueError("Expected JSON pairs of label and nonempty request")
    if {label for label, _ in data} != set(EXPECTED):
        raise ValueError("Include all three labels and no others")
    provided = {" ".join(t.casefold().split()) for _, t in data}
    if provided & {t.casefold() for _, t in PROBES}:
        raise ValueError("Exclude built-in probes from independent runs")
    if len(provided) != len(data):
        raise ValueError("Use distinct requests")
    return data


def measure(requests):
    results = []
    for i, (label, request) in enumerate(requests, 1):
        for role in ("discovery", "spec"):
            task = {"title": request, "description": "", "repos": [], "changing": []}
            selection = knowledge.select(pack(), task, role, FIXED)
            results.append({"row": i, "role": role, **grade(selection, EXPECTED[label])})
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--blind", type=Path)
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args()
    rows = measure(validate(json.loads(args.blind.read_text(encoding="utf-8"))) if args.blind else PROBES)
    hits = sum(row["pass"] for row in rows)
    print(json.dumps({"suite": "independent input" if args.blind else "synthetic", "hits": hits,
                      "total": len(rows), "results": rows}, indent=2))
    return int(args.strict and hits != len(rows))


if __name__ == "__main__":
    raise SystemExit(main())
