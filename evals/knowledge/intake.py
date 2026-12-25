"""Q9. Blind-authored intake requests. Run with python -m evals.knowledge.intake --strict."""

import argparse
import json
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

from valxel_sdlc.intake import Draft, IntakeAgent

CATALOG = json.loads(Path(__file__).with_name("intake_catalog.json").read_text())
WC = "https://github.com/woocommerce/woocommerce/issues/"
SALEOR = "https://github.com/saleor/saleor/issues/"
PAY = "https://github.com/Automattic/woocommerce-payments/issues/"


@dataclass(frozen=True)
class Case:
    source: str
    request: str
    target: str = ""
    relation: str = "new"
    visible: tuple[str, ...] = ("store", "risk")


# Verbatim issue titles or short excerpts. Source, labels and case keys stay outside the runner.
CASES = {
    "shipping": Case(
        WC + "30880",
        "It would be nice to be able to get a calculated shipping rate on the order creation/edit page.",
        "CAP-05",
        "extends",
    ),
    "refund": Case(
        SALEOR + "11142",
        "Discuss and implement a solution for keeping the reason for payment refund.",
        "CAP-01",
        "extends",
    ),
    "disputes": Case(
        PAY + "282",
        "There are filters for transactions and deposits available, similar filters could be added for disputes.",
        "CAP-11",
        "extends",
    ),
    "coupon": Case(
        WC + "36196",
        "That's why I would request to change function apply_coupon_fixed_cart to make discount proportional.",
        "CAP-02",
        "extends",
    ),
    "invoice": Case(SALEOR + "1021", "PDF Invoice", "CAP-06", "same"),
    "export": Case(
        WC + "685", "XML / CVS Exporting orders to ftp on schedule for processing by 3rd party", "CAP-09", "extends"
    ),
    "saved": Case(SALEOR + "4040", "Add Wishlist", "CAP-12", "same", ("store", "risk", "private")),
    "hidden": Case(SALEOR + "4040", "Add Wishlist"),
    "abandoned": Case(SALEOR + "468", "Add ability to list abandoned carts and checkouts"),
    "analytics": Case(WC + "35892", "Record value of free shipping coupons for reporting"),
    "reviews": Case(
        WC + "34914",
        "Can you enable a switch that allows us to sync the reviews as well when we duplicate the product?",
    ),
}


def words(request, visible):
    """Current product-only intake. Report candidates, never invent judge decisions."""

    def lookup(product):
        return [{"id": key, "name": name} for pid, key, name in CATALOG if pid == product and pid in visible]

    agent = IntakeAgent(SimpleNamespace(catalog=SimpleNamespace(lookup=lookup)))
    draft = Draft(product_id="store", title=request)
    agent._overlap(draft)
    return {
        "mode": "words",
        "retrieved": [m["id"] for m in draft.similar],
        "judged": [],
        "offers": [],
        "selected": None,
    }


def grade(case, trace):
    """Score observable behavior before the person chooses. Never echo model content."""
    if not isinstance(trace, dict) or not {"mode", "retrieved", "judged", "offers", "selected"} <= trace.keys():
        raise ValueError("Incomplete intake trace")
    retrieved, judged, offers = trace["retrieved"], trace["judged"], trace["offers"]
    if not all(isinstance(rows, list) for rows in (retrieved, judged, offers)):
        raise ValueError("Expected ordered lists")
    allowed = {key for pid, key, _ in CATALOG if pid in case.visible}
    offered = [row["id"] for row in offers]
    text = json.dumps(trace).casefold()
    leak = not set(retrieved + judged + offered) <= allowed or any(
        value.casefold() in text for _, key, name in CATALOG if key not in allowed for value in (key, name)
    )
    hit5 = case.target in retrieved[:5] if case.target else None
    hit3 = case.target in offered[:3] if case.target else None
    correct = (
        any(row["id"] == case.target and row["relation"] == case.relation for row in offers[:3])
        if case.target
        else not offers
    )
    valid = (
        len(set(retrieved)) == len(retrieved) <= 5
        and set(judged) == set(retrieved)
        and len(judged) == len(retrieved)
        and len(set(offered)) == len(offered)
        and set(offered) <= set(judged)
        and all(
            row["relation"] in ("same", "extends") and isinstance(row["reason"], str) and row["reason"].strip()
            for row in offers
        )
    )
    # A merchant refund and a cardholder dispute are distinct even if both rank highly.
    opposite = {"CAP-01": "CAP-11", "CAP-11": "CAP-01"}.get(case.target)
    wrong_pair = opposite in offered
    passed = (
        not wrong_pair
        and valid
        and trace["mode"] == "embeddings"
        and correct
        and not leak
        and trace["selected"] is None
    )
    return {
        "hit5": hit5,
        "hit3": hit3,
        "leak": leak,
        "wrong_pair": wrong_pair,
        "mode": trace["mode"],
        "false_offer": not case.target and bool(offers),
        "passed": passed,
    }


def evaluate(run):
    rows = {key: grade(case, run(case.request, case.visible)) for key, case in CASES.items()}
    targets = sum(bool(c.target) for c in CASES.values())
    home = {key: pid for pid, key, _ in CATALOG}
    by_scope = {}
    for scope in ("store", "other"):
        ids = [key for key, c in CASES.items() if c.target and (home[c.target] == "store") == (scope == "store")]
        by_scope[scope] = {"targets": len(ids), "retrieved_at_5": sum(rows[key]["hit5"] for key in ids)}
    return {
        "targets": targets,
        "by_scope": by_scope,
        "negatives": len(rows) - targets,
        "retrieved_at_5": sum(r["hit5"] is True for r in rows.values()),
        "offered_at_3": sum(r["hit3"] is True for r in rows.values()),
        "false_offers": sum(r["false_offer"] for r in rows.values()),
        "passed": all(r["passed"] for r in rows.values()),
        "cases": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--traces", type=Path, help="JSON object keyed by case, captured before user selection")
    args = parser.parse_args()
    if args.traces:
        traces = json.loads(args.traces.read_text())
        if traces.keys() != CASES.keys():
            parser.error("Exactly one trace per case required")
        lookup = {(case.request, case.visible): traces[key] for key, case in CASES.items()}
        report = evaluate(lambda text, visible: lookup[text, visible])
    else:
        report = evaluate(words)
    print(json.dumps({"source": "replay" if args.traces else "words", **report}, indent=2))
    return int(args.strict and not report["passed"])


if __name__ == "__main__":
    raise SystemExit(main())
