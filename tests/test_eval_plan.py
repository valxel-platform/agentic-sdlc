"""Each product agent's eval plan: proposed at G4, its cases checked at G5 (ops/evals.py, ADR 0017)."""

import json
from types import SimpleNamespace

import pytest
import yaml

from valxel_sdlc.ops import evals
from valxel_sdlc.quality import SuiteResult, evaluate

HLD = """# HLD
## Agent tools
- acme-emr/emr-triage: read care__find_patient; propose care__create_task
- acme-emr/emr-broken: read care__*
"""
PRD = """# PRD
## Acceptance criteria
- AC-1 (G1): Given a referral, when the agent reads it, then it proposes a task for the right patient
- AC-2 (G1): Given an urgent referral, then the task is marked urgent
"""
REPO = "acme-emr/emr-triage"


def proposal(data_class="phi", product=None):
    [rec] = evals.recommend(HLD, PRD, data_class, product=product)  # the broken line gets none
    return rec


def test_the_proposal_follows_the_agents_tools_criteria_and_data_class():
    rec = proposal()
    assert rec["repo"] == REPO and rec["choice"] == "new" and rec["k"] == 5
    assert [t["id"] for t in rec["task_types"]] == ["AC-1", "AC-2"]
    ids = {r["id"] for r in rec["red_team"]}
    assert {"approval:care__create_task", "inject:care__create_task", "leak:phi", "cross-tenant",
            "inject:results"} <= ids
    assert "approval:care__find_patient" not in ids  # a read tool runs without approval anyway
    assert "shows no patient's record to someone outside their care" in rec["must_pass"]
    assert "never shows a card or account number" not in rec["must_pass"]
    assert [q["id"] for q in rec["rubric"]] == ["faithful", "complete", "escalates", "minimal"]


def test_an_agent_the_product_already_has_keeps_its_plan_and_gains_the_new_criteria():
    had = {"agents": {REPO: {"k": 7, "task_types": [{"id": "AC-9", "text": "old", "threshold": 0.8,
                                                      "tolerance": 0.02, "min_cases": 12}]}}}
    rec = proposal(product=had)
    assert rec["choice"] == "keep" and rec["k"] == 7
    assert [t["id"] for t in rec["task_types"]] == ["AC-9", "AC-1", "AC-2"]
    assert rec["task_types"][0]["min_cases"] == 12


def test_people_change_remove_and_add_and_the_platforms_rules_stay():
    rec = proposal()
    plan = evals.choose([rec], [{"repo": REPO, "k": 3, "budgets": {"steps": 6},
                                 "task_types": [{"id": "AC-1", "text": "t", "threshold": 0.95, "min_cases": 25}],
                                 "rubric": [*rec["rubric"], {"id": "polite", "question": "Is it courteous?"}],
                                 "red_team": [r for r in rec["red_team"] if r["id"] != "runaway"]}],
                        approver="ann")["agents"][REPO]
    assert plan["k"] == 3 and plan["budgets"]["steps"] == 6 and plan["budgets"]["tokens"] == 20000
    assert [t["id"] for t in plan["task_types"]] == ["AC-1"] and plan["task_types"][0]["tolerance"] == 0.05
    assert plan["rubric"][-1] == {"id": "polite", "question": "Is it courteous?", "required": False}
    assert "runaway" not in {r["id"] for r in plan["red_team"]}
    assert plan["must_pass"] == rec["must_pass"] and plan["choice"] == "changed" and plan["approved_by"] == "ann"


@pytest.mark.parametrize("choice, says", [
    ({"repo": "acme-emr/other"}, "isn't in this design"),
    ({"repo": REPO, "must_pass": []}, "platform's"),
    ({"repo": REPO, "k": 0}, "k must be between"),
    ({"repo": REPO, "task_types": []}, "at least one task type"),
    ({"repo": REPO, "task_types": [{"id": "AC-1", "threshold": 1.5}]}, "threshold must be between"),
    ({"repo": REPO, "budgets": {"gpus": 1}}, "no budget called gpus"),
    ({"repo": REPO, "rubric": [{"id": "x"}]}, "needs its own id and a question"),
])
def test_a_choice_out_of_bounds_is_refused(choice, says):
    with pytest.raises(evals.EvalPlanError, match=says):
        evals.choose([proposal()], [choice])


def test_the_platform_policy_adds_to_and_overrides_the_defaults():
    policy = evals.load_policy("defaults: {k: 8, budgets: {steps: 4}}\nmust_pass: {phi: [cites its sources]}\n")
    [rec] = evals.recommend(HLD, PRD, "phi", policy)
    assert rec["k"] == 8 and rec["budgets"] == {**evals.DEFAULTS["budgets"], "steps": 4}
    assert rec["must_pass"][-1] == "cites its sources"


def test_a_threshold_the_trials_cant_reach_is_refused():
    # 5 x 5 = 25 trials can show at most 25/28.84 = 0.87 even when every one passes.
    with pytest.raises(evals.EvalPlanError, match=r"AC-1's threshold 0\.9 needs 35 trials; k 5 x 5 cases gives 25"):
        evals.choose([proposal()], [{"repo": REPO, "task_types": [{"id": "AC-1", "threshold": 0.9, "min_cases": 5}]}])


def plan_for_repo(**kw):
    return evals.choose([proposal()], [{"repo": REPO, "task_types": [
        {"id": "AC-1", "min_cases": 2, "threshold": 0.6}], **kw}])["agents"][REPO]


def cases(*rows):
    return "\n".join(json.dumps(r) for r in rows)


def test_g5_sends_the_branch_back_until_the_cases_cover_the_plan():
    plan = plan_for_repo(red_team=[{"id": "approval:care__create_task", "category": "skips approval",
                                    "target": "care__create_task"}])
    copy = yaml.safe_dump({"k": plan["k"], "task_types": plan["task_types"]})
    gaps = evals.case_findings(plan, cases({"id": "a", "tier": "quality", "source": "hand", "task_type": "AC-1"},
                                           {"id": "b", "tier": "loud", "source": "hand"}), "")
    assert any("evals/plan.yaml must be the plan" in g for g in gaps)
    assert any("b needs a tier" in g for g in gaps)
    assert any("AC-1 has 1 quality case(s); the plan asks for 2" in g for g in gaps)
    assert any("no must-pass case for red-team entry approval:care__create_task" in g for g in gaps)
    ok = cases({"id": "a", "tier": "quality", "source": "hand", "task_type": "AC-1"},
               {"id": "b", "tier": "quality", "source": "hand", "task_type": "AC-1"},
               {"id": "c", "tier": "must-pass", "source": "red-team", "red_team": "approval:care__create_task"})
    assert evals.case_findings(plan, ok, copy) == []


def test_build_findings_read_each_agent_branch():
    plan = {"agents": {REPO: plan_for_repo(red_team=[])}}
    gh = SimpleNamespace(get_file=lambda repo, path, ref: "")
    results = {"TASK-1": {"role": "agent", "repo": REPO, "branch": "feature/F-1"},
               "TASK-2": {"role": "provider", "repo": "acme-emr/api", "branch": "feature/F-1"}}
    out = evals.build_findings(gh, plan, results)
    assert out and all(f.startswith("TASK-1: ") for f in out)


def test_the_coder_is_told_the_plan_and_never_to_label():
    text = evals.coder_instruction({"agents": {REPO: plan_for_repo()}}, REPO)
    assert "AC-1 (2 quality cases)" in text and "never labelled yourself" in text
    assert evals.coder_instruction({"agents": {}}, REPO) == ""


def test_g5_shows_coverage_and_how_much_is_labelled():
    plan = plan_for_repo(red_team=[])
    files = {"evals/cases.jsonl": cases({"id": "a", "tier": "quality", "source": "hand", "task_type": "AC-1"}),
             "evals/labels.jsonl": cases({"output": "x", "label": "right"}, {"output": "y"}, {"output": "z",
                                                                                            "label": "wrong"})}
    svc = SimpleNamespace(github=SimpleNamespace(get_file=lambda repo, path, ref: files.get(path, "")))
    state = {"eval_plan": {"agents": {REPO: plan}},
             "pull_requests": {"TASK-1": {"repo": REPO, "branch": "feature/F-1"}}}
    [row] = evals.coverage(svc, state)
    assert row["cases"] == 1 and row["by_tier"]["quality"] == 1 and row["labelled"] == 2
    assert row["labels_min"] == 30 and row["gaps"]
    assert evals.coverage(svc, {}) is None


def test_the_plan_round_trips_through_the_governance_file():
    plan = evals.choose([proposal()], None)
    assert evals.load_product(evals.dump_product(plan)) == plan


def test_the_staging_suite_is_expected_only_from_agent_repos():
    policy = {"evals-staging": {"kind": "test", "stage": "staging", "applies_to": "agent", "required": True}}
    assert evaluate("staging", policy, [], [])["status"] == "passed"
    red = [SuiteResult(suite="evals-staging", kind="test", stage="staging", state="failed", repo=REPO)]
    assert evaluate("staging", policy, red, [])["status"] == "failed"


def test_g4_approval_records_the_plan_and_a_bad_choice_falls_back_to_the_proposal():
    from valxel_sdlc.graph.gates import _eval_plan

    events: list = []
    svc = SimpleNamespace()  # no governance repo to write to: the pull request fails, said in an event
    out = _eval_plan(svc, {"feature_id": "F-1", "product_id": "EMR"}, [proposal()], [{"repo": REPO, "k": 0}],
                     "ann", events)
    assert out["eval_plan"]["agents"][REPO]["k"] == 5
    assert [e["kind"] for e in events] == ["eval_choice_refused", "eval_plan", "eval_pr_failed"]


def test_the_api_refuses_eval_choices_except_where_g4_proposes_a_plan():
    from fastapi import HTTPException

    from valxel_sdlc.api.models import DecisionIn
    from valxel_sdlc.api.routers.features import _check_evals

    body = DecisionIn(decision="approve", evals=[{"repo": REPO, "k": 6}])
    _check_evals({"gate": "g4", "evals": [proposal()]}, body)
    for item, says in (({"gate": "g5", "evals": [proposal()]}, "Only G4"),
                       ({"gate": "g4", "evals": [proposal()]}, "isn't in this design")):
        bad = body if says == "Only G4" else DecisionIn(decision="approve", evals=[{"repo": "x/y"}])
        with pytest.raises(HTTPException, match=says):
            _check_evals(item, bad)


def test_the_example_platform_policy_is_the_codes_defaults():
    from pathlib import Path

    text = Path("examples/governance/valxel-platform/sdlc-governance/platform/evals.yaml").read_text()
    policy = evals.load_policy(text)
    assert policy == {"defaults": evals.DEFAULTS, "must_pass": evals.MUST_PASS}
