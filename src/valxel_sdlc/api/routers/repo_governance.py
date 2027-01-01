"""Repo governance a person takes part in: break-glass merges (valxel_sdlc.break_glass), and
signing off a month's automatic merges of the platform's managed files (valxel_sdlc.standards_upkeep)."""

from __future__ import annotations

from types import SimpleNamespace

from fastapi import APIRouter, Depends, HTTPException

from ...web.auth import User


def build(ctx: SimpleNamespace) -> APIRouter:
    api = APIRouter()
    _break_glass(api, ctx)
    _merges(api, ctx)
    return api


def _security_approver(ctx: SimpleNamespace, user: User, pid: str) -> None:
    from ... import break_glass as bg

    ctx.member_of(user, pid)
    security = bg.approvers(ctx.eng(), pid)
    if not ctx.approves(user, "break_glass.decide", pid, security, product_id=pid):
        raise HTTPException(403, "Only the product's security approvers can do this")
    ctx.confirm_decider(user, security)


def _break_glass(api: APIRouter, ctx: SimpleNamespace) -> None:
    eng, current_user, member_of = ctx.eng, ctx.current_user, ctx.member_of

    # --- break-glass: one pull request past its rules, with two people (valxel_sdlc.break_glass) ---
    @api.post("/break-glass")
    def break_glass_ask(body: dict, user: User = Depends(current_user)) -> dict:
        """A member of the product asks for one pull request to merge past its rules, saying why."""
        from ... import break_glass as bg
        from ...standards_upkeep import target_for

        repo = str(body.get("repo") or "")
        t = target_for(eng().services, repo)
        if t is None:
            raise HTTPException(404, f"{repo} isn't a managed repo")
        member_of(user, t.product)
        try:
            return bg.ask(eng(), repo, int(body.get("number") or 0), requester=user.login,
                          reason=str(body.get("reason") or ""))
        except bg.BreakGlassError as exc:
            raise HTTPException(400, str(exc)) from exc

    @api.get("/break-glass")
    def break_glass_list(product_id: str, user: User = Depends(current_user)) -> list[dict]:
        from ... import break_glass as bg

        member_of(user, product_id)
        return bg.listing(eng(), product_id)

    @api.post("/break-glass/{request_id}/approve")
    def break_glass_approve(request_id: str, user: User = Depends(current_user)) -> dict:
        """A second person, one of the product's security approvers, approves; the provisioning side
        merges that commit and puts the rules back."""
        from ... import break_glass as bg

        rec = bg.get(eng(), request_id)
        if rec is None:
            raise HTTPException(404, f"Unknown request {request_id}")
        _security_approver(ctx, user, rec["product_id"])
        try:
            return bg.approve(eng(), request_id, approver=user.login)
        except bg.BreakGlassError as exc:
            raise HTTPException(400, str(exc)) from exc



def _merges(api: APIRouter, ctx: SimpleNamespace) -> None:
    """The month's automatic merges of the platform's managed files (valxel_sdlc.standards_upkeep)."""
    eng, current_user, member_of = ctx.eng, ctx.current_user, ctx.member_of

    @api.get("/standards/merges")
    def standards_merges(product_id: str, month: str = "", user: User = Depends(current_user)) -> dict:
        from ...standards_upkeep import merges_report

        member_of(user, product_id)
        return merges_report(eng(), product_id, month)

    @api.post("/standards/merges/sign-off")
    def standards_sign_off(body: dict, user: User = Depends(current_user)) -> dict:
        """A security approver has looked at a month's automatic merges."""
        from ...standards_upkeep import sign_off

        pid, month = str(body.get("product_id") or ""), str(body.get("month") or "")
        if not month:
            raise HTTPException(400, "Say which month (YYYY-MM)")
        _security_approver(ctx, user, pid)
        try:
            return sign_off(eng(), pid, month, by=user.login, note=str(body.get("note") or ""))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
