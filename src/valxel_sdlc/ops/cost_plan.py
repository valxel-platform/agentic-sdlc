"""The catalog estimate approved at G4. Actuals and one-time build costs stay separate."""

from __future__ import annotations

from datetime import UTC, datetime


def now() -> datetime:
    return datetime.now(UTC)


def monthly(plan: dict) -> dict:
    return plan.get("monthly_usd", plan.get("aws_monthly_usd") or {})


def normalized(plan: dict) -> dict:
    """Read old AWS snapshots without changing persisted approval evidence."""
    return {"provider": "aws", "currency": "USD", "region": "", "indicative": True,
            **plan, "monthly_usd": monthly(plan)}


def plan_from_g4(summary: dict | None, state: dict, approvers: str) -> dict:
    s = summary or {}
    provider = s.get("cloud") or "aws"
    totals = {k: float(v) for k, v in (s.get("monthly_usd") or {}).items()}
    return {"approved_at": now().isoformat(), "approved_by": approvers,
            "provider": provider, "region": s.get("region", ""), "currency": "USD",
            "indicative": True, "monthly_usd": totals,
            **({"aws_monthly_usd": totals} if provider == "aws" else {}),
            "resources": [dict(r) for r in s.get("resources") or []],
            "self_provisioned": s.get("self_provisioned") or [],
            "accounts": dict(s.get("accounts") or {}),
            "build_usd_at_g4": round(float(state.get("cost_usd", 0.0)), 4),
            "token_budget_usd": state.get("token_budget_usd")}
