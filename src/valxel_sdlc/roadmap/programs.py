"""A program: an initiative across a workspace's domains, run as a LangGraph thread (ADR 0016).

    plan -> G1-P (the estate's architects) -> record (programs/<id>.md in the estate repo)
      -> for each wave: ask each domain (a child initiative in its product, which its owners
         accept or decline at their own G0) -> wait for their answers
         -> a domain declined: the architects drop its steps (and what needs them), ask again, or stop
         -> wait until every child's release is ready (its features in production, dark)
         -> the portfolio release gate: each product's release approvers
         -> every child release turns its flags on together; wait until all have shipped
         -> one stopped or failed: every other child's flags go off (rolled back together)
      -> record

The program plans and coordinates; it never writes to a domain's repos. A domain's share is an
ordinary initiative in that product's roadmap, naming the program, delivered through its own gates.
Its release (a launch group) waits at its gate for the program's portfolio release instead of
asking its own approvers (roadmap.graphs). Programs reach domains only through those records.
"""

from __future__ import annotations

import operator
import os
from functools import partial
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from ..estate import estate_pr, read_estate, released_package
from ..gate_decisions import lane_approvers
from ..graph_events import event, now
from ..state import last
from . import assessments, impact, sequence
from .record import program_path, render_program

PRODUCT_ID = "ESTATE"  # programs belong to a workspace, not a product: their thread ids are ESTATE-PRG-<n>
PLAN_DECISIONS = ("approve", "retry", "abort")  # retry: read the estate again (after fixing its domain map)
REPLAN_DECISIONS = ("drop", "retry", "abort")
RELEASE_DECISIONS = ("approve", "abort")


def _decide(raw, allowed: tuple[str, ...]) -> dict:
    from ..gate_decisions import normalize

    return normalize(raw, allowed)


class ProgramState(TypedDict, total=False):
    program_id: str
    product_id: str  # PRODUCT_ID
    workspace: str
    title: str
    request: str
    created_by: str
    steps: Annotated[list[dict], last]
    waves: Annotated[list[list[str]], last]  # the waves still to ship; the first is the current one
    shipped: Annotated[list[str], last]  # steps in production
    domains: Annotated[dict, last]  # domain id -> product id
    children: Annotated[dict, last]  # step id -> the child initiative asking its domain
    declined: Annotated[list[str], last]
    releases: Annotated[dict, last]  # the current wave's child initiative -> its release
    findings: Annotated[list[str], last]
    impact_notes: Annotated[list[str], last]
    exception_basis: Annotated[dict, last]
    hold_reasons: Annotated[list[str], last]
    pending_impact: Annotated[dict, last]
    assess_domains: bool  # no reducer: an unset switch must be distinguishable from False
    commitments: Annotated[dict, last]
    pending_contracts: Annotated[dict, last]
    # planning | awaiting_approval | asking | waiting | releasing | launching | done | dropped | rolled_back
    status: Annotated[str, last]
    approved_by: Annotated[str, last]  # the current wave's portfolio release
    architects: Annotated[list[str], last]
    gate_decisions: Annotated[list[dict], operator.add]
    events: Annotated[list[dict], operator.add]
    record_pr: Annotated[dict, last]


def _step(state: Any, sid: str) -> dict:
    return next(s for s in state["steps"] if s["id"] == sid)


def _wave(state: Any) -> list[str]:
    return list(state["waves"][0]) if state.get("waves") else []


def summary(state: Any) -> str:
    lines = list(state.get("impact_notes") or [])
    for n, wave in enumerate(state.get("waves") or [], 1):
        lines.append(f"Wave {n}:")
        for sid in wave:
            s = _step(state, sid)
            needs = f" [needs: {', '.join(s['needs'])}]" if s.get("needs") else ""
            product = state["domains"].get(s["domain"], "?")
            lines.append(f"- {sid} ({s['kind']}, {s['domain']} / {product}): {s.get('what', '')}{needs}")
            # The preparation checklist stays at the human gate, outside agent instructions.
            if migration := s.get("migration"):
                p = migration["package"]
                lines.append(f"  Draft {p.get('status', 'unknown')} at {migration['revision']}: "
                             f"{p.get('blocked_by') or ''} Checks: {p.get('readiness', [])}. "
                             f"Acceptance: {p.get('acceptance', '')}")
    return "\n".join(lines)


def _gate(state: Any, gate: str, **extra) -> dict:
    """A program gate's packet: who decides it comes from `extra`."""
    return {"type": "gate", "gate": gate, "phase": "program", "kind": "program", "lane": state["workspace"],
            "feature_id": state["program_id"], "product_id": PRODUCT_ID, "workspace": state["workspace"],
            "title": state["title"], **extra}


def _wait(state: Any, wait: str, label: str, **extra) -> dict:
    return {"type": "external", "wait": wait, "feature_id": state["program_id"], "product_id": PRODUCT_ID,
            "program_id": state["program_id"], "label": label, "since": now(), **extra}


def _record(services, state: Any, status: str, note: str) -> tuple[dict, list[dict]]:
    """The program's record in its estate repo, by pull request. A failure is reported, not raised."""
    approvers = {g.get("approver", "") for g in state.get("gate_decisions") or []
                 if g.get("gate") == "g1p" and g.get("decision") == "approve"}
    prog = {"id": state["program_id"], "title": state["title"], "workspace": state["workspace"], "status": status,
            "owner": state.get("created_by", ""), "steps": state.get("steps") or [],
            "waves": [list(w) for w in state.get("waves") or []], "children": dict(state.get("children") or {}),
            "outcome": state.get("request", ""), "approved_by": ", ".join(sorted(approvers))}
    try:
        pr = estate_pr(services, state["workspace"], branch=f"valxel/{state['program_id']}",
                       files={program_path(state["program_id"]): render_program(prog)},
                       title=f"{state['program_id']}: {state['title']}", body=note, labels=["valxel", "program"])
        return pr, [event("record", "program_pr", pr["url"], status=status)]
    except Exception as exc:  # noqa: BLE001 - the decision stands; the record can be retried
        err = {"error": f"{type(exc).__name__}: {exc}"}
        return err, [event("record", "program_pr_failed", err["error"])]


def _findings(services, steps: list[dict], domains: dict[str, str], repo: str) -> list[str]:
    out = []
    for s in steps:
        d = s["domain"]
        if d not in domains:
            out.append(f"{s['id']}: {d} isn't in {repo}'s domain map")
        elif not domains[d]:
            out.append(f"{s['id']}: {d} is at L0 (no product the tool delivers to): raise it first")
        elif domains[d] not in services.settings.registry:
            out.append(f"{s['id']}: {d}'s product {domains[d]} isn't registered")
    return out


# --------------------------------------------------------------------------- nodes


def _can_implement(services, state, est, migration) -> bool:
    return (os.getenv("VALXEL_MIGRATION_EXECUTION") == "1"
            and released_package(services, state["workspace"], est, migration))


def _assessment(services, state, est, domains):
    enabled = state.get("assess_domains", os.getenv("VALXEL_PROGRAM_ASSESSMENTS") == "1")
    report = impact.check(services, {**state, "assess_domains": enabled}, est)
    commitments = {}
    if enabled and any(s.get("contract") for s in state["steps"]):
        try:
            commitments = assessments.assess(services, state, est, domains)
            report.notes.append("OpenAPI only. Event contracts and ODCS files are not checked.")
            report.notes.extend(assessments.describe(k, v) for k, v in commitments.items())
        except assessments.OwnershipError as exc:
            report.findings.append(f"Cannot assess contracts. {exc}.")
        except Exception:  # noqa: BLE001 - product source failures may contain private details
            report.findings.append("Cannot assess contracts. Check assignments and API documents, then retry.")
    return report, enabled, commitments


def plan(services, state: ProgramState) -> dict:
    try:
        est = read_estate(services, state["workspace"])
    except Exception as exc:  # noqa: BLE001 - shown at G1-P; retry after fixing it
        return {"status": "awaiting_approval", "findings": [f"The estate can't be read: {exc}"],
                "domains": state.get("domains") or {}, "impact_notes": [],
                "waves": [], "architects": [], "events": [event("plan", "estate_unreadable", str(exc))]}
    domains = {d["id"]: d["product"] for d in est["domains"]}
    findings = _findings(services, state["steps"], domains, est["repo"])
    report, enabled, commitments = _assessment(services, state, est, domains)
    findings.extend(report.findings)
    # A replan must never transfer shipped evidence to a replacement product.
    prior = state.get("domains") or {}
    for sid in state.get("shipped") or []:
        step = _step(state, sid)
        domain = step["domain"]
        if step.get("contract") and prior.get(domain) != domains.get(domain):
            findings.append(f"{domain}: product changed after {sid} shipped. Restore its assignment or restart.")
            domains[domain] = prior.get(domain, "")
    if any("migration" in step for step in state["steps"]) and os.getenv("VALXEL_MIGRATION_EXECUTION") != "1":
        findings.append("Preparation only. Migration execution is disabled (VALXEL_MIGRATION_EXECUTION).")
    for step in state["steps"]:
        migration = step.get("migration")
        if migration and not _can_implement(services, state, est, migration):
            p = migration["package"]
            findings.append(f"{step['id']}: preparation only. {p.get('blocked_by') or 'Release not verified'}. "
                            "Review the package in estate governance and retry.")
    try:
        waves = sequence.waves(state["steps"], set(state.get("shipped") or []))
    except sequence.SequenceError as exc:
        findings.append(str(exc))
        waves = []
    if not est["architects"]:
        findings.append(f"{est['repo']}'s estate.yaml names no architects to approve programs")
    return {"status": "awaiting_approval", "domains": domains, "waves": waves, "findings": findings,
            "impact_notes": report.notes, "exception_basis": report.basis,
            "assess_domains": enabled, "commitments": commitments,
            "architects": est["architects"],
            "events": [event("plan", "planned", f"{len(state['steps'])} steps in {len(waves)} waves",
                             findings=findings)]}


def g1p(services, state: ProgramState) -> Command:
    allowed = PLAN_DECISIONS if not state.get("findings") else ("retry", "abort")
    packet = _gate(state, "g1p", findings=state.get("findings") or [],
                   preview=f"# {state['title']}\n\n{state.get('request', '')}\n\n{summary(state)}",
                   preparation=[{"task": "Write characterization tests", **s["migration"]}
                                for s in state["steps"] if s.get("migration")],
                   steps=state["steps"], waves=state.get("waves") or [],
                   approvers=list(state.get("architects") or []), allowed=list(allowed))
    d = _decide(interrupt(packet), allowed)
    rec = {"gate": "g1p", "lane": state["workspace"], "at": now(), **d}
    if d["decision"] == "retry":
        return Command(goto="plan", update={"gate_decisions": [rec], "events": [
            event("g1p", "retry", d.get("feedback", ""), approver=d["approver"])]})
    if d["decision"] == "abort":
        return Command(goto=END, update={"gate_decisions": [rec], "status": "dropped", "events": [
            event("g1p", "dropped", d.get("feedback", ""), approver=d["approver"])]})
    done = {**state, "gate_decisions": [*(state.get("gate_decisions") or []), rec]}
    pr, evs = _record(services, done, "approved", f"Program approved at G1-P by {d['approver']}.\n\n{summary(state)}")
    return Command(goto="asks", update={"gate_decisions": [rec], "record_pr": pr, "status": "asking",
                                        "events": [event("g1p", "approved", approver=d["approver"]), *evs]})


def _wave_valid(services, state: ProgramState) -> bool:
    """Check again after a human wait, before any child or portfolio launch."""
    migrations = [step["migration"] for step in state["steps"]
                  if step["id"] in _wave(state) and "migration" in step]
    if not migrations:
        return True
    try:
        est = read_estate(services, state["workspace"])
        return all(_can_implement(services, state, est, m) for m in migrations)
    except Exception:  # noqa: BLE001 - an unreadable approval is a recoverable hold
        return False


def _removal_review(services, state: ProgramState) -> impact.Report:
    wave = _wave(state)
    if not any(_step(state, sid).get("kind") == "contract" for sid in wave):
        return impact.Report()
    try:
        est = read_estate(services, state["workspace"])
    except Exception:  # noqa: BLE001 - an unavailable map cannot authorize removal
        return impact.Report(findings=["Cannot verify contract consumers. Restore the estate and retry."])
    return impact.check(services, state, est, wave=wave)


def _changed(services, state, *, dark, records=None):
    """Checkpoint the exact delta before interrupting. Never reuse a release vote on a new contract."""
    if not state.get("assess_domains") or not state.get("commitments"):
        return None
    previous = state["commitments"]
    pending = {"dark": dark, "changes": {}, "issues": [], "architects": state["architects"]}
    try:
        est = read_estate(services, state["workspace"])
        if not est["architects"]:
            raise ValueError("missing architects")
        pending["architects"] = est["architects"]
        fresh = assessments.assess(services, state, est, state["domains"])
        for sid, row in fresh.items():
            old = previous[sid]
            if assessments.changed(old, row):
                pending["changes"][sid] = row
                if not set(old["sources"]).issubset(row["sources"]):
                    pending["issues"].append(f"{sid}: contract evidence disappeared. Restore it and retry.")
    except assessments.OwnershipError as exc:
        pending["issues"].append(f"Cannot recheck contracts. {exc}.")
    except Exception:  # noqa: BLE001 - no source errors in the shared program
        pending["issues"].append("Cannot recheck contract evidence. Restore domain access and assignments, then retry.")
    if not pending["changes"] and not pending["issues"]:
        return None
    return Command(goto="reassess", update={
        "pending_contracts": pending, "approved_by": "", "gate_decisions": records or [],
        "events": [event("program", "commitments_reopened",
                         ", ".join(pending["changes"]) or "Contract evidence unavailable")]})


def reassess(services, state: ProgramState) -> Command:
    """G1-P reopens only the commitments whose provider changed. Existing children stay in place."""
    pending = state["pending_contracts"]
    changes = pending["changes"]
    old = state["commitments"]
    lines = ["OpenAPI only. Event contracts and ODCS files are not checked."]
    shown = set()
    for sid, row in changes.items():
        key = (row["provider"], row["contract"], old[sid]["digest"], row["digest"])
        if key not in shown:
            shown.add(key)
            lines.append(f"Previously {old[sid]['digest'][:12]}. {assessments.delta(old[sid], row)} "
                         f"{assessments.wave_owner(state['steps'], _wave(state), row, pending['dark'])}")
        lines.append(assessments.describe(sid, row))
    allowed = ("retry", "abort") if pending["issues"] else PLAN_DECISIONS
    packet = _gate(state, "g1p", approvers=pending["architects"], allowed=list(allowed),
                   findings=pending["issues"], reopened=list(changes),
                   preview="\n".join(["Reassess domain commitments before proceeding.", *pending["issues"], *lines]))
    decision = _decide(interrupt(packet), allowed)
    record = {"gate": "g1p", "lane": state["workspace"], "at": now(), **decision, "reassessed": changes}
    update: dict[str, Any] = {"gate_decisions": [record], "pending_contracts": {}}
    if decision["decision"] == "abort":
        pr, events = _record(services, state, "dropped", "Architect stopped contract reassessment.")
        return Command(goto=END, update={**update, "status": "dropped", "record_pr": pr, "events": events})
    if decision["decision"] == "approve":
        update["commitments"] = {**old, **changes}
        update["events"] = [event("g1p", "commitments_reassessed", ", ".join(changes),
                                  approver=decision["approver"])]
    # A second change while the architect was deciding must be reviewed separately.
    if again := _changed(services, {**state, **update}, dark=pending["dark"], records=[record]):
        return Command(goto="reassess", update={**update, **again.update,
                                                 "events": [*update.get("events", []), *again.update["events"]]})
    return Command(goto="release_gate" if pending["dark"] else "asks", update=update)


def asks(services, state: ProgramState) -> Command:
    """Ask each domain of the current wave for its share: a child initiative in its product."""
    if changed := _changed(services, state, dark=False):
        return changed
    children = dict(state.get("children") or {})
    wave = _wave(state)
    if not _wave_valid(services, state):
        return Command(goto="plan", update={"events": [
            event("asks", "migration_changed", "Recheck migration approval at G1-P before starting children.")]})
    review = _removal_review(services, state)
    if review.blockers and not review.findings and review.architects:
        return _refer(review, dark=False)
    if blockers := review.blockers:
        return Command(goto="g1p", update={"status": "awaiting_approval", "findings": blockers,
                                             "impact_notes": review.notes,
                                             "events": [event("asks", "contract_blocked", "; ".join(blockers))]})
    found = sequence.check_wave(services, [_step(state, sid) for sid in wave
                                          if _step(state, sid).get("kind") != "contract"])
    asked, events = [], []
    for sid in wave:
        if sid in children:
            continue
        s = _step(state, sid)
        contract = f" of contract {s['contract']}" if s.get("contract") else ""
        request = (f"Part of program {state['program_id']} ({state['title']}), step {sid}: {s['kind']}{contract}. "
                   f"{s.get('what', '')}\n\nThe program: {state.get('request', '')}")
        children[sid] = services.program_ask(product_id=state["domains"][s["domain"]],
                                             title=f"{state['title']}: {s.get('what') or s['kind']}",
                                             request=request, program_id=state["program_id"],
                                             created_by=state.get("created_by", ""))
        asked.append(f"{sid} -> {children[sid]}")
    if asked:
        events.append(event("asks", "asked", "; ".join(asked)))
    if found:
        events.append(event("asks", "contract_findings", "; ".join(found)))
    return Command(goto="wait_children", update={
        "children": children, "status": "waiting", "declined": [], "events": events})


def wait_children(services, state: ProgramState) -> Command:
    wave = _wave(state)
    res = interrupt(_wait(state, "program_children", "Waiting for each domain to accept or decline its share at its G0",
                          children={sid: state["children"][sid] for sid in wave}))
    declined = [sid for sid in res.get("declined") or [] if sid in wave]
    if declined:
        said = ", ".join(f"{sid} ({state['children'][sid]})" for sid in declined)
        return Command(goto="replan", update={"declined": declined, "events": [event("wait", "declined", said)]})
    return Command(goto="wait_ready", update={"events": [event("wait", "accepted", ", ".join(wave))]})


def replan(services, state: ProgramState) -> Command:
    """A domain declined: the architects drop its steps and what needs them, ask again, or stop."""
    declined = list(state.get("declined") or [])
    left = sequence.without(state["steps"], set(declined))
    lost = [s["id"] for s in state["steps"] if s not in left]
    packet = _gate(state, "replan", declined=declined, would_drop=lost,
                   label=(f"{', '.join(declined)} declined. Drop {', '.join(lost)} and carry on, ask those domains "
                          "again, or stop the program"),
                   approvers=list(state.get("architects") or []), allowed=list(REPLAN_DECISIONS))
    d = _decide(interrupt(packet), REPLAN_DECISIONS)
    rec = {"gate": "replan", "lane": state["workspace"], "at": now(), **d}
    if d["decision"] == "abort":
        note = f"Stopped by {d['approver']} after {', '.join(declined)} declined."
        pr, evs = _record(services, state, "dropped", note)
        return Command(goto=END, update={"gate_decisions": [rec], "status": "dropped", "record_pr": pr, "events": [
            event("replan", "dropped", d.get("feedback", ""), approver=d["approver"]), *evs]})
    children = {k: v for k, v in (state.get("children") or {}).items() if k not in declined}
    if d["decision"] == "retry":
        return Command(goto="asks", update={"gate_decisions": [rec], "children": children, "events": [
            event("replan", "ask_again", ", ".join(declined), approver=d["approver"])]})
    waves = sequence.waves(left, set(state.get("shipped") or []))
    update: dict[str, Any] = {
        "gate_decisions": [rec], "steps": left, "waves": waves,
        "children": {k: v for k, v in children.items() if any(s["id"] == k for s in left)},
        "events": [event("replan", "dropped_steps", ", ".join(lost), approver=d["approver"])]}
    if waves:
        return Command(goto="asks", update=update)
    note = f"Every step left has shipped after dropping {', '.join(lost)}."
    pr, evs = _record(services, {**state, **update}, "done", note)
    return Command(goto=END, update={**update, "status": "done", "record_pr": pr, "events": update["events"] + evs})


def wait_ready(services, state: ProgramState) -> Command:
    wave = _wave(state)
    res = interrupt(_wait(state, "program_ready",
                          "Waiting until every domain's release is ready: its features in production, dark",
                          children={sid: state["children"][sid] for sid in wave}))
    if res.get("status") != "success":
        return Command(goto="roll_back", update={"releases": dict(res.get("releases") or {}), "events": [
            event("wait", "release_failed", res.get("reason", ""))]})
    review = _removal_review(services, state)
    if review.blockers:
        return Command(goto="migration_hold", update={"releases": dict(res["releases"]), "status": "releasing",
                       "hold_reasons": review.blockers, "impact_notes": review.notes})
    if changed := _changed(services, state, dark=True):
        return Command(goto="reassess", update={**changed.update, "releases": dict(res["releases"]),
                                                 "status": "releasing"})
    return Command(goto="release_gate", update={"impact_notes": review.notes, "releases": dict(res["releases"]),
                                                 "status": "releasing", "events": [
        event("wait", "ready", ", ".join(res["releases"].values()))]})


def release_gate(services, state: ProgramState) -> Command:
    """The portfolio release: each product of the wave, through its own release approvers."""
    products = list(dict.fromkeys(state["domains"][_step(state, sid)["domain"]] for sid in _wave(state)))
    releases = state.get("releases") or {}
    records, decision = [], None
    context = ""
    if any(_step(state, sid).get("kind") == "contract" for sid in _wave(state)):
        context = "\n" + "\n".join(state.get("impact_notes") or [])
    for pid in products:
        packet = _gate(state, "program_release", phase="release", lane=pid, lanes=products, releases=releases,
                       summary=(f"Approving turns on, together, the flags of every release in this wave of "
                                f"{state['program_id']}: {', '.join(releases.values())}.{context}"),
                       approvers=lane_approvers(services.snapshot(pid).product, "release"),
                       allowed=list(RELEASE_DECISIONS))
        decision = _decide(interrupt(packet), RELEASE_DECISIONS)
        records.append({"gate": "program_release", "lane": pid, "at": now(), **decision})
        if decision["decision"] != "approve":
            break
    if decision and decision["decision"] == "abort":
        # Each child release's wait sees the program dropped and cancels (engine_parts/roadmap.py).
        pr, evs = _record(services, state, "dropped", f"The portfolio release was stopped by {decision['approver']}.")
        return Command(goto=END, update={"gate_decisions": records, "status": "dropped", "record_pr": pr, "events": [
            event("program_release", "cancelled", decision.get("feedback", ""), approver=decision["approver"]), *evs]})
    if changed := _changed(services, state, dark=True, records=records):
        return changed
    approvers = ", ".join(r["approver"] for r in records)
    review = _removal_review(services, state)
    if blockers := review.blockers:
        return Command(goto="migration_hold", update={"gate_decisions": records, "hold_reasons": blockers,
                       "events": [event("program_release", "contract_blocked", "; ".join(blockers))]})
    if not _wave_valid(services, state):
        return Command(goto="migration_hold", update={"gate_decisions": records, "events": [
            event("program_release", "migration_changed", "Cutover paused. Recheck migration approval.")]})
    return Command(goto="wait_launched", update={
        "gate_decisions": records, "status": "launching", "approved_by": approvers,
        "events": [event("program_release", "approved", approver=approvers, lanes=products)]})


def migration_hold(services, state: ProgramState) -> Command:
    """Keep releases dark. A successful retry still needs fresh portfolio approvals."""
    products = list(dict.fromkeys(state["domains"][_step(state, sid)["domain"]] for sid in _wave(state)))
    pid = products[0]
    allowed = ("retry", "abort")
    reasons = state.get("hold_reasons") or ["Migration approval changed or is unavailable."]
    packet = _gate(state, "program_release", phase="release", lane=pid, lanes=products,
                   releases=state.get("releases") or {}, allowed=list(allowed),
                   approvers=lane_approvers(services.snapshot(pid).product, "release"),
                   summary=" ".join(reasons) + " Releases remain dark. Resolve and retry, or abort.")
    d = _decide(interrupt(packet), allowed)
    record = {"gate": "program_release", "lane": pid, "at": now(), **d}
    if d["decision"] == "abort":
        pr, evs = _record(services, state, "dropped", f"Migration stopped by {d['approver']}.")
        return Command(goto=END, update={"gate_decisions": [record], "status": "dropped",
                                        "record_pr": pr, "events": evs})
    review = _removal_review(services, state)
    if review.blockers and not review.findings and review.architects:
        return _refer(review, dark=True, records=[record])
    blockers = review.blockers
    ready = not blockers and _wave_valid(services, state)
    return Command(goto="release_gate" if ready else "migration_hold",
                   update={"gate_decisions": [record], "hold_reasons": blockers, "impact_notes": review.notes})


def _refer(review: impact.Report, *, dark: bool, records=None) -> Command:
    """Checkpoint exactly what the architects will be asked to accept before interrupting."""
    pending = {"basis": review.basis, "architects": review.architects, "dark": dark,
               "questions": review.dismissals, "changes": review.reconsider}
    return Command(goto="reconsider", update={"pending_impact": pending, "impact_notes": review.notes,
                                               "gate_decisions": records or []})


def reconsider(services, state: ProgramState) -> Command:
    """Review only changed evidence. Never ask domains twice or release from an architect's vote."""
    pending = state["pending_impact"]
    questions = pending["questions"]
    action = ("Explain in feedback why the listed gaps do not affect this removal."
              if questions else "Confirm that the listed exceptions still apply after the change.")
    packet = _gate(state, "g1p", approvers=pending["architects"], allowed=list(PLAN_DECISIONS),
                   impact_questions=questions, summary=action,
                   preview="\n\n".join([*pending["changes"], *questions, *state["impact_notes"]]))
    decision = _decide(interrupt(packet), PLAN_DECISIONS)
    record = {"gate": "g1p", "lane": state["workspace"], "at": now(), **decision,
              "impact_review": pending["basis"], "questions": questions}
    update: ProgramState = {"gate_decisions": [record], "pending_impact": {}}
    if decision["decision"] == "abort":
        pr, events = _record(services, state, "dropped", "Architect stopped contract removal.")
        return Command(goto=END, update={**update, "status": "dropped", "record_pr": pr, "events": events})
    if decision["decision"] == "approve":
        if questions and not (decision.get("feedback") or "").strip():
            return Command(goto="reconsider", update={})
        update["exception_basis"] = {**state.get("exception_basis", {}), **pending["basis"]}
    if not pending["dark"]:
        return Command(goto="asks", update=update)
    # Inputs may have changed during the interrupt. Recheck the approved snapshot
    # before collecting fresh release decisions, with the original children still dark.
    review = _removal_review(services, {**state, **update})
    if review.blockers and not review.findings and review.architects:
        return _refer(review, dark=True, records=[record])
    ready = not review.blockers and _wave_valid(services, state)
    return Command(goto="release_gate" if ready else "migration_hold",
                   update={**update, "hold_reasons": review.blockers, "impact_notes": review.notes})


def wait_launched(services, state: ProgramState) -> Command:
    res = interrupt(_wait(state, "program_launched",
                          "Every domain's release is turning its flags on: waiting until all have shipped",
                          releases=dict(state.get("releases") or {})))
    if res.get("status") != "success":
        return Command(goto="roll_back", update={"events": [event("launch", "failed", res.get("reason", ""))]})
    wave = _wave(state)
    rest = list(state.get("waves") or [])[1:]
    update: dict[str, Any] = {"shipped": [*(state.get("shipped") or []), *wave], "waves": rest, "releases": {},
                              "approved_by": "", "events": [event("launch", "shipped", ", ".join(wave))]}
    if rest:
        return Command(goto="asks", update={**update, "status": "asking"})
    pr, evs = _record(services, {**state, **update}, "done", f"{state['program_id']} has shipped every step.")
    return Command(goto=END, update={**update, "status": "done", "record_pr": pr, "events": update["events"] + evs})


def roll_back(services, state: ProgramState) -> dict:
    """One domain's release stopped or failed: every other release of the wave goes back off."""
    off = services.program_roll_back(state["program_id"], dict(state.get("releases") or {}))
    pr, evs = _record(services, state, "rolled_back", f"Rolled back together: {', '.join(off) or 'no flags were on'}.")
    return {"status": "rolled_back", "record_pr": pr,
            "events": [event("roll_back", "flags_off", ", ".join(off) or "none were on"), *evs]}


def build_program_graph(services, checkpointer=None):
    g = StateGraph(ProgramState)
    g.add_node("plan", partial(plan, services))
    g.add_node("g1p", partial(g1p, services), destinations=("plan", "asks", END))
    g.add_node("reassess", partial(reassess, services), destinations=("asks", "release_gate", "reassess", END))
    g.add_node("asks", partial(asks, services), destinations=("reassess", "plan", "g1p", "reconsider", "wait_children"))
    g.add_node("wait_children", partial(wait_children, services), destinations=("replan", "wait_ready"))
    g.add_node("replan", partial(replan, services), destinations=("asks", END))
    g.add_node("wait_ready", partial(wait_ready, services),
               destinations=("release_gate", "migration_hold", "reassess", "roll_back"))
    g.add_node("release_gate", partial(release_gate, services),
               destinations=("wait_launched", "reassess", "migration_hold", END))
    g.add_node("migration_hold", partial(migration_hold, services),
               destinations=("release_gate", "migration_hold", "reconsider", END))
    g.add_node("reconsider", partial(reconsider, services),
               destinations=("asks", "reconsider", "release_gate", "migration_hold", END))
    g.add_node("wait_launched", partial(wait_launched, services), destinations=("asks", "roll_back", END))
    g.add_node("roll_back", partial(roll_back, services))
    g.add_edge(START, "plan")
    g.add_edge("plan", "g1p")
    g.add_edge("roll_back", END)
    return g.compile(checkpointer=checkpointer, name="valxel_program")
