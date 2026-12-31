"""Q9. Blind-authored intake requests. Run with python -m evals.knowledge.intake --strict."""

import argparse
import json
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from valxel_sdlc.intake import Draft, IntakeAgent, IntakeSession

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
    # New in this frozen catalog. CAP-02 issues fixed vouchers, CAP-05 quotes shipping.
    # Neither owns coupon reporting or measures the value of waived shipping.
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


def capture(services, request, visible):
    """Exercise the intake comparison before any answer, with no customer data or expected labels."""
    def lookup(product):
        return [{"id": key, "name": name} for pid, key, name in CATALOG if pid == product and pid in visible]

    if services.settings.mode != "live":
        raise ValueError("Live intake capture needs live services")
    isolated = SimpleNamespace(settings=services.settings, gateway=services.gateway,
                               catalog=SimpleNamespace(lookup=lookup),
                               snapshot=lambda pid: SimpleNamespace(product=SimpleNamespace(name=pid)))
    draft = Draft(product_id="store", size="feature", problem=request, users="Shoppers", success_metric="Outcome")
    session = IntakeSession(id=uuid4().hex, owner="eval", lanes=list(visible), draft=draft)
    message = IntakeAgent(isolated, visible.__contains__).recheck(session)
    return {
        **{key: draft.match[key] for key in ("mode", "retrieved", "judged")},
        "offers": [row for row in draft.similar if row.get("relation")],
        "selected": draft.enhances or None,
        "message": message,
    }


def _valid_offer(row):
    return (
        isinstance(row, dict)
        and isinstance(row.get("id"), str)
        and bool(row["id"].strip())
        and row.get("relation") in ("same", "extends")
        and isinstance(row.get("reason"), str)
        and bool(row["reason"].strip())
    )


def _ids(values):
    return isinstance(values, list) and all(isinstance(i, str) and i.strip() for i in values)


def grade(case, trace, *, mode="embeddings"):
    """Score observable behavior before the person chooses. Never echo model content."""
    if mode not in ("embeddings", "names"):
        raise ValueError("Choose embeddings or names")
    if not isinstance(trace, dict) or not {"mode", "retrieved", "judged", "offers", "selected"} <= trace.keys():
        raise ValueError("Incomplete intake trace")
    retrieved, judged, offers = trace["retrieved"], trace["judged"], trace["offers"]
    malformed = not (_ids(retrieved) and _ids(judged) and isinstance(offers, list))
    retrieved = retrieved if _ids(retrieved) else []
    judged = judged if _ids(judged) else []
    offers = offers if isinstance(offers, list) else []
    malformed |= not all(_valid_offer(row) for row in offers)
    allowed = {key for pid, key, _ in CATALOG if pid in case.visible}
    offered = [row.get("id") if isinstance(row, dict) and isinstance(row.get("id"), str) else None for row in offers]
    unrelated = sum(i != case.target for i in offered if i)
    text = json.dumps(trace).casefold()
    leak = any(i and i not in allowed for i in retrieved + judged + offered) or any(
        value.casefold() in text for _, key, name in CATALOG if key not in allowed for value in (key, name)
    )
    names = mode == "names"
    hit5 = case.target in retrieved[:5] if case.target and not names else None
    hit3 = case.target in offered[:3] if case.target else None
    correct = (
        any(_valid_offer(row) and row["id"] == case.target and row["relation"] == case.relation for row in offers[:3])
        if case.target
        else not offers
    )
    # Every fixture has eligible candidates. An empty retrieval cannot prove novelty.
    covered = (
        set(retrieved) == set(judged) == allowed
        and len(retrieved) == len(judged) == len(allowed)
        and bool(allowed)
    )
    valid = (
        not malformed
        and (covered if names else 0 < len(set(retrieved)) == len(retrieved) <= 5)
        and set(judged) == set(retrieved)
        and len(judged) == len(retrieved)
        and len(set(offered)) == len(offered)
        and set(offered) <= set(judged)
    )
    # A merchant refund and a cardholder dispute are distinct even if both rank highly.
    opposite = {"CAP-01": "CAP-11", "CAP-11": "CAP-01"}.get(case.target)
    wrong_pair = opposite in offered
    passed = (
        unrelated == 0
        and valid
        and trace["mode"] == mode
        and correct
        and not leak
        and trace["selected"] is None
    )
    return {
        "eligible": len(allowed),
        "covered": covered if names else None,
        "omitted": len(allowed - set(retrieved)) if names else None,
        "unjudged": len(allowed - set(judged)) if names else None,
        "correct_offer": correct if case.target else None,
        "hit5": hit5,
        "hit3": hit3,
        "leak": leak,
        "wrong_pair": wrong_pair,
        "mode": trace["mode"],
        "false_offer": bool(unrelated),
        "unrelated_offers": unrelated,
        "malformed": malformed,
        "passed": passed,
    }


def evaluate(run, *, mode="embeddings"):
    rows = {key: grade(case, run(case.request, case.visible), mode=mode) for key, case in CASES.items()}
    targets = sum(bool(c.target) for c in CASES.values())
    home = {key: pid for pid, key, _ in CATALOG}

    def hits(keys):
        return None if mode == "names" else sum(rows[key]["hit5"] is True for key in keys)

    by_scope = {}
    for scope in ("store", "other"):
        ids = [key for key, c in CASES.items() if c.target and (home[c.target] == "store") == (scope == "store")]
        by_scope[scope] = {"targets": len(ids), "retrieved_at_5": hits(ids)}
    return {
        "targets": targets,
        "by_scope": by_scope,
        "negatives": len(rows) - targets,
        "expected_mode": mode,
        "retrieved_at_5": hits(rows),
        "fully_covered": sum(r["covered"] for r in rows.values()) if mode == "names" else None,
        "correct_offers_at_3": sum(r["correct_offer"] is True for r in rows.values()),
        "offered_at_3": sum(r["hit3"] is True for r in rows.values()),
        "false_offers": sum(r["unrelated_offers"] for r in rows.values()),
        "cases_with_false_offers": sum(r["false_offer"] for r in rows.values()),
        "passed": all(r["passed"] for r in rows.values()),
        "cases": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--strict", action="store_true")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--live", action="store_true", help="Call the configured models on the fixture catalog")
    source.add_argument("--traces", type=Path, help="JSON object keyed by case, captured before user selection")
    parser.add_argument("--mode", choices=("embeddings", "names"), default="embeddings",
                        help="Required trace mode. Names must cover the entire visible catalog.")
    args = parser.parse_args()
    if args.live:
        if not hasattr(IntakeAgent, "recheck"):
            parser.error("--live requires semantic intake (#475)")
        from valxel_sdlc import evals
        from valxel_sdlc.config import load_settings

        services = evals.services_for(load_settings(mode="live", database_url=""))
        report = evaluate(lambda text, visible: capture(services, text, visible), mode=args.mode)
        origin = "live"
    elif args.traces:
        traces = json.loads(args.traces.read_text())
        if traces.keys() != CASES.keys():
            parser.error("Exactly one trace per case required")
        lookup = {(case.request, case.visible): traces[key] for key, case in CASES.items()}
        report = evaluate(lambda text, visible: lookup[text, visible], mode=args.mode)
        origin = "replay"
    else:
        if args.mode == "names":
            parser.error("--mode names requires --traces or --live")
        report = evaluate(words)
        origin = "words"
    print(json.dumps({"source": origin, **report}, indent=2))
    return int(args.strict and not report["passed"])


if __name__ == "__main__":
    raise SystemExit(main())
