"""A product's governance pull request is its release (ADR 0018, T-208).

A feature pins its product's governance (constitution, lessons) at intake, so merging the pull
request releases it; no tool deploy. Before it merges, the grader replays the product's locked cases
twice, pinned to the base commit and to the head commit, and grades the head against the base in
tiers. A lesson is never judged on the cases it came from: features named in the sources of lessons
the pull request adds are left out. The tool posts the result as the `valxel / product evals` status.
"""

from __future__ import annotations

import copy

from .. import evals
from . import tiers

MAX_CASES = 30


def _pinned(case, sha: str):
    from dataclasses import replace

    ctx = copy.deepcopy(case.ctx)
    if isinstance((ctx.get("governance") or {}).get("product"), dict):
        ctx["governance"]["product"]["sha"] = sha
    return replace(case, ctx=ctx)


def _trials(result: dict) -> list[dict]:
    return [{"kind": "pair", "phase": r["phase"], "case_id": r["case_id"], "passed": r.get("passed"),
             "must_met": r.get("must_met"), "critic_agrees": r.get("critic_agrees"), "cost_usd": r.get("cost_usd"),
             "followed": r.get("followed"), "weakened": r.get("weakened")} for r in result.get("results") or []]


def check(services, req: dict, *, sources=None, run=None, bar: dict | None = None) -> dict:
    """{'state': passed | below_bar, 'says'} for a governance pull request."""
    run = run or (lambda cases: evals.run(evals.services_for(services.settings), cases))
    held_out = set(sources(services, req) if sources else ())
    cases = [c for c in services.evals.cases(product_id=req["product_id"], stable=True)
             if evals.locked(c.id) and c.feature_id not in held_out][:MAX_CASES]
    if not cases:
        return {"state": "passed", "says": "No locked cases for this product yet: nothing to compare"}
    base = run([_pinned(c, req["base"]) for c in cases])
    head_trials = _trials(run([_pinned(c, req["head"]) for c in cases]))
    v = tiers.verdict(tiers.score(head_trials), tiers.score(_trials(base)), tiers.must_pass(head_trials), bar or {})
    says = ("; ".join(v["below"][:2]) if v["below"] else
            f"No worse than the base on {len(cases)} locked cases" + (f" ({v['unsure'][0]})" if v["unsure"] else ""))
    return {"state": v["state"], "says": says}


def lesson_sources(services, req: dict) -> list[str]:
    """Features named in the sources of lessons the head adds: the cases those lessons came from."""
    from .. import lessons

    e = services.settings.registry[req["product_id"]].governance
    source = getattr(services.governance, "source", None)
    if source is None:
        return []
    before = {x.id for x in lessons.load_dir(source, e.org, e.repo, req["base"])}
    added = [x for x in lessons.load_dir(source, e.org, e.repo, req["head"]) if x.id not in before]
    return sorted({s.split()[0] for x in added for s in x.sources if s})
