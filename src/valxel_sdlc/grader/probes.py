"""Critic probes and the sampled judge (ADR 0018, T-205, T-206).

A probe takes a document people approved, removes one section a checklist item needs (a planted
defect, evals/defects/), and asks the critic again: did it catch it, at a `missing:` location? The
same document unchanged is a valid one: did the critic leave it alone? The sampled judge is the
critic re-reading what people decided on: does it agree with them? Its agreement is its calibration;
a judge score counts only where that is high enough. All on the eval gateway's key, in a session of
its own: the feature, its gate and its people never see any of it.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from ..config import _repo_root
from ..eval_case import EvalCase, people_approved

DEFECTS = _repo_root() / "evals" / "defects"


def defects(phase: str = "", root: Path = DEFECTS) -> list[dict]:
    out: list[dict] = []
    for f in sorted(root.glob("*.yaml")):
        out += [d for d in yaml.safe_load(f.read_text()) or [] if not phase or d["phase"] == phase]
    return out


def plant(text: str, defect: dict) -> str | None:
    """The document without the section `defect['remove']` matches (its heading to the next heading of the
    same or a higher level), or None when it has no such section."""
    lines = text.splitlines(keepends=True)
    pat = re.compile(defect["remove"])
    for i, line in enumerate(lines):
        if pat.match(line.rstrip("\n")):
            level = len(line) - len(line.lstrip("#"))
            end = next((j for j in range(i + 1, len(lines))
                        if lines[j].startswith("#") and len(lines[j]) - len(lines[j].lstrip("#")) <= level), len(lines))
            return "".join(lines[:i] + lines[end:])
    return None


def _critic(services, case: EvalCase, content: str):
    from ..evaluators.critic import critique
    from ..graph.phase import PHASE_SPECS

    return critique(services, phase=case.phase, rubric_skills=PHASE_SPECS[case.phase].critic_skills,
                    content=content, ctx=case.ctx)


def probe(services, case: EvalCase, defect: dict | None, critic=_critic) -> dict | None:
    """One critic trial on an approved document: with a planted defect, or as it is (defect None)."""
    base = {"kind": "critic", "phase": case.phase, "case_id": case.id, "product_id": case.product_id,
            "defect": defect["id"] if defect else None}
    if defect is None:
        v = critic(services, case, case.output)
        return {**base, "rejected": not v.passed}
    planted = plant(case.output, defect)
    if planted is None:
        return None
    v = critic(services, case, planted)
    item: dict = next((i for i in v.items if i.get("id") == defect["item"]), {})
    caught = not item.get("met", True)
    return {**base, "caught": caught, "located": caught and item.get("located") == "missing",
            "invented_location": any(i.get("located") == "nowhere" for i in v.items)}


def judge(services, case: EvalCase, critic=_critic) -> dict | None:
    """The sampled judge on one decided case: does the critic, on what people decided on, agree?"""
    expected = people_approved(case)
    if expected is None or not case.output:
        return None
    v = critic(services, case, case.output)
    return {"kind": "pair", "phase": case.phase, "case_id": case.id, "product_id": case.product_id,
            "critic_agrees": v.passed == expected}
