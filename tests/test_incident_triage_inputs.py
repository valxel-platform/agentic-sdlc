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
