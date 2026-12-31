"""A feature's business rules through the pipeline (ADR 0019): approved with its spec, carried in the catalog
for the product's other features, and recorded in the product's repo after release."""

from __future__ import annotations

from typing import Any

from .. import profiles
from ..agents.parse import parse_affected_repos
from ..graph_events import event, now
from ..knowledge import owners, proposals
from ..knowledge import rules as business
from ..knowledge.writeback import record_rules
from ..records import merge_now


def rules_gate(state) -> str:
    """The gate that approves this feature's spec, and its business rules with it. A hotfix sets none."""
    if state.get("track") == "hotfix":
        return ""
    return "g4" if "g2" in profiles.get(state.get("profile")).skips_gates else "g2"


def rules_record(services, snap) -> dict:
    kn = getattr(services, "knowledge", None)
    return kn.collect(snap, only=("architecture", "capabilities", "features")) if kn is not None else {}


def asks(state, gate: str, text: str, settled: str, pack: dict | None) -> dict | None:
    """The rules this gate asks the owner about: at G1 those `text` proposes; where the spec is approved, those still
    open in the `settled` brief."""
    before = state.get("rule_answers")
    if gate == "g1":
        return proposals.view(text, pack or {}, before)
    return proposals.view(settled, {}, before, heading=proposals.OPEN) if settled else None


def settle_brief(services, state, ref, records: list, gate: str = "g1") -> tuple[dict, Any, list[dict]]:
    """The brief now says what the owner answered about each proposed rule, at G1 or of the open ones later, and what
    waits or was dropped is remembered for the product's next features. The state to update, the brief, its events."""
    if not ref:
        return {}, ref, []
    text, said = services.artifacts.load(ref), answers_in(state, records)
    done = proposals.settle(text, said, heading=proposals.HEADING if gate == "g1" else proposals.OPEN)
    if done == text:
        return {}, ref, []
    from .routing import human_artifact

    update = human_artifact(services, state, "discovery", done)
    fid, left = state["feature_id"], proposals.outcome(done, state["feature_id"])
    if left or gate != "g1":  # later, an empty one takes the place of what was open
        services.catalog.register({"id": f"ASKED-{fid}", "product_id": state["product_id"], "name": state["title"],
                                   "status": "rules", "feature": fid, "rules": [], "terms": [], "asked": left})
    agreed = [r["statement"] for r in proposals.results(done, proposals.AGREED)]
    counts = ", ".join(f"{sum(1 for a in left if a['state'] == s)} {s}" for s in ("open", "dropped"))
    who = ", ".join(dict.fromkeys(a["by"] for a in said.values() if a.get("by")))
    return update, update["artifacts"]["OPP"], [event(gate, "rules_answered", "; ".join(
        [f"{len(agreed)} agreed, {counts}", *agreed])[:1000], approver=who)]


def merged(a: dict, b: dict) -> dict:
    """Two documents' updates in one: neither takes the other's place."""
    return {**a, **b, "artifacts": {**a.get("artifacts", {}), **b.get("artifacts", {})},
            "trace_links": [*a.get("trace_links", []), *b.get("trace_links", [])]} if b else a


def answers_in(state, records: list) -> dict:
    """The owner's answers so far: earlier rounds', then this one's."""
    out = dict(state.get("rule_answers") or {})
    for r in records:
        out |= r.get("rule_answers") or {}
    return out


def for_gate(services, state, pack: dict, gate: str, records: list, ref) -> tuple[dict, list[dict]]:
    """What an approval of `gate` does about the feature's rules: state to update, and its events. `pack` is
    empty at a gate that doesn't approve the spec; `ref` is the document this gate approved, by `records`."""
    update, events = {}, []
    if pack:
        prd = ref if ref["kind"] == "PRD" else state["artifacts"]["PRD"]
        approvers = ", ".join(r["approver"] for r in records if r["decision"] in ("approve", "handback"))
        accepted = {s for r in records for s in r.get("accepted_unread") or []}
        approved = approve_rules(services, state, pack, prd, gate, approvers, accepted)
        update = {"rules": approved}
        if said := [f"{r['id']}: {r['statement']}" for r in approved["rules"]] + [
                f"{t['term']}: {t['meaning']}" for t in approved["terms"]] + [
                f"{i}: not recorded, it {why}" for i, why in approved["withheld"].items()]:
            events = [event(gate, "rules_approved", "; ".join(said)[:1000], approver=approvers,
                            problems=approved["problems"])]
    if gate == "g4" and ref and "at" in (agreed := update.get("rules") or state.get("rules") or {}):
        hld, snap = services.artifacts.load(ref), services.feature_snapshot(state)
        record = pack or (rules_record(services, snap) if owners.named(hld) else {})
        update["rules"] = agreed = {**agreed, **owners.decide(hld, owners.product_repos(snap, hld),
                                                              owners.parts(record))}
        carry_rules(services, state, agreed, hld)  # now with the repos they apply to
    return update, events


def resolved_spec(services, state, ref, approver: str) -> dict:
    """A person finished the spec in place of its gate: that approves its rules too."""
    gate, pack = rules_gate(state), {}
    if gate == "g2" and ref:
        pack = rules_record(services, services.feature_snapshot(state))
    return {"rules": approve_rules(services, state, pack, ref, gate, approver)} if pack else {}


def approve_rules(services, state, pack: dict, ref: dict, gate: str, approvers: str,
                  accepted: set[str] | frozenset[str] = frozenset()) -> dict:
    """The rules and terms this approval approves, in the catalog from now on for the product's other features.
    `problems` keeps the release from merging them without a person: so do sources of the rules that couldn't be
    read and that nobody `accepted` (a spec handed back or resolved by a person isn't asked)."""
    prd, was = services.artifacts.load(ref), state.get("rules") or {}
    said = business.parse(prd)
    missing = sorted({*business.unread_sources(pack), *(was.get("unread") or [])} - accepted)
    problems = []
    if missing:
        problems.append(f"Approved without {', '.join(missing)}: it couldn't be read, and nobody accepted that")
    if "rules" in (pack.get("architecture") or {}):
        problems += business.problems(prd, pack, state["feature_id"])
    opp = (state.get("artifacts") or {}).get("OPP")
    brief = services.artifacts.load(opp) if opp else ""
    problems += proposals.unkept(prd, brief)
    # What the owner didn't agree binds nobody, whatever the approver accepted: not here, at G4 or at release.
    no = proposals.disputed(said["rules"], brief)
    said["rules"] = [r for r in said["rules"] if r["id"] not in no]
    areas = {proposals.same_words(a["statement"]): a["area"] for a in proposals.results(brief, proposals.AGREED)}
    for r in said["rules"]:
        if area := areas.get(proposals.same_words(r["statement"])):
            r["area"] = area
    approved = {"rules": said["rules"], "terms": said["terms"], "by": approvers, "at": now()[:10], "gate": gate,
                # What the writer and critic read; a rule the approver added is as it is now.
                "basis": {**business.basis(prd, pack), **(was.get("basis") or {})},
                "withheld": no, "problems": problems}
    carry_rules(services, state, approved)
    return approved


def carry_rules(services, state, approved: dict, hld: str = "") -> None:
    """In the catalog as approved, or withdrawn when nothing is. A feature that never had any gets no entry."""
    fid, some = state["feature_id"], bool(approved.get("rules") or approved.get("terms"))
    if not some and not any(e["id"] == f"RULES-{fid}" for e in services.catalog.rules(state["product_id"])):
        return
    repos = [r["name"] for r in parse_affected_repos(hld)]
    kept = approved.get("owners") or {}

    def binds(i: str) -> dict:
        mine = kept.get(i) or {"owner": "", "also": repos}
        return {"owner": mine["owner"], "repos": owners.reach(mine["owner"], mine["also"])}

    services.catalog.register({
        "id": f"RULES-{fid}", "product_id": state["product_id"], "name": state["title"],
        "status": "rules" if some else "rules_withdrawn", "feature": fid,
        "rules": [{"id": r["id"], "statement": r["statement"], "why": r["why"], "status": "approved", "feature": fid,
                   **binds(r["id"]), "verified_by": [f"{fid}/{c}" for c in r["criteria"]],
                   "motivated_by": r["motivated_by"], "supersedes": r["supersedes"]}
                  for r in approved.get("rules") or []],
        "terms": [{**t, "feature": fid} for t in approved.get("terms") or []]})


def at_release(services, state, capability: str) -> list[dict]:
    """The approved rules and terms, into the product's repo; the event it leaves."""
    if not any((state.get("rules") or {}).get(k) for k in ("rules", "terms")):
        return []
    try:
        kind, said, more = record_rules(services, state, capability, merge_now)
    except Exception as exc:  # noqa: BLE001 - the catalog still carries them, so other features keep seeing them
        kind, said, more = "rules_not_recorded", f"{type(exc).__name__}: {exc}"[:500], {}
    return [event("operate", kind, said, **more)]
