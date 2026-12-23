"""Requests before the architecture names a repo, when every record is ranked (ADR 0019, section 4).

Each request asks for one capability among unrelated ones, once in the record's words and three times
reworded, beside as many unrelated decisions. Together they overflow the fixed budget, so being shown
takes being ranked. A miss says how far word matching goes; it blocks nothing.
"""

from valxel_sdlc import knowledge

from . import cases

SIZES = (40, 100, 200, 400, 600)  # the last two overflow the wide budget too
FIXED, WIDE = 12000, 70000  # characters: knowledge.yaml's max_chars, and an adaptive 20,000 tokens
CAP = ("capability", "PAY-CAP-1")
NAME = "Reverse a settled card payment"
REQUESTS = {
    "same words": "Reverse a settled card payment from the back office",
    "some shared words": "Let support staff reverse a payment that already went through",
    "no shared words": "Give shoppers their money back after checkout",
    "domain synonym": "Add refunds to the merchant console",
}
UNRELATED = ("Schedule stock counts per warehouse", "Print shelf labels in bulk", "Approve supplier onboarding forms",
             "Track cold storage temperatures", "Plan delivery routes by district", "Archive old catalog images")


def pack(size):
    others = [{"id": f"OPS-CAP-{i}", "name": f"{UNRELATED[i % len(UNRELATED)]} {i}"} for i in range(size)]
    middle = size // 2  # neither first nor last, so its place in the list doesn't help
    return {"architecture": cases.pack(size)["architecture"], "capabilities": {"live": [*others[:middle], {"id": CAP[1], "name": NAME}, *others[middle:]]}}


def measure():
    out = {}
    for budget in (FIXED, WIDE):
        for size in SIZES:
            for name, request in REQUESTS.items():
                sel = knowledge.select(pack(size), {"title": request, "description": "", "repos": [], "changing": []},
                                       "architect", budget)
                shown = {(r["kind"], r["id"]) for r in sel.shown}
                left = {(r["kind"], r["id"]) for r in sel.left_out}
                out[f"{name}, {size} unrelated, {budget} characters"] = {
                    "pass": CAP in shown, "disclosed": CAP in shown or CAP in left, "omitted": len(left)}
    return out
