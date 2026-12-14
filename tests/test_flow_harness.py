"""The harness around the flows: each flow run end to end in stub mode leaves what the harness needs
(eval cases labelled at their gates, events the flow check reads) and follows its design.

The scripts follow the prototype's flows: a product inception from intent to setup, and a recovery
from repos to a recorded domain map."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from valxel_sdlc import evals, flows, health
from valxel_sdlc.inception import Vision
from valxel_sdlc.integrations import StubGitHub


def _decide(engine, tid, gate, decision="approve", feedback=""):
    [p] = [p for p in engine.pending(tid) if p.get("gate") == gate]
    engine.decide(tid, p["interrupt_id"], {"decision": decision, "approver": "council", "feedback": feedback})


def _rules(engine):
    return health.Rules.load(engine.services.settings.config_dir).flows


def test_an_inception_from_intent_to_setup_keeps_labelled_cases_and_follows_its_design(engine):
    engine.services.github = StubGitHub()
    v = Vision(name="Bakery", org="acme-bakery", vision="Neighbourhood bakeries take preorders online",
               workspace="wrkspc-bakery")
    tid = engine.create_inception(v, created_by="founder")
    _decide(engine, tid, "brief", "revise", "Name the success measure")
    _decide(engine, tid, "brief")
    _decide(engine, tid, "product")
    state = engine._state(tid)
    assert any(e["node"] == "setup" for e in state["events"])

    cases = {c.phase: c for c in engine.services.evals.cases(labeled=False) if c.feature_id == tid}
    assert set(cases) == {"inception_brief", "inception_architecture", "inception_roadmap"}
    briefs = sorted((c for c in engine.services.evals.cases(labeled=False) if c.phase == "inception_brief"),
                    key=lambda c: c.id)
    assert [c.label["decision"] for c in briefs] == ["revise", "approve"]  # the second draft was approved
    assert briefs[-1].label["first_time"] is False and briefs[-1].reference == state["brief"]
    assert cases["inception_architecture"].label["first_time"] is True
    assert cases["inception_roadmap"].ctx["architecture"] and cases["inception_architecture"].ctx["brief"]

    # The config gate replays them like any other phase's cases.
    r = evals.replay(engine.services, cases["inception_architecture"])
    assert r["passed"] is True and r["must_met"] == 1.0 and r["critic_agrees"] is True

    assert flows.check(engine, _rules(engine), now=datetime.now(UTC)) == []


def test_the_flow_check_names_steps_out_of_order_too_many_repeats_and_long_waits(engine):
    rules = _rules(engine)["inception"]
    t0 = datetime(2026, 12, 1, tzinfo=UTC)

    def ev(node, kind, day):
        return {"node": node, "kind": kind, "at": (t0 + timedelta(days=day)).isoformat()}

    fine = {"events": [ev("brief", "passed", 0), ev("brief_gate", "approved", 1), ev("architecture", "passed", 1),
                       ev("roadmap", "passed", 1), ev("product_gate", "approved", 2), ev("setup", "governance", 2)]}
    assert flows.check_thread("INCEPTION-PRD-1", "inception", fine, rules, waiting=False, now=t0) == []

    early = {"events": [ev("brief", "passed", 0), ev("architecture", "passed", 0), ev("brief_gate", "approved", 1)]}
    [f] = flows.check_thread("INCEPTION-PRD-2", "inception", early, rules, waiting=False, now=t0)
    assert f["rule"] == "after" and "architecture:passed" in f["says"] and "brief_gate:approved" in f["says"]

    churn = {"events": [ev("brief_gate", "revise", d) for d in range(4)]}
    [f] = flows.check_thread("INCEPTION-PRD-3", "inception", churn, rules, waiting=False, now=t0)
    assert f["rule"] == "max" and "4 times" in f["says"]

    stuck = {"events": [ev("brief", "passed", 0)]}
    [f] = flows.check_thread("INCEPTION-PRD-4", "inception", stuck, rules, waiting=True, now=t0 + timedelta(days=20))
    assert f["rule"] == "waiting" and "20 days" in f["says"]
    assert flows.check_thread("INCEPTION-PRD-4", "inception", stuck, rules, waiting=False,
                              now=t0 + timedelta(days=20)) == []  # not waiting on a person: finished or running


def test_health_counts_an_inceptions_steps_and_gates_apart_from_features():
    at = datetime.now(UTC).isoformat()
    inception = {"feature_id": "INCEPTION-PRD-1", "_kind": "inception",
                 "events": [{"node": "architecture", "kind": "passed", "attempts": 2, "at": at}],
                 "gate_decisions": [{"gate": "product", "decision": "revise", "at": at}]}
    feature = {"feature_id": "CLN-FEAT-1",
               "events": [{"node": "architecture", "kind": "passed", "attempts": 1, "at": at}],
               "gate_decisions": [{"gate": "g3", "decision": "approve", "at": at}]}
    m = health.measure([inception, feature], [], since="2000-01-01", until="2999-01-01")
    assert m["phases"]["inception:architecture"]["loops_mean"] == 2 and m["phases"]["architecture"]["loops_mean"] == 1
    assert m["gates"]["inception:product"]["first_time_approval"] == 0 and m["gates"]["g3"]["first_time_approval"] == 1


def test_the_inception_rubric_is_config_and_asks_for_a_design_derived_from_the_brief(engine):
    from valxel_sdlc.inception import rubrics

    items = {i.id: i for i in rubrics.for_doc(engine.services.settings.config_dir, "architecture")}
    assert items["derived"].must and "template" in items["derived"].text
    assert items["traces"].must
