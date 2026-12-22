"""Who may decide an open question: the approvers governance names today, not the ones it opened with.

A gate's packet is written once and can wait for weeks, on a feature that pins its governance for life.
The pin holds for what the work is judged by (the constitution, budgets, risk); who decides is read
again, so someone taken out of product.yaml, a group mapping or estate.yaml stops deciding at once, and
whoever replaced them starts.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..estate import read_estate
from ..gate_decisions import lane_approvers
from ..graph.briefs import hotfix_approvers
from ..ops.incident import oncall_approvers
from ..outcomes.review import council
from ..web.auth import ESCALATION_GATE

Read = Callable[[str, Callable[[], Any]], Any]  # (key, load): governance, loaded now or lately


def today(services: Any, state: dict, item: dict, read: Read) -> dict:
    """`item` with today's approvers, and today's people who may release with traceability gaps."""
    if item.get("kind") in ("inception", "mapping", "review", "program"):
        return {**item, "approvers": _workspaces(services, item, read)}
    pid = item.get("product_id") or state["product_id"]
    lane_id = item.get("lane") or pid

    def product(p: str) -> Any:
        return read(p, lambda: services.snapshot(p))

    # A dependency dropped since still decides its part.
    lane = product(pid).lanes().get(lane_id) or product(lane_id).product
    out = {**item, "approvers": _lanes(state, item, lane)}
    if (item.get("traceability") or {}).get("override_approvers") is not None:
        who = list(lane.approvers.get("traceability") or lane.approvers.get("g2") or [])
        out["traceability"] = {**item["traceability"], "override_approvers": who}
    return out


def _workspaces(services: Any, item: dict, read: Read) -> list[str]:
    """Gates above a product: inception, estate mapping, outcome reviews and programs."""
    opened_with = list(item.get("approvers") or [])
    if item["kind"] == "review":
        return council(services, item["product_id"])
    if item["kind"] == "program":
        if item.get("gate") == "program_release":
            return lane_approvers(read(item["lane"], lambda: services.snapshot(item["lane"])).product, "release")
        return list(read(f"estate:{item['workspace']}", lambda: read_estate(services, item["workspace"]))["architects"])
    if opened_with and all(a.startswith("group:") for a in opened_with):
        return opened_with  # a workspace's own group: its members are read on every request
    return list((services.settings.inception or {}).get("council") or [])


def _lanes(state: dict, item: dict, lane: Any) -> list[str]:
    """A product's own gates and escalations."""
    kind, gate = item.get("kind") or "", item.get("gate") or ""
    if kind == "incident":
        return oncall_approvers(lane)
    if kind in ("initiative", "release") and gate:
        return lane_approvers(lane, "g0" if gate == "g0" else "release")
    if item["type"] in ("gate", "handback"):
        return hotfix_approvers(state, lane, gate)  # type: ignore[arg-type]
    if item.get("phase") == "fit":  # the architecture's and the design's
        return list(dict.fromkeys([*lane.approvers.get("g4", []), *lane.approvers.get("g3", [])]))
    gate = ESCALATION_GATE.get(item.get("phase", ""), "g4")
    return list(lane.approvers.get(gate) or (lane.approvers.get("g5", []) if gate == "security" else []))
