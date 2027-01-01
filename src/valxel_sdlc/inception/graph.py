"""The inception thread: the brief, the brief gate, the architecture and roadmap, the product gate,
then setup. Both gates are the product council's (registry.yaml `inception.council`).

    research -> brief -> brief_gate --approve--> plan -> product_gate --approve--> setup -> end
                           |  revise: back to brief            |  revise: back to plan (architecture, then roadmap)
                           +-- abort: dropped                  +-- abort: dropped

Research (valxel_sdlc.research) runs once; the brief cites it, and the brief gate shows it.

Thread ids are INCEPTION-PRD-<n>; the product doesn't exist in the registry until setup's pull
requests merge.
"""

from __future__ import annotations

import logging
import operator
import re
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from ..knowledge import proposals
from ..state import last, merge_dict
from . import Vision
from . import setup as setup_mod
from .run import draft, record_of
from .run import research as research_note

log = logging.getLogger(__name__)
PRODUCT_ID = "INCEPTION"
DECISIONS = ("approve", "revise", "abort")


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def event(node: str, kind: str, detail: str = "", **extra) -> dict:
    return {"at": now(), "node": node, "kind": kind, "detail": detail, **extra}


class InceptionState(TypedDict, total=False):
    inception_id: str
    product_id: str  # INCEPTION: the thread's index key, not a product
    title: str
    vision: dict
    created_by: str
    research: Annotated[str, last]
    brief: Annotated[str, last]
    architecture: Annotated[str, last]
    roadmap: Annotated[str, last]
    reports: Annotated[dict, merge_dict]  # doc -> the draft's report (status, attempts, findings, checklist, cost)
    feedback: Annotated[dict, merge_dict]  # doc -> what the gate asked to change
    rule_answers: Annotated[dict, merge_dict]  # the owner's answers to the proposed rules (knowledge/proposals.py)
    status: Annotated[str, last]  # researching | drafting_brief | brief_gate | drafting_plan | product_gate | set_up | dropped
    gate_decisions: Annotated[list[dict], operator.add]
    diagrams: Annotated[list[dict], operator.add]  # the architecture's published diagrams, each version
    events: Annotated[list[dict], operator.add]
    setup: Annotated[dict, last]
    launch: Annotated[dict, last]  # the product gate's launch: {"target_date", "must": [feature titles]} (T-100)
    cost_usd: Annotated[float, operator.add]


def launch_plan(roadmap: str) -> dict | None:
    """The first initiative is the product's launch: its features, all must-haves until the product
    gate says otherwise, and no date until it sets one."""
    from .formats import initiatives

    inis = [i for i in initiatives(roadmap or "") if i.get("id")]
    if not inis:
        return None
    feats = [f["title"] for f in inis[0]["features"] if f.get("title")]
    return {"initiative": inis[0]["id"], "title": inis[0]["title"], "features": feats, "must": feats,
            "target_date": ""}


def launch_choice(plan: dict | None, d: dict) -> dict:
    """The launch date and must-haves the product gate approved with (T-100)."""
    if not plan:
        return {}
    when = str(d.get("target_date") or "")
    if when and (not re.fullmatch(r"\d{4}-\d{2}-\d{2}", when) or when <= now()[:10]):
        raise ValueError("The launch date must be a future date (YYYY-MM-DD)")
    must = plan["must"] if d.get("must") is None else [str(m) for m in d["must"]]
    unknown = [m for m in must if m not in plan["features"]]
    if unknown:
        raise ValueError(f"Not a feature of {plan['title']}: {', '.join(unknown)}")
    return {"target_date": when, "must": must}


def council(services, workspace: str = "") -> list[str]:
    """Who approves an inception's gates: a self-serve workspace's own Product group for its product
    (the founder is in it), otherwise the platform's product council."""
    if workspace:
        return [f"group:{workspace}/product"]
    return list((services.settings.inception or {}).get("council") or [])


def _report(d) -> dict:
    return {k: v for k, v in d.as_dict().items() if k != "text"}


def _decide(raw) -> dict:
    from ..gate_decisions import normalize

    return normalize(raw, DECISIONS)


def _keep(services, state: Mapping[str, Any], doc: str, d, **parents) -> None:
    """The document's eval case (valxel_sdlc.evals): what a config change is replayed against. Best
    effort: never stops the inception."""
    from ..eval_case import inception_case

    store = getattr(services, "evals", None)
    if store is None:
        return
    try:
        store.capture(inception_case({**state, **parents}, doc, d, product_id=PRODUCT_ID))
    except Exception:
        log.warning("inception %s: the %s's eval case wasn't kept", state.get("inception_id"), doc,
                    exc_info=True)


def _label(services, state: Mapping[str, Any], docs: tuple[str, ...], d: dict) -> None:
    """What the gate decided about the documents it showed; an approval makes them the reference."""
    store = getattr(services, "evals", None)
    if store is None:
        return
    for doc in docs:
        try:
            store.label(state["inception_id"], f"inception_{doc}",
                        {"decision": d.get("decision", ""), "reason": d.get("reason", ""),
                         "feedback": str(d.get("feedback") or "")[:2000], "taken_over": False},
                        reference=state.get(doc, "") if d.get("decision") == "approve" else "")
        except Exception:
            log.warning("inception %s: the %s's eval label wasn't kept", state.get("inception_id"), doc,
                        exc_info=True)


def build_inception_graph(services, checkpointer=None):
    def vision(state: dict) -> Vision:
        return Vision(**state["vision"])

    def research(state: InceptionState) -> dict:
        r = research_note(services, vision(state))
        return {"research": r.text, "reports": {"research": {"doc": "research", "data_class": "phi",
                                                                 **{k: v for k, v in r.as_dict().items() if k != "text"}}},
                "cost_usd": r.cost_usd, "status": "drafting_brief",
                "events": [event("research", r.status, f"{r.depth}, {'searched the web' if r.web else 'no web search'}",
                                 findings=r.findings)]}

    def brief(state: InceptionState) -> dict:
        fb = (state.get("feedback") or {}).get("brief", "")
        d = draft(services, vision(state), "brief", feedback=fb, previous=state.get("brief", "") if fb else "",
                  research=state.get("research", ""))
        _keep(services, state, "brief", d)
        return {"brief": d.text, "reports": {"brief": _report(d)}, "status": "brief_gate", "cost_usd": d.cost_usd,
                "feedback": {"brief": ""},
                "events": [event("brief", d.status, f"{d.attempts} attempt(s)", findings=d.findings,
                                 attempts=d.attempts)]}

    def gate(state: InceptionState, name: str, preview: str, extra: dict) -> dict:
        report = (state.get("reports") or {})
        findings = [f for doc in extra.pop("docs") for f in (report.get(doc) or {}).get("findings", [])]
        packet = {"type": "gate", "gate": name, "kind": "inception", "phase": name, "feature_id": state["inception_id"],
                  "product_id": PRODUCT_ID, "title": state["title"], "preview": preview[:40000], "findings": findings,
                  "approvers": council(services, vision(state).workspace), "cost_usd": round(float(state.get("cost_usd", 0.0)), 4),
                  "budget_usd": float((services.settings.inception or {}).get("budget_usd") or 0), "allowed": list(DECISIONS),
                  **extra}
        return _decide(interrupt(packet))

    def brief_gate(state: InceptionState) -> Command:
        from ..research import summary

        rep = (state.get("reports") or {}).get("research")
        preview = state["brief"] + (f"\n\n# The research behind it\n\n_{summary(rep)}_\n\n"
                                    + state["research"].split("\n", 1)[-1] if state.get("research") else "")
        have = record_of(services, Vision(**state["vision"]))
        asked = proposals.view(state["brief"], have, state.get("rule_answers"), research=state.get("research", ""))
        d = gate(state, "brief", preview, {"docs": ["brief"], "research": summary(rep), "rule_proposals": asked})
        _label(services, state, ("brief",), d)
        rec = {"gate": "brief", "at": now(), **d}
        said = d.get("rule_answers") or {}
        if d["decision"] == "revise":
            fb = d.get("feedback", "") + (f"\n\n{proposals.KEEP}" if said else "")
            return Command(goto="brief", update={"gate_decisions": [rec], "feedback": {"brief": fb},
                                                 "rule_answers": said, "status": "drafting_brief",
                                                 "events": [event("brief_gate", "revise", d.get("feedback", ""),
                                                                  approver=d.get("approver", ""))]})
        if d["decision"] == "abort":
            return Command(goto=END, update={"gate_decisions": [rec], "status": "dropped",
                                             "events": [event("brief_gate", "dropped", d.get("feedback", ""),
                                                              approver=d.get("approver", ""))]})
        # What the owner answered goes into the brief, so the architecture and the product gate read it.
        text = proposals.settle(state["brief"], {**(state.get("rule_answers") or {}), **said}, brief=True,
                                research=state.get("research", ""))
        return Command(goto="plan", update={"gate_decisions": [rec], "status": "drafting_plan", "brief": text,
                                            "events": [event("brief_gate", "approved", approver=d.get("approver", ""))]})

    def plan(state: InceptionState) -> dict:
        v = vision(state)
        fb = (state.get("feedback") or {}).get("plan", "")
        a = draft(services, v, "architecture", brief=state["brief"], feedback=fb,
                  previous=state.get("architecture", "") if fb else "")
        _keep(services, state, "architecture", a)
        update = {"architecture": a.text, "reports": {"architecture": _report(a)}, "cost_usd": a.cost_usd,
                  "status": "product_gate", "feedback": {"plan": ""},
                  "events": [event("architecture", a.status, f"{a.attempts} attempt(s)", findings=a.findings,
                                   attempts=a.attempts)]}
        if a.status == "passed":
            from . import diagrams

            version = len({d.get("version") for d in state.get("diagrams") or []}) + 1
            text, published, evs = diagrams.publish(services, v, state["brief"], a.text, version)
            update |= {"architecture": text, "diagrams": published}
            update["events"] += evs
            a.text = text
            r = draft(services, v, "roadmap", brief=state["brief"], architecture=a.text, feedback=fb,
                      previous=state.get("roadmap", "") if fb else "")
            _keep(services, state, "roadmap", r, architecture=a.text)
            update |= {"roadmap": r.text, "reports": {"architecture": _report(a), "roadmap": _report(r)},
                       "cost_usd": a.cost_usd + r.cost_usd}
            update["events"].append(event("roadmap", r.status, f"{r.attempts} attempt(s)", findings=r.findings,
                                          attempts=r.attempts))
        return update

    def product_gate(state: InceptionState) -> Command:
        arch = (state.get("reports") or {}).get("architecture") or {}
        preview = state.get("architecture", "") + "\n\n" + (state.get("roadmap") or "")
        cap = arch.get("capacity") or {}
        summary = ({"tier": cap.get("tier"), "fixed": cap.get("fixed") or {"monthly_usd": 0, "unpriced": []},
                    "findings": cap.get("findings") or [],
                    "stages": {k: {"monthly_usd": v.get("monthly_usd", 0), "monthly_usd_max": v.get("monthly_usd_max", 0)}
                               for k, v in (cap.get("stages") or {}).items()}} if cap.get("stages") else None)
        plan = launch_plan(state.get("roadmap", ""))
        d = gate(state, "product", preview, {"docs": ["architecture", "roadmap"],
                                             "monthly_usd": arch.get("monthly_usd") or {}, "capacity": summary,
                                             "launch": plan})
        _label(services, state, ("architecture", "roadmap"), d)
        launch = launch_choice(plan, d) if d["decision"] == "approve" else {}
        rec = {"gate": "product", "at": now(), **d}
        if d["decision"] == "revise":
            return Command(goto="plan", update={"gate_decisions": [rec], "feedback": {"plan": d.get("feedback", "")},
                                                "status": "drafting_plan",
                                                "events": [event("product_gate", "revise", d.get("feedback", ""),
                                                                 approver=d.get("approver", ""))]})
        if d["decision"] == "abort":
            return Command(goto=END, update={"gate_decisions": [rec], "status": "dropped",
                                             "events": [event("product_gate", "dropped", d.get("feedback", ""),
                                                              approver=d.get("approver", ""))]})
        said = ((f"launch {launch['target_date']}" if launch.get("target_date") else "no launch date yet")
                + f", {len(launch.get('must') or [])} must-have(s)") if launch else ""
        return Command(goto="setup", update={"gate_decisions": [rec], "launch": launch,
                                             "events": [event("product_gate", "approved", said,
                                                              approver=d.get("approver", ""))]})

    def setup(state: InceptionState) -> dict | Command:
        v = vision(state)
        # A decision may have been recorded since the draft: the architect renumbers and the gate asks again.
        if clashes := setup_mod.decision_clashes(services, v, state["architecture"]):
            said = f"{', '.join(clashes)} recorded since this was drafted: give these decisions the next free numbers"
            return Command(goto="plan", update={"feedback": {"plan": said}, "status": "drafting_plan",
                                                "events": [event("setup", "decision_clash", said)]})
        approvers = ", ".join(sorted({g.get("approver", "") for g in state.get("gate_decisions") or []
                                      if g.get("decision") == "approve"}))
        out = setup_mod.run(services, v, brief=state["brief"], architecture=state["architecture"],
                            roadmap=state["roadmap"], approved_by=approvers, thread_id=state["inception_id"],
                            research=state.get("research", ""), launch=state.get("launch") or {})
        return {"setup": out, "status": "set_up",
                "events": [event("setup", s["step"], s.get("url") or s.get("error") or s.get("why", ""), ok=s["ok"])
                           for s in out["steps"]]}

    g = StateGraph(InceptionState)
    g.add_node("research", research)
    g.add_node("brief", brief)
    g.add_node("brief_gate", brief_gate, destinations=("brief", "plan", END))
    g.add_node("plan", plan)
    g.add_node("product_gate", product_gate, destinations=("plan", "setup", END))
    g.add_node("setup", setup, destinations=("plan", END))
    g.add_edge(START, "research")
    g.add_edge("research", "brief")
    g.add_edge("brief", "brief_gate")
    g.add_edge("plan", "product_gate")
    return g.compile(checkpointer=checkpointer, name="valxel_inception")
