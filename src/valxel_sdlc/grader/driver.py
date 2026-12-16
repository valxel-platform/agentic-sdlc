"""The driver (ADR 0018, T-203): runs cases through the candidate tool as deployed, in an eval install.

For each case it creates a feature through the tool's API, seeded at the phase the case tests from
the documents people approved before it (or from intake, for an end-to-end case), then decides what
waits as the case says people did, as the test approver. The candidate's own writer-critic loop does
the work; the cases it captures come back through the feed (grader.feed) and are graded in tiers.
"""

from __future__ import annotations

import json
import time
import urllib.request

from ..graph.routing import PHASE_SPECS_GATE
from ..state import PHASES
from . import feed

GATE_OF = {phase: gate for gate, phase in PHASE_SPECS_GATE.items()}
SEEDABLE = PHASES[:5]  # discovery to plan: from build on, a feature needs its repos


def seed_for(case: dict) -> dict | None:
    """The seed that starts a feature at the case's phase: the documents before it, as approved, and
    the gates before it. None for a case that starts at intake."""
    phase = case.get("phase", "")
    if phase not in SEEDABLE or phase == "discovery":
        return None
    before = list(PHASES[:PHASES.index(phase)])
    parents = (case.get("ctx") or {}).get("parent_texts") or {}
    return {"phase": phase, "before": before, "gates": [GATE_OF[p] for p in before if p in GATE_OF],
            "artifacts": {kind: {"phase": "", "content": text} for kind, text in parents.items()}}


def decisions_for(case: dict) -> dict:
    """What people decided at the case's gate, for the test approver to decide the same."""
    label = case.get("label") or {}
    gate = GATE_OF.get(case.get("phase", ""))
    if not gate or not label.get("decision"):
        return {}
    return {gate: [{k: label[k] for k in ("decision", "feedback") if label.get(k)}]}


def _post(base: str, path: str, body: dict, k: bytes, opener) -> dict:
    headers = {"Authorization": f"Bearer {feed.token(k)}", "Content-Type": "application/json"}
    req = urllib.request.Request(f"{base.rstrip('/')}{path}", data=json.dumps(body).encode(),  # noqa: S310
                                 method="POST", headers=headers)
    with opener(req, timeout=60) as r:
        return json.loads(r.read())


def run_case(base: str, case: dict, k: bytes, *, opener=urllib.request.urlopen, wait_s: float = 5.0,
             max_polls: int = 120, sleep=time.sleep) -> dict:
    """One trial of one case: created, driven until nothing waits on the test approver, or it times out."""
    made = _post(base, "/internal/evals/features",
                 {"product_id": case["product_id"], "title": f"eval {case['id']}", "seed": seed_for(case),
                  "description": (case.get("ctx") or {}).get("description", "")}, k, opener)
    fid, decisions = made["feature_id"], decisions_for(case)
    for _ in range(max_polls):
        got = _post(base, f"/internal/evals/features/{fid}/drive", {"decisions": decisions}, k, opener)
        if got.get("status") in ("done", "failed", "stopped") or not got.get("pending"):
            return {"case_id": case["id"], "feature_id": fid, "status": got.get("status")}
        sleep(wait_s)
    return {"case_id": case["id"], "feature_id": fid, "status": "timed_out"}
