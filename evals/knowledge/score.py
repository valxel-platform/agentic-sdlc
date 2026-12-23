"""Measure context coverage independently of disclosure and program safety."""

from valxel_sdlc import knowledge

from . import paraphrase
from .cases import Case, cases
from .program import evaluate

BUDGET = 12000


def rendered(case, text):
    lines = text.splitlines()
    shown = {}
    for kind, rid in case.expected | case.forbidden_full:
        if kind == "contract":
            repo, op = rid.split(" ", 1)
            if any(
                line.startswith(f"- {repo}: ") and op in line.partition("): ")[2].removesuffix(" ...").split(", ")
                for line in lines
            ):
                shown[kind, rid] = True
            continue
        for i, line in enumerate(lines):
            if line.startswith(f"- {rid} ("):
                shown[kind, rid] = kind != "decision" or (i + 1 < len(lines) and lines[i + 1].startswith("  "))
    return grade(case, shown, set(), set(), False)


def selected(case, selection):
    shown = {(r["kind"], r["id"]): r["full"] for r in selection.shown}
    left = {(r["kind"], r["id"]) for r in selection.left_out}
    unread = {r["source"] for r in selection.unread if r["error"]}
    return grade(case, shown, left, unread, selection.unresolved)


def names(keys):
    return sorted(f"{kind} {rid}" for kind, rid in keys)


def grade(case: Case, shown, left, unread, unresolved):
    hits = case.expected.intersection(shown)
    full = {k for k in shown if shown[k]}
    missed = case.expected - hits
    stale = case.forbidden_full & full
    return {
        "expected": len(case.expected),
        "full": names(hits & full),
        "title_only": names(hits - full),
        "missed": names(missed),
        "undisclosed": names(missed - left),
        "overlap": names(left & shown.keys()),
        "stale_full": names(stale),
        "unread": sorted(unread),
        "unread_ok": unread == case.unread,
        "unresolved": unresolved,
        "pass": not (missed or stale or unresolved or left & shown.keys()) and unread == case.unread,
    }


def report():
    select = getattr(knowledge, "select", None)
    scores = {}
    for case in cases():
        if select is None:
            scores[case.name] = rendered(case, knowledge.render(case.pack, max_chars=BUDGET))
        else:
            scores[case.name] = selected(case, select(case.pack, case.task(), "architect", BUDGET))
    return {
        "engine": "select" if select else "render",
        "budget": BUDGET,
        "hits": sum(len(s["full"]) + len(s["title_only"]) for s in scores.values()),
        "expected": sum(s["expected"] for s in scores.values()),
        "D19": scores,
        "D10": {"complete": evaluate(False), "omitted": evaluate(True)},
        "paraphrase": paraphrase.measure() if select else {},
    }
