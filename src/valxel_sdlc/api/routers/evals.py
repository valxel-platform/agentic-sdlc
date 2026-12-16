"""Safe mode: a product whose agents' work fell below its baseline (valxel_sdlc.safe_mode). The tool's
own evals run beside it, never in it (ADR 0018)."""

from __future__ import annotations

import os
from types import SimpleNamespace

from fastapi import APIRouter, Depends, HTTPException

from ...web.auth import (
    User,
)
from ..models import SafeModeIn


def build(ctx: SimpleNamespace) -> APIRouter:
    api = APIRouter()
    current_user = ctx.current_user

    def owners_only(user: User) -> None:
        allowed = {t for t in os.environ.get("VALXEL_EVAL_APPROVERS", "").split(",") if t}
        if not allowed & set(user.teams) and user.login not in allowed:
            raise HTTPException(403, "Only the tool's owners (VALXEL_EVAL_APPROVERS) see or change safe mode "
                                     "and the tool's eval cases")

    def known(pid: str) -> None:
        if pid not in ctx.eng().services.settings.registry:
            raise HTTPException(404, f"Unknown product {pid}")

    @api.get("/evals/proposals")
    def eval_proposals(user: User = Depends(current_user)) -> list[dict]:
        """The tool's own case inbox (ADR 0018, T-207): cases the grader flagged, waiting for an owner."""
        from ... import evals

        owners_only(user)
        store = ctx.eng().services.evals
        return [{"id": c.id, "product_id": c.product_id, "feature_id": c.feature_id, "phase": c.phase,
                 "status": c.status, "label": c.label, "why": c.proposal.get("why", []),
                 "cause": c.proposal.get("cause", ""),
                 "flagged_at": c.proposal.get("at", ""), "output": c.output[:4000]}
                for c in (evals.proposals(store) if store is not None else [])]

    @api.post("/evals/proposals/{case_id}")
    def curate_eval_case(case_id: str, body: dict, user: User = Depends(current_user)) -> dict:
        """Accept, relabel or reject a flagged case: a person's decision, recorded with who and why."""
        from ... import evals

        owners_only(user)
        store = ctx.eng().services.evals
        if store is None or case_id not in {c.id for c in evals.proposals(store)}:
            raise HTTPException(404, "No such flagged case")
        try:
            got = evals.curate(store, case_id, str(body.get("decision") or ""), user.login,
                               str(body.get("reason") or ""), str(body.get("label_decision") or ""),
                               str(body.get("cause") or ""))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"id": got.id, "curation": got.curation, "label": got.label}

    @api.get("/safe-mode")
    def safe_mode_list(user: User = Depends(current_user)) -> dict:
        """Every product in safe mode: why, how long, the checks so far, approvals to look at again;
        and the scoped replays run lately."""
        from ... import drift, safe_mode

        owners_only(user)
        eng = ctx.eng()
        return {"products": safe_mode.overview(eng.services, eng.cluster, eng.services.settings.registry),
                "needed": safe_mode.NEEDED, "replays": eng.cluster.get(drift.REPLAYS) or []}

    @api.post("/safe-mode/{product_id}/enter")
    def safe_mode_enter(product_id: str, body: SafeModeIn, user: User = Depends(current_user)) -> dict:
        """Put a product in safe mode by hand (support suspects something the rules didn't catch)."""
        from ... import safe_mode

        owners_only(user)
        known(product_id)
        if not body.note.strip():
            raise HTTPException(422, "Say why")
        causes = [{"source": "manual", "rule": "manual", "scope": p, "says": f"{user.login}: {body.note.strip()}"}
                  for p in body.phases] or [{"source": "manual", "rule": "manual", "scope": "",
                                             "says": f"{user.login}: {body.note.strip()}"}]
        safe_mode.enter(ctx.eng().cluster, [product_id], causes)
        return safe_mode.get(ctx.eng().cluster, product_id)

    @api.post("/safe-mode/{product_id}/fixed")
    def safe_mode_fixed(product_id: str, body: SafeModeIn, user: User = Depends(current_user)) -> dict:
        """Say what was changed. Checks from now on judge the work since the fix."""
        from ... import safe_mode

        owners_only(user)
        if not body.note.strip():
            raise HTTPException(422, "Say what was changed")
        try:
            return safe_mode.mark_fixed(ctx.eng().cluster, product_id, by=user.login, note=body.note.strip())
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc

    @api.post("/safe-mode/{product_id}/replay", status_code=202)
    def safe_mode_replay(product_id: str, body: SafeModeIn, user: User = Depends(current_user)) -> dict:
        """Replay the tripped phases (or the ones named) for this product: the grader does it beside the
        tool (ADR 0018), and its result is a safe-mode check."""
        from ...grader import requests as grader_requests

        owners_only(user)
        known(product_id)
        req = grader_requests.enqueue(ctx.eng().cluster, "safe_mode", product_id=product_id, phases=list(body.phases or []))
        return {"started": True, "request": req["id"], "product_id": product_id,
                "phases": body.phases or "the tripped ones"}

    @api.post("/safe-mode/{product_id}/leave")
    def safe_mode_leave(product_id: str, user: User = Depends(current_user)) -> dict:
        """An owner ends safe mode, once two checks in a row were normal. Returns the approvals made
        while things were going wrong, to look at again."""
        from ... import safe_mode

        owners_only(user)
        eng = ctx.eng()
        s = safe_mode.get(eng.cluster, product_id)
        if s is None:
            raise HTTPException(404, f"{product_id} isn't in safe mode")
        try:
            return safe_mode.leave(eng.cluster, product_id, by=user.login,
                                   approvals=safe_mode.approvals_in_window(eng.services, product_id, s["bad_since"]))
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    return api
