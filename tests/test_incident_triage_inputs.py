"""Triage's own checks and its eval case's inputs (ADR 0018)."""

from valxel_sdlc.eval_case import EvalCase
from valxel_sdlc.ops.incident import parse_actions, triage_prompt, unverified

INC = {"incident_id": "SHOP-INC-1", "product_id": "SHOP", "title": "Checkout errors", "severity": "SEV2",
       "component": "acme-shop/shop-checkout-api", "root_why": "", "may": [], "analysis": {},
       "signals": [{"source": "grafana", "status": "firing", "severity": "critical", "title": "Checkout 5xx",
                    "detail": "TypeError in tax.py after SHOP-FEAT-7"}],
       "suspects": [{"feature_id": "SHOP-FEAT-7", "title": "Tax rounding", "released_at": "2026-12-16T10:00:00Z",
                     "flag": "tax-rounding", "flag_on": True}],
       "observed": {"logs": ["TypeError: unsupported operand"], "metrics": {"error_rate": 0.31}}}


def test_a_target_triage_wasnt_shown_is_flagged_and_a_known_one_isnt():
    prompt = triage_prompt(INC, [], [])[0]
    comps = {"acme-shop/shop-checkout-api", "acme-shop/shop-terminal-app"}
    ok = parse_actions("## Proposed actions\n- flag_off: SHOP-FEAT-7\n- rollback: acme-shop/shop-terminal-app\n")
    assert unverified(ok, prompt, comps) == []
    odd = parse_actions("## Proposed actions\n- flag_off: SHOP-FEAT-99\n- rollback: acme-shop/ledger\n- monitor: x\n")
    assert unverified(odd, prompt, comps) == ["flag_off SHOP-FEAT-99", "rollback acme-shop/ledger"]


def test_a_case_with_inputs_is_replayed_with_the_current_prompt(monkeypatch):
    from valxel_sdlc import evals
    from valxel_sdlc.ops import incident

    sent = {}

    class Ledger:
        def records(self):
            return []

    class Res:
        text, cost_usd, tokens = "## Proposed actions\n- flag_off: SHOP-FEAT-7\n", 0.0, 0

    def run_agent(services, **kw):
        sent["tail"] = kw["tail"]
        return Res()

    monkeypatch.setattr("valxel_sdlc.roadmap.graphs.run_agent", run_agent)
    monkeypatch.setattr(incident, "triage_prompt", lambda c, t, tl: (f"CURRENT PROMPT for {c['incident_id']}", "", ""))
    case = EvalCase(id="SHOP-INC-1:triage:1", product_id="SHOP", feature_id="SHOP-INC-1", phase="triage",
                    data_class="general", at="2026-12-16T00:00:00Z", config_version="x", status="passed", output="",
                    ctx={"tail": "THE OLD PROMPT", "incident": INC, "component": INC["component"]},
                    label={"decision": "recovered", "recovered": True,
                           "mitigations": [{"type": "flag_off", "target": "SHOP-FEAT-7"}]})
    r = evals._replay_triage(type("S", (), {"ledger": Ledger()})(), case)
    assert sent["tail"] == "CURRENT PROMPT for SHOP-INC-1" and r["passed"] is True and r["wrong_action"] is False


def test_a_postmortem_is_checked_against_the_incidents_record():
    from valxel_sdlc.evaluators import run_checks
    from valxel_sdlc.ops.incident import postmortem_record
    from valxel_sdlc.ops.remediation import AGENT

    state = {"incident_id": "SHOP-INC-1", "component": "acme-shop/shop-checkout-api",
             "triage": "SHOP-FEAT-7 changed checkout most recently.",
             "taken": [{"type": "flag_off", "feature_id": "SHOP-FEAT-7", "ok": True, "by": AGENT}]}
    rec = postmortem_record(state)
    assert rec["done"] == ["flag_off SHOP-FEAT-7 (by the tool)"] and rec["known_features"] == ["SHOP-FEAT-7"]
    good = ("## Timeline\n- 13:05 errors\n\n## Cause\nSHOP-FEAT-7's rounding.\n\n## What we did\n"
            "- The tool turned off SHOP-FEAT-7's flag.\n\n## Follow-ups\n- checkout team: test Decimal tax\n")
    assert run_checks("postmortem", good, rec) == []
    bad = good.replace("## Follow-ups\n- checkout team: test Decimal tax\n", "") + "We also turned off SHOP-FEAT-9."
    assert run_checks("postmortem", bad, rec) == [
        "No '## Follow-ups' section", "Names features the incident's record doesn't: SHOP-FEAT-9"]
    assert "the record shows none was taken" in run_checks("postmortem", good, {**rec, "done": []})[0]


def test_the_tools_guess_at_what_broke_comes_from_the_record():
    from valxel_sdlc.ops.incident import guess_product_cause

    fixed = {"events": [{"kind": "recovered"}], "component": "c",
             "taken": [{"type": "rollback", "component": "c", "ok": True}]}
    assert guess_product_cause(fixed, [{"category": "error"}]) == "deploy"
    assert guess_product_cause({**fixed, "taken": [{"type": "flag_off", "feature_id": "F-FEAT-1", "ok": True}]}, []) \
        == "feature_flag"
    assert guess_product_cause({"events": []}, [{"category": "cost"}]) == "cost"
    assert guess_product_cause({"events": [{"kind": "recovered"}]}, [{"category": "error"}]) == "unknown"
