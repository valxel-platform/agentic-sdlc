"""The human gates (G1-G6), their packets and records, and escalations."""

from __future__ import annotations

from langgraph.graph import END
from langgraph.types import Command, interrupt

from ..agents import GATE_APPROVE_TARGET, GATE_PHASE, NEXT_AFTER_PHASE, PHASE_SPECS
from ..agents.parse import hld_adrs, parse_affected_repos, parse_cases, parse_tasks
from ..state import FeatureState
from ..trace_links import deployed_image
from .. import lessons, profiles, separation
from ..independent_review import for_feature as independent_reviews
from ..knowledge import owners, proposals
from ..knowledge import rules as business
from ..knowledge.selector import at_gate
from . import spec_rules
from .phase import capability_id, design_knowledge, event, gates_status, now, touched_lanes
from .briefs import hotfix_approvers
from .infra import _alarms_firing, _apply_capacity, _build_cost, _capacity_change, aws_plan, aws_summary, bind_resource, env_for, oc_target
from .provision import repo_plans
from .routing import CROSS_LANE_GATES, DOC_PHASES, ESCALATION_DECISIONS, GATE_DECISIONS, HANDBACK_DECISIONS, _record, after_ci, after_phase, approve_target, correction, correction_history, human_artifact, label_eval_case, normalize, release_store_app, times_sent_back


def quality_summary(state: FeatureState) -> dict:
    stages = state.get("quality") or {}
    suites = [{"stage": st, "suite": r["suite"], "kind": r["kind"], "repo": r.get("repo", ""), "state": r["state"],
               "coverage": r.get("coverage"), "passed": r.get("passed"), "failed": r.get("failed"),
               "findings": len(r.get("findings") or []), "waived": len(r.get("waived") or [])}
              for st, q in stages.items() for r in q.get("suites", [])]
    return {"suites": suites, "waivers": list(state.get("waivers") or [])}


def gate_notes(state: FeatureState, gate: str, phase: str) -> list[dict]:
    diaries = state.get("diaries") or {}
    notes = [{**n, "phase": phase} for n in diaries.get(phase) or []]
    if gate == "g4" and "g2" in profiles.get(state.get("profile")).skips_gates:
        notes += [{**n, "phase": "spec"} for n in diaries.get("spec") or []]
    if gate == "g6":  # the release decision sees what the coders assumed too
        notes += [{**n, "phase": "build"} for n in diaries.get("build") or []]
    from ..diary import ORDER

    return sorted(notes, key=lambda n: ORDER.index(n["kind"]))


def second_critic(state: FeatureState, phase: str) -> dict | None:
    """The latest verdict of the phase's second critic (safe mode runs it beside the critic): the
    shadow critic for documents, the shadow reviewer for build's PRs."""
    for e in reversed(state.get("events") or []):
        if e.get("node") != phase:
            continue
        if (e.get("critic") or {}).get("shadow"):
            sh = e["critic"]["shadow"]
            return {"model": sh["model"], "passed": sh["passed"], "agrees": sh["agree"],
                    "says": ("The second critic agrees" if sh["agree"] else
                             f"The second critic ({sh['model']}) {'passed' if sh['passed'] else 'failed'} it: "
                             "the critic didn't. Read it with that in mind.")}
        shadows = [r["shadow"] for r in e.get("reviews") or [] if r.get("shadow")]
        if shadows:
            off = [s for s in shadows if not s["agree"]]
            return {"model": shadows[0]["model"], "agrees": not off,
                    "says": (f"The second reviewer agrees on all {len(shadows)} PRs" if not off else
                             f"The second reviewer disagreed on {len(off)} of {len(shadows)} PRs")}
    return None


def record_documents(services, state: dict, gate: str, approvers: str) -> dict:
    """What the gate approved, into the product's governance repo (valxel_sdlc.records)."""
    from .. import records

    if not records.enabled():
        return event(gate, "documents_not_recorded", "VALXEL_RECORD_DOCUMENTS is off")
    try:
        r = records.record(services, state, gate, approvers)
    except Exception as exc:  # noqa: BLE001 — the record never holds a feature up
        return event(gate, "documents_not_recorded", str(exc)[:500])
    if r["status"] == "nothing":
        return event(gate, "documents_recorded", "Nothing to record")
    said = (f"{r['files']} files to {r['repo']}" + (f"; {r['left_out']} attachments listed, not committed"
                                                     if r["left_out"] else "")
            + ("" if r["status"] == "merged" else f"; the pull request waits for a merge ({r.get('why', '')})"))
    return event(gate, "documents_recorded", said, url=r["url"], merged=r["status"] == "merged")


def make_gate(gate: str, services):
    phase = GATE_PHASE[gate]
    kind = PHASE_SPECS[phase].kind
    target = GATE_APPROVE_TARGET[gate]

    def gate_node(state: FeatureState) -> Command:
        snap = services.feature_snapshot(state)
        lanes = snap.lanes()
        # G4 to G6 need every lane whose repos the change set touches: each owner signs off.
        approving = [state["product_id"]]
        if gate in CROSS_LANE_GATES:
            approving += [lane for lane in state.get("lanes_touched", []) if lane in lanes]
        ref = state.get("artifacts", {}).get(kind)
        # G4 reviewers see the design against what exists now: the decisions it builds on or
        # overrides, the contract changes from the versions actually merged, related decisions it
        # doesn't mention, and other approved designs in flight that change the same APIs.
        review = design_review_for(services, snap, ref, state) if gate == "g4" and ref else None
        # Approving the spec approves its business rules: at G2, or at G4 when there is no G2.
        prd = (state.get("artifacts") or {}).get("PRD")
        rules_pack = spec_rules.rules_record(services, snap) if prd and gate == spec_rules.rules_gate(state) else {}

        # G1 asks the owner about the rules discovery proposes (#446, step 6).
        asked_pack = spec_rules.rules_record(services, snap) if gate == "g1" and ref else None
        settled = (services.artifacts.load(state["artifacts"]["OPP"])
                   if rules_pack and "OPP" in (state.get("artifacts") or {}) else "")

        # A feature in a release train is approved with its train: it waits here until the train's
        # release gate decides, then promotes like any approved G6 (a cancelled train falls back to G6).
        preset = None
        if gate == "g6":
            h = state.get("hotfix") or {}
            if h.get("source") == "finding" and h.get("hold"):
                # A scheduled security fix waits for the next release inside its deadline, or goes to
                # its own G6 on its release-by date (valxel_sdlc.upkeep). The answer decides `rel`,
                # so a resumed node takes the same path.
                win = interrupt({"type": "external", "wait": "fix_window", "feature_id": state["feature_id"],
                                 "product_id": state["product_id"], "release_by": h.get("release_by", ""),
                                 "since": now(), "label": (f"Waiting for the next release before {h.get('release_by')}, "
                                                           "or that date" if h.get("release_by") else
                                                           "Waiting for the next release")})
                rel = win.get("release") if win.get("status") == "joined" else None
            else:
                rel = services.release_for(state["feature_id"]) if callable(getattr(services, "release_for", None)) else None
            # A launch-group member without a flag can't go to production dark: it waits like a train.
            if rel and (rel["model"] == "train" or (rel["model"] == "launch" and not state.get("flag"))):
                res = interrupt({"type": "external", "wait": "release_train", "release_id": rel["id"],
                                 "label": (f"Waiting for release train {rel['id']} to be approved" if rel["model"] == "train" else
                          f"Waiting for launch {rel['id']} to be approved: no feature flag, so it can't ship dark"),
                                 "feature_id": state["feature_id"], "product_id": state["product_id"], "since": now()})
                if res.get("status") == "success":
                    preset = {"decision": "approve", "approver": res.get("approver", ""), "active_minutes": 0.0,
                              "feedback": f"Approved with release {rel['id']}"}

        # A lite product hosted while it's built has no production yet: G6 waits for its go-live,
        # then asks for approval as usual (valxel_sdlc.environments.hosted).
        if gate == "g6" and preset is None:
            from ..environments import hosted

            if hosted(snap.product.runtime):
                interrupt({"type": "external", "wait": "go_live", "product_id": state["product_id"],
                           "feature_id": state["feature_id"], "since": now(),
                           "label": (f"Waiting for {state['product_id']} to go live: while it's built it runs on the "
                                     "shared non-production plane, so it has no production until it moves to its VMs")})

        limits = services.settings.limits
        history, sent_back = correction_history(state, phase), times_sent_back(state, phase)
        allowed = [x for x in GATE_DECISIONS if not (x == "revise" and sent_back >= limits.max_gate_revisions)]
        records, d = [], None
        trace_decision: tuple[dict, dict] | None = None
        # G4: each component's targets and template (ADR 0013), and what the product's lane chose.
        from ..ops import observability as obs

        obs_recs = obs.for_feature(services, state, snap) if gate == "g4" else []
        obs_choice: list | None = None
        from ..ops import evals as evals_mod

        eval_recs = evals_mod.for_feature(services, state, snap) if gate == "g4" else []
        eval_choice: list | None = None
        corrections: list[dict] = []
        taken: list[tuple[dict, str, str]] = []  # (decision, agents' draft, person's version)
        human: str | None = None
        from .. import confidence, preview, safe_mode

        safe = safe_mode.active(services, state["product_id"])
        safe_banner = safe_mode.banner(safe) if safe else None
        predicted = confidence.assess(services, state, gate, phase) if preset is None else None
        for lane_id in approving:
            lane = lanes[lane_id]
            if preset is not None:
                d = dict(preset)
                records.append(_record(gate, phase, d, lane_id))
                continue
            packet = {
                "type": "gate", "gate": gate, "phase": phase, "lane": lane_id, "lanes": approving,
                "feature_id": state["feature_id"], "product_id": state["product_id"], "title": state["title"],
                "constitution_version": state.get("constitution_version"),
                "artifact": ref, "preview": services.artifacts.load(ref)[:2000] if ref else "",
                "score": state.get("scores", {}).get(phase), "loops": state.get("loop_count", {}).get(phase),
                "cost_usd": round(float(state.get("cost_usd", 0.0)), 4),
                "budget_usd": state.get("token_budget_usd"),
                # Every gate sees what the feature has cost to build so far, by category (finops).
                "build_cost": _build_cost(services, state),
                # On-call decides an incident's hotfix at G5 and G6.
                "approvers": hotfix_approvers(state, lane, gate),
                # G1-G4: how far this product's own history predicts the approval (valxel_sdlc.confidence).
                "confidence": predicted,
                "track": state.get("track", "standard"),
                "profile": state.get("profile", "feature"),
                # Express: no G2, so G4 approves the spec together with the design.
                "spec_preview": (services.artifacts.load(state["artifacts"]["PRD"])[:2000]
                                 if gate == "g4" and "g2" in profiles.get(state.get("profile")).skips_gates
                                 and (state.get("artifacts") or {}).get("PRD") else ""),
                "risk_tier": state.get("risk_tier"),
                # What the agents assumed, changed, traded off and left open in this phase (open first);
                # G4 under express also shows the spec's, since it approves the spec too.
                "agent_notes": gate_notes(state, gate, phase),
                # G5 and G6 see the evidence: every suite run so far, and any accepted risks.
                "quality": quality_summary(state) if gate in ("g5", "g6") else None,
                # G6 sees whether the events that measure the feature's goal fired in staging.
                "instrumentation": (state.get("instrumentation_check") or None) if gate == "g6" else None,
                # Each data contract's events, reconciled in staging (reconcile.py).
                "datasets": (state.get("datasets_check") or None) if gate == "g6" else None,
                # G5 and G6 see which performance tests the change needed, and why.
                "performance": (sorted((state.get("performance") or {}).values(), key=lambda d: d["repo"])
                                if gate in ("g5", "g6") else None),
                # Approving G4 approves creating these repos, with these settings.
                "new_repos": repo_plans(services, state) if gate == "g4" and lane_id == state["product_id"] else [],
                # Approving G4 approves these AWS services, who may use them and their cost (VX-19);
                # G6 approves binding them in production.
                "aws_resources": (aws_summary(services, state, snap, ref)
                                  if gate in ("g4", "g6") and lane_id == state["product_id"] else None),
                # Approving G4 approves these AWS actions for the design's own services, granted in the
                # workspace's cloud-access repository after an approval in GitHub (cloud_access_flow).
                "aws_access": (_aws_access(services.artifacts.load(ref))
                               if gate == "g4" and ref and lane_id == state["product_id"] else []),
                "design_review": review,
                "rules": ({**business.view(human if human is not None and kind == "PRD" else
                                           services.artifacts.load(prd), rules_pack, state),
                           # Express has no discovery, so nobody looked for the rules nobody had said.
                           "not_proposed": not proposals.proposed(settled)}
                          if rules_pack and lane_id == state["product_id"] else None),
                "rule_proposals": (spec_rules.asks(state, gate, human if human is not None else
                                                   services.artifacts.load(ref) if ref else "", settled, asked_pack)
                                   if lane_id == state["product_id"] else None),
                # What the phase's agents had in front of them, and what was left out (ADR 0019).
                "knowledge": at_gate(services, state, phase, PHASE_SPECS[phase].role),
                # G6 sees each screen built in staging beside the mockup G3 approved (valxel_sdlc.screens).
                "screens": (__import__("valxel_sdlc.screens", fromlist=["g6"]).g6(state) if gate == "g6" else None),
                # G3 looks at a mockup of each screen, with what their checks found.
                "mockups": (state.get("mockups") or None) if gate == "g3" else None,
                "sketch": (state.get("sketch") or None) if gate == "g1" else None,
                "try_it": preview.for_feature(services, state) if gate == "g5" else None,
                # G5 sees each PR's independent review beside the build reviewer's (T-144).
                "independent_reviews": (independent_reviews(services, state["feature_id"]) if gate == "g5" else None),
                # How it ships (T-96): with a release, or on its own; the approval can change it.
                "ship": ship_options(services, state) if gate == "g1" else None,
                # A launch ships its features dark: one without a flag would wait like a train (T-97).
                "flag_warning": launch_flag_warning(services, state) if gate == "g4" else "",
                # G4: what the design's added load does to the product's approved capacity (valxel_sdlc.capacity).
                "capacity_change": (_capacity_change(services, state, snap)
                                    if gate == "g4" and lane_id == state["product_id"] else None),
                # G4: each component's targets, alerts and dashboard template, to keep, reuse or create.
                "observability": (obs_recs or None) if gate == "g4" and lane_id == state["product_id"] else None,
                # G4: each agent's eval plan (ops/evals.py): task types, thresholds, budgets, red team.
                "evals": (eval_recs or None) if gate == "g4" and lane_id == state["product_id"] else None,
                # G5: each agent's drafted cases against its plan, and how much is labelled for the judge.
                "eval_coverage": (evals_mod.coverage(services, state)
                                  if gate == "g5" and lane_id == state["product_id"] else None),
                # G6: each changed component's approved plan, and whether staging saw traffic for it.
                "observability_evidence": (_observability_evidence(services, state, lane)
                                           if gate == "g6" and lane_id == state["product_id"] else None),
                # G4: whether the architect read the code, and which commit of each repo.
                "code_read": ({"checked": bool(state.get("code_read")), **(state.get("code_read") or {})}
                              if gate == "g4" else None),
                # G6 sees the CloudWatch alarms firing before production on what the feature touches.
                "alarms_firing": _alarms_firing(services, state) if gate == "g6" else [],
                # G6 sees how the change's own agents (repos with the agent role) did in their evals, by
                # stage, against the last release of the same agent.
                "agent_evals": agent_evals(services, state) if gate == "g6" and lane_id == state["product_id"] else None,
                # G5 and G6 can open each build session's trace: what the coder and reviewer did, step by step.
                "agent_sessions": (build_sessions(services, state) if gate in ("g5", "g6") else None),
                # G6: the traceability matrix must be complete, or a named person overrides it with a reason.
                "traceability": (release_traceability(services, state, lane)
                                 if gate == "g6" and lane_id == state["product_id"] else None),
                # G6 for a shared lane: each release candidate, and whether its workflow published it.
                "packages": (package_check(services, state, lane)
                             if gate == "g6" and lane.kind == "shared" else None),
                # G1 decides whether this intent is new: what the product already has that looks like it.
                "related_features": list(state.get("related_features") or []) if gate == "g1" else [],
                # G2 decides whether UX design runs: it does unless nothing people see changes.
                "ux_design": ({"runs": state.get("ui", True) is not False, "why": state.get("ui_why", "")}
                              if gate == "g2" and "design" not in profiles.get(state.get("profile")).skips else None),
                # G1 also decides whether the work fits the roadmap: its initiative and what's left of
                # the initiative's budget, or that it is unplanned.
                "roadmap_fit": (services.roadmap_fit(state) if gate == "g1" and callable(getattr(services, "roadmap_fit", None))
                                else None),
                "enhances": dict(state.get("enhances") or {}) if gate == "g1" else {},
                "not_duplicate_reason": state.get("not_duplicate_reason", "") if gate == "g1" else "",
                # Each lane reviews the PRs in its own org.
                "pull_requests": sorted(k for k, pr in state.get("pull_requests", {}).items()
                                        if pr["repo"].split("/", 1)[0] == lane.org) if gate == "g5" else [],
                # A phase going round in circles: what people already asked for, how often it went
                # back, and (from takeover_after_revisions) a suggestion to take it over instead.
                # At max_gate_revisions it can't be sent back again.
                "history": history, "revisions": sent_back, "stuck": sent_back >= limits.takeover_after_revisions,
                "allowed": allowed,
                # Safe mode (valxel_sdlc.safe_mode): why it's on, and what the second critic said.
                "safe_mode": safe_banner,
                "second_critic": second_critic(state, phase) if safe_banner else None,
            }
            if human is not None:  # an earlier lane took it over: later lanes decide on that version
                packet["preview"] = human[:2000]
            d = normalize(interrupt(packet), tuple(allowed))
            trace = packet.get("traceability") or {}
            while (d["decision"] == "approve" and trace.get("blocks")
                   and not str(d.get("override_reason") or "").strip()):
                # Production needs a complete matrix: ask again until it's an override with a reason
                # (the API checks the person may override) or another decision.
                packet = {**packet, "refused": "The traceability matrix isn't complete: release only with an "
                                              "override and its reason, or send it back."}
                d = normalize(interrupt(packet), tuple(allowed))
            while d["decision"] == "approve" and packet.get("packages") is not None:
                # Stable means the same build consumers tested: a candidate that was never published can't be it.
                packet = {**packet, "packages": package_check(services, state, lane)}  # look again each time
                missing = ", ".join(p["rc"] for p in packet["packages"] if p["status"] == "missing")
                if not missing:
                    break
                packet = {**packet, "refused": f"Not in GitHub Packages yet: {missing}. Approve once the release "
                                              "workflow has published it, or send it back."}
                d = normalize(interrupt(packet), tuple(allowed))
            records.append(_record(gate, phase, d, lane_id))
            if lane_id == state["product_id"] and d.get("observability") is not None:
                obs_choice = list(d["observability"])
            if lane_id == state["product_id"] and d.get("evals") is not None:
                eval_choice = list(d["evals"])
            if predicted:  # kept beside the decision: how often each level held up (confidence.calibration)
                records[-1]["confidence"] = {k: predicted[k] for k in ("level", "lower_bound", "decisions")}
                if lane_id == approving[0]:
                    confidence.record(services, state, gate, d["decision"], predicted)
            if trace and d["decision"] == "approve":
                trace_decision = (trace, d)
            if state.get("pilot"):  # what the trial rule would have done, beside what the person did
                from ..pilot import shadow_auto_approval

                shadow = shadow_auto_approval(state, gate, phase, services.feature_snapshot(state).product.data_class)
                if shadow:
                    records[-1]["shadow_auto"] = shadow
            if d["decision"] == "takeover":
                draft = human if human is not None else (services.artifacts.load(ref) if ref else "")
                hb = normalize(interrupt({
                    "type": "handback", "gate": gate, "phase": phase, "lane": lane_id,
                    "feature_id": state["feature_id"], "product_id": state["product_id"], "title": state["title"],
                    "artifact": ref, "history": history, "approvers": packet["approvers"],
                    # The document to edit: hand it back with your version, or as it is.
                    "content": draft if phase in DOC_PHASES else "", "allowed": list(HANDBACK_DECISIONS)}),
                    HANDBACK_DECISIONS)
                records.append(_record(gate, phase, hb, lane_id))
                said = {**hb, "feedback": hb["feedback"] or d["feedback"], "reason": hb.get("reason") or d.get("reason"),
                        "remember": hb.get("remember") or d.get("remember"), "lesson": hb.get("lesson") or d.get("lesson")}
                mine = hb.get("artifact_content")
                d = {**hb, "decision": "abort" if hb["decision"] == "abort" else "approve"}
                if hb["decision"] == "handback" and mine and mine.strip() != draft.strip():
                    taken.append((said, draft, mine))
                    human = mine
                    if separation.applies(limits, snap.product.data_class, gate):
                        # Their own version doesn't approve itself (valxel_sdlc.separation): another
                        # approver reads it and approves it or stops the feature. The engine refuses
                        # the rewriter here, and remembers them for later rounds of this phase.
                        d = normalize(interrupt({
                            **packet, "rewritten_by": hb["approver"], "preview": mine[:2000],
                            **({"rules": business.view(mine, rules_pack, state)}
                               if rules_pack and kind == "PRD" else {}),
                            **({"rule_proposals": spec_rules.asks(state, gate, mine, settled, asked_pack)}
                               if packet["rule_proposals"] else {}),
                            "allowed": ["approve", "abort"],
                            "separation": f"{hb['approver']} rewrote this document: another approver approves it.",
                        }), ("approve", "abort"))
                        records.append(_record(gate, phase, d, lane_id))
                else:
                    corrections.append(correction(state, gate, phase, "takeover", said, len(records)))
            elif d["decision"] in ("revise", "abort"):
                corrections.append(correction(state, gate, phase, d["decision"], d, len(records)))
            if d["decision"] != "approve":
                break  # one lane's revise or abort decides the gate

        # After the last question (code here runs once): keep what people wrote, and learn from it.
        human_update: dict = {}
        for said, draft, mine in taken:
            corrections.append(correction(state, gate, phase, "takeover", said, len(records),
                                          changes=lessons.changes(draft, mine)))
        if human is not None:
            human_update = human_artifact(services, state, phase, human)
            ref = human_update["artifacts"][kind]
            if gate == "g4":
                review = design_review_for(services, snap, ref, state)
        # Aborts teach only when someone asked to remember why.
        learned = lessons.learn(services, state, [c for c in corrections if c["kind"] != "abort" or c["remember"]])
        if preset is None and records:
            label_eval_case(services, state, phase, records[0], human=human,
                            reference=(human if human is not None else (services.artifacts.load(ref) if ref else ""))
                            if d["decision"] == "approve" else "")

        if d["decision"] == "revise":
            # Earlier feedback stays with the agents too, so a second round doesn't undo the first.
            earlier = list(dict.fromkeys(h["feedback"] for h in history if h["feedback"] and h["feedback"] != d["feedback"]))
            said = d["feedback"] + ("\n\nEarlier feedback on this phase, still to keep:\n"
                                    + "\n".join(f"- {f}" for f in earlier) if earlier else "")
            if answered := {k: a for r in records for k, a in (r.get("rule_answers") or {}).items()}:
                human_update["rule_answers"] = answered  # they stand while a proposal keeps its words
                said += "\n\n" + (proposals.KEEP if gate == "g1" else proposals.ANSWERED)
                if settled:
                    with_answers, _, _ = spec_rules.settle_brief(services, state, state["artifacts"]["OPP"], records, gate)
                    human_update = spec_rules.merged(human_update, with_answers)
            return Command(goto=phase, update=human_update | {
                "gate_decisions": records, "feedback": {phase: said}, "approvals": {gate: False},
                "events": [event(gate, "revise", d["feedback"], approver=d["approver"], round=sent_back + 1)] + learned,
            })
        if d["decision"] == "abort":
            gates_status(services, (state.get("pull_requests") or {}).values(), "failure",
                         f"{state['feature_id']} aborted at {gate.upper()} by {d['approver']}")
            if state.get("design"):  # an approved design is no longer in flight
                services.catalog.register({**_design_entry(state, state["design"]), "status": "abandoned"})
            return Command(goto=END, update={
                "gate_decisions": records, "status": "aborted",
                "events": [event(gate, "aborted", d["feedback"], approver=d["approver"])] + learned,
            })

        approvers = ", ".join(r["approver"] for r in records if r["decision"] in ("approve", "handback"))
        settled_rules: list[dict] = []
        if gate == "g1":
            with_answers, ref, settled_rules = spec_rules.settle_brief(services, state, ref, records)
            human_update |= with_answers
        elif settled:  # the ones G1 left open, answered here
            with_answers, _, settled_rules = spec_rules.settle_brief(services, state, state["artifacts"]["OPP"],
                                                                     records, gate)
            human_update = spec_rules.merged(human_update, with_answers)
        update: dict = human_update | {"gate_decisions": records, "approvals": {gate: True},
                                       "events": [event(gate, "approved", d["feedback"], approver=approvers,
                                                        lanes=approving), *settled_rules]}
        if gate == "g1":  # how it ships (T-96): the approver may change it here
            ship, said = ship_choice(services, state, d)
            if ship is not None:
                update["ship"] = ship
            if said is not None:
                update["events"].append(said)
        ruled, said_rules = spec_rules.for_gate(services, state, rules_pack, gate, records, ref)
        update |= ruled
        update["events"] += said_rules
        if gate == "g2":
            # G2 settles whether UX design runs: the creation-time judgement, or what the approver said.
            said = next((r.get("ui") for r in [d] if r.get("ui") is not None), None)
            ui = bool(said) if said is not None else state.get("ui", True) is not False
            update["ui"] = ui
            if said is not None and said != state.get("ui", True):
                update["ui_why"] = f"{'Turned on' if ui else 'Turned off'} at G2 by {d['approver']}"
                update["events"].append(event("g2", "ux_design_" + ("on" if ui else "off"), update["ui_why"],
                                              approver=d["approver"]))
            if not ui and "design" not in profiles.get(state.get("profile")).skips:
                update["approvals"] = {"g2": True, "g3": True}
                update["phase_status"] = {"design": "skipped"}
                update["events"].append(event("design", "skipped", "Nothing people see changes"))
            state = {**state, "ui": ui}
        if trace_decision is not None:
            trace, td = trace_decision
            update["traceability"] = {**trace["snapshot"], "drift": list(trace.get("drift") or []),
                                      "approved_by": td["approver"], "at": now(),
                                      **({"override": {"by": td["approver"], "reason": td["override_reason"]}}
                                         if trace.get("blocks") else {})}
            if trace.get("blocks"):
                update["events"].append(event(gate, "traceability_overridden", str(td["override_reason"])[:500],
                                              approver=td["approver"], gaps=len(trace["gaps"]),
                                              drift=len(trace.get("drift") or [])))
            if trace["snapshot"]["deferred"]:  # approving is accepting what the plan leaves out
                update["events"].append(event(gate, "deferrals_confirmed", "; ".join(
                    f"{x['id']}: {x['reason']}" for x in trace["snapshot"]["deferred"])[:1000], approver=td["approver"]))
        assumed = [n["text"] for n in gate_notes(state, gate, phase) if n["kind"] == "assumed"]
        if assumed:  # approving is confirming them, on the record (AI-DLC's assumption confirmation)
            update["events"].append(event(gate, "assumptions_confirmed", "; ".join(assumed)[:1000],
                                          approver=approvers, count=len(assumed)))
        if human is not None:
            update["events"].append(event(gate, "taken_over", f"{kind} written by {approvers}", approver=approvers,
                                          artifact=ref["id"]))
        update["events"] += learned
        update["events"].append(record_documents(services, {**state, **human_update}, gate, approvers))
        if gate == "g4" and obs_recs:
            update.update(_observability_plan(services, state, obs_recs, obs_choice, approvers, update["events"]))
        if gate == "g4" and eval_recs:
            update.update(_eval_plan(services, state, eval_recs, eval_choice, approvers, update["events"]))
        if gate == "g4" and review is not None:
            # Approved designs are visible to every other feature of the product while in flight.
            design = {k: review[k] for k in ("builds_on", "supersedes", "contracts", "record")}
            design["adrs"] = _hld_adrs(services.artifacts.load(ref))
            # New kinds of component and self-provisioned services: repeated, they become templates (patterns.py).
            from .. import patterns

            design["patterns"] = patterns.of_design(services.artifacts.load(ref))
            services.catalog.register({**_design_entry(state, design), "status": "in_design"})
            update["design"] = design
            offered: set[str] = set()
            if design["patterns"]:
                from .phase import _offerings

                offers = _offerings(services, state["product_id"])
                offered = {t["kind"] for t in offers.get("templates", [])} | {
                    s["service"] for s in offers.get("services", [])}
            update["template_requests"] = patterns.repeating(services.catalog, design["patterns"],
                                                             state["product_id"], offered)
            update["capacity_change"] = _capacity_change(services, state, snap) or []
            update["resources"] = aws_plan(services, state, snap, ref)
            # The approved cost is what the feature is held to after release (ops.cost).
            from ..ops.cost_plan import plan_from_g4

            update["cost_plan"] = plan_from_g4(aws_summary(services, state, snap, ref), state, approvers)
            # The feature's flag exists before any code does, so the coder builds behind it.
            from ..undo import facts as undo_facts

            # What an incident needs to undo it alone: who depends on it, the flag off, the data (T-101..103).
            from .phase import released_events

            update["undo"] = (undo_facts(services.artifacts.load(ref), released_events(services, state["product_id"]))
                              if ref else {})
            update["flag"], note = assign_flag(services, state, approvers)
            update["events"].append(note)
            if not update["flag"] and (warn := launch_flag_warning(services, state)):
                update["events"].append(event("g4", "launch_without_flag", warn))
            update["events"].append(_propose_calls(services, state, ref))
        if gate == "g6":
            release = dict(state.get("release", {}))
            # Every feature reaches production behind a flag. In a launch group it stays off until the
            # launch is approved; otherwise (alone, or in an approved train) it goes on now.
            rel = services.release_for(state["feature_id"]) if callable(getattr(services, "release_for", None)) else None
            key = state.get("flag", "")
            dark = bool(rel and rel["model"] == "launch" and rel["status"] != "cancelled")
            flag_on = False
            from ..ops.rollout import percent_label, plan_for

            # A gradual release when the platform asks for one: G6 approves the whole plan.
            plan = plan_for(getattr(snap, "remediation", None), state.get("risk_tier")) if key and not dark else None
            if key:
                try:
                    if not dark and plan:
                        services.flags.set_percent(state["product_id"], key, plan["steps"][0], actor=d["approver"])
                        update["events"].append(event(gate, "gradual_release", f"{key} on for {percent_label(plan['steps'][0])}; "
                                                      f"then {', '.join(percent_label(s) for s in plan['steps'][1:])}, each after "
                                                      f"{plan['bake_minutes']} quiet minutes", approver=approvers))
                    elif not dark:
                        services.flags.set(state["product_id"], key, True, actor=d["approver"])
                    flag_on = not dark
                except Exception as exc:  # the release still goes out, dark; say so plainly
                    plan = None
                    update["events"].append(event(gate, "flag_failed",
                                                  f"Couldn't turn on {key}: {exc}. Turn it on in Flipt.",
                                                  approver=d["approver"]))
            release |= {"flag": key, "flag_on": flag_on if key else None, "release_id": rel["id"] if rel else ""}
            if plan and flag_on:
                from ..ops.rollout import _clock as rollout_clock

                release |= {"rollout_plan": {**plan, "at": rollout_clock().isoformat(), "approved_by": approvers},
                            "flag_percent": plan["steps"][0]}
            # VX-3: production promotion is a human action, in each product's own runtime. In
            # production the approver promotes in the OpenChoreo portal and a watcher resumes this
            # thread; the stub records it here.
            lanes_by_repo = snap.lane_of_repo()
            # Managed services first, so the components find them ready (VX-19).
            for key, dep in sorted((state.get("deployments") or {}).items()):
                if dep.get("kind") == "resource":
                    update.setdefault("deployments", {})[key] = bind_resource(
                        services, state, dep, "production", actor=d["approver"], actor_type="human")
            for repo in release.get("components", []):
                prior = (state.get("deployments") or {}).get(repo) or {}
                if prior.get("kind") == "resource":
                    continue  # bound above
                if prior.get("kind") == "store":
                    # A store app: the approver's decision submits it to the stores (Play at 1%).
                    update.setdefault("deployments", {})[repo] = release_store_app(
                        services, state, repo, prior["sha"], "production", actor=d["approver"])
                    continue
                t = oc_target(lanes_by_repo.get(repo, snap.product), repo)
                env = env_for("production", t["pipeline"])
                rec = services.openchoreo.promote(component=t["component"], env=env, actor=d["approver"],
                                                  actor_type="human", project=t["project"],
                                                  namespace=t["namespace"], pipeline=t["pipeline"])
                sized = _apply_capacity(services, snap, t, env, repo=repo, role=prior.get("role", ""),
                                        ref=prior.get("sha", ""))
                image = deployed_image(services.openchoreo, t, rec)
                update.setdefault("deployments", {})[repo] = {"repo": repo, **t, "env": env,
                                                              "release": rec.get("release", ""),
                                                              "role": prior.get("role", ""),
                                                              "pipeline": list(t["pipeline"]),
                                                              "sha": prior.get("sha", ""),
                                                              **({"image": image} if image else {}),
                                                              **({"capacity": sized} if sized else {})}
            # Shared lanes own no runtime: their packages are marked stable for consumers to adopt.
            # The same commit as the release candidate, tagged as the stable version.
            candidates = (state.get("change_set") or {}).get("packages") or {}
            versions = {}
            for repo in release.get("packages", []):
                rc = candidates.get(repo) or {}
                rec = services.packages.publish(repo=repo, version=rc.get("version") or release.get("version", state["feature_id"]),
                                                channel="stable", actor=d["approver"], sha=rc.get("sha", ""))
                versions[repo] = rec["version"]
            release |= {"production": bool(release.get("components")), "stable": release.get("packages", []),
                        "versions": versions, "promoted_by": d["approver"]}
            update["release"] = release
            if release["production"] or release.get("flag_on"):
                record_change(services, release_record_for(state, update, records, approvers), update, gate)
        if gate == "g6" and (state.get("cloud_access") or {}).get("nonprod") == "applied":
            return Command(goto="cloud_access_prod", update=update)  # its AWS actions, in prod (cloud_access_flow)
        return Command(goto="production_wait" if gate == "g6" else approve_target(gate, state), update=update)

    dest = (("production_wait", "cloud_access_prod") if gate == "g6"
            else (tuple(target) if isinstance(target, list) else (target,)))
    return gate_node, (*dest, phase, END)


# The suites that run an agent's evals (replayed on every PR, against the real model after dev and
# on the release build in staging),
# and a knowledge repo's retrieval evals (the golden set on every PR, the real models after dev).
AGENT_EVAL_SUITES = {"pr": "evals", "dev": "integration", "staging": "evals-staging"}


EVAL_SUITES = {"agent": AGENT_EVAL_SUITES, "knowledge": {"pr": "retrieval", "dev": "integration"}}


def _eval_rows(state: dict, repo: str, role: str = "agent") -> dict[str, dict]:
    out = {}
    for stage, suite in EVAL_SUITES.get(role, AGENT_EVAL_SUITES).items():
        for r in ((state.get("quality") or {}).get(stage) or {}).get("suites") or []:
            if r.get("suite") == suite and r.get("repo") == repo and r.get("passed") is not None:
                ran = int(r.get("passed") or 0) + int(r.get("failed") or 0)
                out[stage] = {"suite": suite, "passed": int(r.get("passed") or 0), "failed": int(r.get("failed") or 0),
                              "rate": round(int(r.get("passed") or 0) / ran, 4) if ran else None, "state": r.get("state")}
    return out


def agent_evals(services, state: FeatureState) -> list[dict]:
    """For each agent or knowledge repo the change set changes: its evals by stage (on the PR, live
    in dev) and the same numbers from the last release that changed it, so G6 sees the trend."""
    roles = {t["repo"]: t.get("role") for t in state.get("tasks") or []}
    out = []
    for repo in sorted(r for r, role in roles.items() if role in EVAL_SUITES):
        role = roles[repo] or "agent"
        previous, prev_id = {}, ""
        suspects = getattr(services, "suspects", None)
        if callable(suspects):
            try:
                for f in suspects(state["product_id"], repo):
                    if f.get("feature_id") and f["feature_id"] != state["feature_id"] and not f.get("via"):
                        prev_state = services.feature_state(f["feature_id"]) if callable(getattr(services, "feature_state", None)) else {}
                        previous, prev_id = _eval_rows(prev_state or {}, repo, role), f["feature_id"]
                        break
            except Exception:
                previous = {}
        now_rows = _eval_rows(state, repo, role)
        trend = {st: round(now_rows[st]["rate"] - previous[st]["rate"], 4)
                 for st in now_rows if st in previous and now_rows[st]["rate"] is not None and previous[st]["rate"] is not None}
        out.append({"repo": repo, "role": role, "stages": now_rows, "previous": previous, "previous_feature": prev_id,
                    "change": trend})
    return out


def build_sessions(services, state: FeatureState) -> list[dict]:
    """The coder and reviewer sessions of this change set, with links to their traces."""
    from ..telemetry import sessions

    tel = getattr(services, "telemetry", None)
    try:
        records = services.ledger.records(state["feature_id"])
    except Exception:
        return []
    return sessions(records, tel.cfg.link if tel is not None else None, phases=("build",))


def package_check(services, state: FeatureState, lane) -> list[dict]:
    """Each of the lane's release candidates in this change set and whether it is published."""
    spec = {r.name: r.package for r in lane.repos}
    out = []
    for repo, rc in sorted(((state.get("change_set") or {}).get("packages") or {}).items()):
        if repo not in spec:
            continue
        try:
            status = services.packages.status(repo=repo, version=rc["package_version"], package=spec[repo])
        except Exception:
            status = "unknown"
        out.append({"repo": repo, "version": rc["version"], "rc": rc["tag"], "status": status,
                    "package": spec[repo]})
    return out


def _observability_plan(services, state: FeatureState, recs: list[dict], choice: list | None, approvers: str,
                        events: list) -> dict:
    """G4 approved: the observability plan as the architect chose it (ADR 0013), and one pull request
    that records it, its dashboard and its alert rules in the product's governance repo. The API
    checks the choice first; a choice that still fails here falls back to the proposal, said in an
    event. A pull request that can't be opened never stops the feature."""
    from ..ops import observability as obs

    try:
        plan = obs.choose(recs, choice, approver=approvers)
    except obs.ObservabilityError as exc:
        plan = obs.choose(recs, None, approver=approvers)
        events.append(event("g4", "observability_choice_refused", str(exc)[:500], approver=approvers))
    comps = plan["components"]
    events.append(event("g4", "observability_plan", "; ".join(
        f"{repo.split('/', 1)[-1]}: dashboard template {p['template']} v{p['version']} ({p['choice']}), "
        f"{p['availability_pct']:g}%"
        + (f", {p['latency_ms']} ms" if p.get("latency_ms") else "") for repo, p in sorted(comps.items()))[:1000],
        approver=approvers, components=len(comps),
        new_templates=sum(1 for p in comps.values() if p.get("draft_template"))))
    out: dict = {"observability_plan": plan}
    pr = obs.record(services, state, plan)
    if pr.get("url"):
        out["observability_pr"] = pr["url"]
        events.append(event("g4", "observability_pr", pr["url"], files=pr["files"]))
    elif pr.get("error"):
        events.append(event("g4", "observability_pr_failed", pr["error"]))
    # The dashboard into the product's Grafana, through its file for the platform.
    try:
        shown = obs.to_platform(services, state, plan)
    except Exception as exc:  # noqa: BLE001 - never stops the feature
        shown = {"skipped": True, "why": f"{type(exc).__name__}: {exc}"[:500]}
    if shown.get("url"):
        out["observability_dashboard_pr"] = shown["url"]
        events.append(event("g4", "observability_dashboard_pr", shown["url"], files=shown.get("files", [])))
    else:
        events.append(event("g4", "observability_dashboard_skipped", str(shown.get("why", ""))[:500]))
    return out


def _eval_plan(services, state: FeatureState, recs: list[dict], choice: list | None, approvers: str,
               events: list) -> dict:
    """G4 approved: each agent's eval plan as people chose it, and its pull request (ADR 0017). The
    API checks the choice first; one that still fails here falls back to the proposal, said."""
    from ..ops import evals as evals_mod

    try:
        plan = evals_mod.choose(recs, choice, approver=approvers)
    except evals_mod.EvalPlanError as exc:
        plan = evals_mod.choose(recs, None, approver=approvers)
        events.append(event("g4", "eval_choice_refused", str(exc)[:500], approver=approvers))
    events.append(event("g4", "eval_plan", "; ".join(
        f"{repo.split('/', 1)[-1]}: k {p['k']}, {len(p['task_types'])} task types, {len(p['red_team'])} red-team"
        for repo, p in sorted(plan["agents"].items()))[:1000], approver=approvers))
    out: dict = {"eval_plan": plan}
    pr = evals_mod.record(services, state, plan)
    if pr.get("url"):
        out["eval_pr"] = pr["url"]
        events.append(event("g4", "eval_pr", pr["url"], files=pr["files"]))
    elif pr.get("error"):
        events.append(event("g4", "eval_pr_failed", pr["error"]))
    return out


def _observability_evidence(services, state: FeatureState, lane) -> dict | None:
    from ..ops import observability as obs

    return obs.evidence(services, state, lane)


def release_traceability(services, state: FeatureState, lane) -> dict:
    """What G6 shows and checks: the matrix's gaps and deferrals, the tracker's drift from it, and
    who may release despite gaps. Hotfixes (decided by on-call) are shown it but never blocked."""
    from .. import traceability

    arts = state.get("artifacts") or {}

    def load(kind: str) -> str:
        try:
            return services.artifacts.load(arts[kind]) if kind in arts else ""
        except Exception:
            return ""

    trace = traceability.build(state, load)
    drift, drift_error, drift_blocks = [], "", False
    sync = getattr(services, "work_sync", None)
    if sync is not None:
        try:
            got = sync.reconcile(state)
            drift, drift_blocks = got.get("drift") or [], bool(got.get("block"))
        except Exception as exc:  # a tracker outage never decides a release
            drift_error = f"{type(exc).__name__}: {exc}"
    hotfix = state.get("track") == "hotfix"
    blocks = not hotfix and (not trace["complete"] or (drift_blocks and bool(drift)))
    return {"complete": trace["complete"], "gaps": trace["gaps"], "deferred": trace["deferred"],
            "drift": drift, "drift_error": drift_error, "drift_blocks": drift_blocks, "blocks": blocks,
            "override_approvers": list(lane.approvers.get("traceability") or lane.approvers.get("g2") or []),
            "snapshot": traceability.snapshot(trace)}


def release_record_for(state: FeatureState, update: dict, records: list[dict], approvers: str) -> dict:
    """The change record for a G6 release, from the feature and what this approval just did."""
    from ..ops.changes import release_record

    n = sum(1 for g in state.get("gate_decisions") or [] if g.get("gate") == "g6")
    now_state = {**state, "deployments": {**(state.get("deployments") or {}), **(update.get("deployments") or {})},
                 "release": update.get("release") or state.get("release") or {},
                 "traceability": update.get("traceability") or state.get("traceability"),
                 "gate_decisions": [*(state.get("gate_decisions") or []), *records]}
    return release_record(now_state, approvers, n)


def record_change(services, rec: dict, update: dict, node: str) -> None:
    """Write a production change to the change log. A log that can't be written is said plainly:
    the change happened, and an auditor will look for it."""
    log = getattr(services, "changes", None)
    if log is None:
        return
    try:
        stored = log.record(rec)
        update.setdefault("events", []).append(event(node, "change_recorded", f"{stored['id']}: {rec['summary']}"))
    except Exception as exc:
        update.setdefault("events", []).append(event(node, "change_not_recorded", f"{type(exc).__name__}: {exc}"))


def assign_flag(services, state: FeatureState, actor: str) -> tuple[str, dict]:
    """Create the feature's flag (off in production, on before it) and return its key and an event.
    No flag service, or a failure, means no flag: the feature ships without one, and a launch
    holds it after staging instead of shipping it dark."""
    from ..integrations.flags import flag_key

    pid = state["product_id"]
    if state.get("flag"):
        return state["flag"], event("g4", "flag", f"Keeps feature flag {state['flag']}")
    if not services.flags.available(pid):
        return "", event("g4", "flag", "No flag service for this product: the feature ships without a flag")
    key = flag_key(pid, state["feature_id"], state["title"])
    try:
        services.flags.ensure(pid, key, name=f"{state['feature_id']} {state['title']}",
                              description=f"Valxel feature {state['feature_id']}: {state['title']}", actor=actor)
    except Exception as exc:
        return "", event("g4", "flag_failed", f"Couldn't create feature flag {key}: {exc}. "
                         "The feature continues without a flag.")
    return key, event("g4", "flag", f"Created feature flag {key}: off in production, on before it")


def design_review_for(services, snap, ref, state: FeatureState) -> dict | None:
    from ..knowledge import design_review

    pack, _ = design_knowledge(services, snap)
    if not pack:
        return None
    hld, prd = services.artifacts.load(ref), (state.get("artifacts") or {}).get("PRD")
    # Approving G4 approves who keeps each rule and decision (ADR 0021).
    return {**design_review(hld, pack, state["feature_id"]),
            "owners": owners.review(hld, services.artifacts.load(prd) if prd else "", pack,
                                    owners.product_repos(snap, hld))}


_hld_adrs = hld_adrs  # moved to agents.parse (the core): knowledge.writeback reads it too


def _design_entry(state: FeatureState, design: dict) -> dict:
    return {"id": capability_id(state), "product_id": state["product_id"], "name": state["title"],
            "feature": state["feature_id"], "adrs": design.get("adrs", []), "patterns": design.get("patterns", []),
            "contracts": [c for c in design.get("contracts", []) if c.get("next")]}


# What build can send back to when the approved design turns out wrong, and the approvals each undoes:
# a new spec must be designed and architected again; a new design or architecture must fit again.
REOPEN = ("spec", "design", "architecture")
REOPEN_UNDOES = {"spec": ("g2", "g3", "g4"), "design": ("g3",), "architecture": ("g4",)}


def reopen(state: FeatureState, to: str, esc: dict, d: dict) -> dict:
    """Send approved work back to `to`, with what build found and what people added. The gates it
    undoes decide again; plan and build run again after them, on the same branch."""
    issues = [i for i in esc.get("design_issues") or [] if i.get("document") == to] or esc.get("design_issues") or []
    said = "Build found this can't be built as approved:\n" + "\n".join(
        f"- {i.get('section') or 'the document'}: {i['problem']} (evidence: {i.get('evidence') or 'none given'}; "
        f"{i['by']} on {i['task']})" for i in issues) + (f"\n\nFrom {d['approver']}: {d['feedback']}" if d["feedback"] else "")
    return {"feedback": {to: said}, "approvals": {g: False for g in REOPEN_UNDOES[to]},
            "phase_status": {to: "reopened", "plan": "pending", "build": "pending"},
            "escalations": {"build": {**esc, "resolved": True}},
            "rerun_repos": [], "ci_retries": 0, "ci_failures": [],
            "reopened": list(state.get("reopened") or []) + [to],
            **({"ui": True} if to == "design" else {})}


def make_escalation(phase: str, services):
    spec = PHASE_SPECS[phase]

    def escalate(state: FeatureState) -> Command:
        esc = state.get("escalations", {}).get(phase, {})
        last = (state.get("artifacts") or {}).get(spec.kind)
        draft = services.artifacts.load(last) if last and phase in DOC_PHASES else ""
        packet = {
            "type": "escalation", "phase": phase, "feature_id": state["feature_id"],
            "product_id": state["product_id"], "title": state["title"],
            "reason": esc.get("reason", ""), "findings": esc.get("findings", []),
            # Set when the agents stopped for making no progress: the pattern, and between whom.
            **({"stall": esc["stall"]} if esc.get("stall") else {}),
            # Build found the approved design wrong: people can reopen the document it names.
            **({"design_issues": esc["design_issues"]} if esc.get("design_issues") else {}),
            "artifact": state.get("artifacts", {}).get(spec.kind),
            "cost_usd": round(float(state.get("cost_usd", 0.0)), 4),
            "budget_usd": state.get("token_budget_usd"),
            # What people already asked for, and the agents' last draft to finish yourself.
            "history": correction_history(state, phase), "revisions": times_sent_back(state, phase),
            "content": draft,
            "agent_notes": list((state.get("diaries") or {}).get(phase) or []),
            "allowed": list(allowed := ESCALATION_DECISIONS + (REOPEN if esc.get("design_issues") else ())),
        }
        d = normalize(interrupt(packet), allowed)
        rec = _record(f"escalation:{phase}", phase, d)
        update: dict = {"gate_decisions": [rec]}
        mine = d.get("artifact_content") or ""
        changed = d["decision"] == "resolved" and bool(mine.strip()) and mine.strip() != draft.strip()
        if phase in DOC_PHASES and d["decision"] != "abort":
            label_eval_case(services, state, phase, {**rec, "decision": f"escalation_{d['decision']}"},
                            human=mine if changed else None,
                            reference=(mine if changed else draft) if d["decision"] == "resolved" else "")
        if d["decision"] == "resolved":
            rec["changed"] = changed  # the pilot report: did people fix the document, or accept it as it was?
        said = correction(state, f"escalation:{phase}", phase, "resolved" if changed else d["decision"], d,
                          len(state.get("gate_decisions") or []) + 1,
                          changes=lessons.changes(draft, mine) if changed else None)
        teaches = d["decision"] == "retry" or changed or said["remember"]
        learned = lessons.learn(services, state, [said] if teaches else [])
        if d.get("budget_usd"):  # a human may raise the budget, up to the platform ceiling
            update["token_budget_usd"] = min(float(d["budget_usd"]), services.settings.limits.max_budget_usd)

        if d["decision"] == "abort":
            update |= {"status": "aborted", "events": [event(f"escalate_{phase}", "aborted", d["feedback"])] + learned}
            return Command(goto=END, update=update)
        if d["decision"] == "retry":
            update |= {"feedback": {phase: d["feedback"]},
                       "events": [event(f"escalate_{phase}", "retry", d["feedback"], approver=d["approver"])] + learned}
            return Command(goto=phase, update=update)
        if d["decision"] in REOPEN and getattr(services, "gate_outcomes", None) is not None:
            # Approvals build has now undone didn't hold: the confidence record counts them as misses.
            services.gate_outcomes.missed(state["feature_id"], REOPEN_UNDOES[d["decision"]],
                                          f"reopened from build: {d['decision']}")
        if d["decision"] == "spec" and state.get("rules"):  # its rules aren't approved any more
            spec_rules.carry_rules(services, state, {})
            update["rules"] = {}
        if d["decision"] in REOPEN:  # build found the approved design wrong: back to that document
            return Command(goto=d["decision"], update=update | reopen(state, d["decision"], esc, d) | {
                "events": [event(f"escalate_{phase}", "reopened", d["feedback"], approver=d["approver"],
                                 to=d["decision"], issues=esc.get("design_issues") or [])] + learned})

        # resolved: the human took the phase over and hands back a finished artifact.
        update |= {"phase_status": {phase: "resolved"}, "escalations": {phase: {**esc, "resolved": True}},
                   "events": [event(f"escalate_{phase}", "resolved", d["feedback"], approver=d["approver"])] + learned}
        if mine.strip() and (changed or not draft):
            update |= human_artifact(services, state, phase, mine)
        if phase == "plan":
            ref = update.get("artifacts", {}).get("PLAN") or state.get("artifacts", {}).get("PLAN")
            update["tasks"] = parse_tasks(services.artifacts.load(ref)) if ref else []
            update["cases"] = parse_cases(services.artifacts.load(ref)) if ref else []
        if phase == "architecture":
            ref = update.get("artifacts", {}).get("HLD") or state.get("artifacts", {}).get("HLD")
            snap = services.feature_snapshot(state)
            affected = [r["name"] for r in parse_affected_repos(services.artifacts.load(ref))] if ref else []
            update["lanes_touched"] = touched_lanes(snap, affected)
        if spec.gate in CROSS_LANE_GATES:
            # Other lanes may be affected, so their owners still decide at the gate.
            return Command(goto=spec.gate, update=update)
        if spec.gate:  # the human's resolution stands in for the gate approval
            update["approvals"] = {spec.gate: True}
            if phase == "spec":
                update |= spec_rules.resolved_spec(
                    services, state, (update.get("artifacts") or state["artifacts"]).get("PRD"), d["approver"])
            if phase == "spec" and "g2" in profiles.get(state.get("profile")).skips_gates:
                return Command(goto="architecture", update=update)  # express: G4 reviews the spec too
            return Command(goto=approve_target(spec.gate, state), update=update)
        nxt = after_ci(state, services) if phase == "build" else after_phase(phase, state)  # a person vouched for CI
        return Command(goto=nxt, update=update)

    targets = {phase, END}
    if spec.gate in CROSS_LANE_GATES:
        targets.add(spec.gate)
    elif spec.gate:
        t = GATE_APPROVE_TARGET[spec.gate]
        targets |= set(t) if isinstance(t, list) else {t}
        if phase == "spec":
            targets.add("architecture")
    elif phase == "build":
        targets |= {"g5", "merge_train"} | set(REOPEN)
    else:
        targets.add(NEXT_AFTER_PHASE[phase])
    return escalate, tuple(sorted(targets))


def join(state: FeatureState) -> Command:
    """Plan starts only when both G3 (design) and G4 (architecture) are approved."""
    a = state.get("approvals", {})
    if a.get("g3") and a.get("g4"):  # then check they fit together (valxel_sdlc.fit)
        return Command(goto="fit", update={"events": [event("join", "design_and_architecture_approved")]})
    return Command(goto=END, update={"events": [event("join", "waiting_for_other_gate")]})


def ship_options(services, state: FeatureState) -> dict:
    """G1's question: how does this ship? Its current answer and the releases it could join."""
    opener = getattr(services, "open_releases", None)
    releases = opener(state["product_id"]) if callable(opener) else []
    return {"current": state.get("ship") or {"own": True, "why": "On its own"}, "releases": releases}


def ship_choice(services, state: FeatureState, d: dict) -> tuple[dict | None, dict | None]:
    """An approval's answer to "how does this ship?": (the new `ship`, an event), or (None, None)
    when it didn't change it. "" means on its own; a release must still be open."""
    if "ship" not in d:
        return None, None
    want = str(d.get("ship") or "")
    now_rid = (state.get("ship") or {}).get("release_id", "")
    if want == now_rid and (want or (state.get("ship") or {}).get("own")):
        return None, None
    if want:
        opener = getattr(services, "open_releases", None)
        if not any(r["id"] == want for r in (opener(state["product_id"]) if callable(opener) else [])):
            return None, event("g1", "ship_refused", f"{want} isn't an open release: how it ships didn't change")
        return ({"release_id": want, "chosen": True, "why": f"Joined at G1 by {d['approver']}"},
                event("g1", "ship", f"Ships with {want}", approver=d["approver"]))
    return ({"own": True, "chosen": True, "why": f"On its own, decided at G1 by {d['approver']}"},
            event("g1", "ship", "Ships on its own", approver=d["approver"]))


def launch_flag_warning(services, state: FeatureState) -> str:
    """Why a feature in a launch won't ship dark, or "" (it has a flag, or isn't in a launch)."""
    rel = services.release_for(state["feature_id"]) if callable(getattr(services, "release_for", None)) else None
    if not rel or rel["model"] != "launch" or state.get("flag"):
        return ""
    flags = getattr(services, "flags", None)
    if flags is not None and flags.available(state["product_id"]):
        return ""  # one is created at approval; a failure there is reported then
    return (f"This feature is in launch {rel['id']}, which ships its features dark behind flags, but "
            f"{state['product_id']} has no flag service: it will wait after staging until the launch is "
            "approved, like a train. Set up the product's flags, or move it to a train or on its own.")


def _propose_calls(services, state, ref) -> dict:
    """The design's new calls, proposed to the product's security repo (valxel_sdlc.product_security)."""
    from ..product_security import propose

    try:
        out = propose(services, state["product_id"], state["feature_id"], services.artifacts.load(ref) if ref else "")
    except Exception as exc:  # noqa: BLE001 - the gate stands; the calls can be added by hand
        return event("g4", "mesh_calls_not_proposed", f"{type(exc).__name__}: {exc}"[:500])
    if out.get("url"):
        return event("g4", "mesh_calls_proposed", out["url"], calls=len(out["calls"]))
    return event("g4", "mesh_calls_unchanged", out.get("why") or "the security repo already allows them")


def _aws_access(hld: str) -> list[dict]:
    from ..cloud_access_flow import g4_view

    return g4_view(hld)
