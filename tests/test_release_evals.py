"""Evals at release (valxel_sdlc.release_evals and the rehearsal's eval steps): when they run, what
they replay, through which gateway, and the verdict against the bar and the running release."""

import json
import time

import pytest
from test_rehearsal import CANDIDATE, CURRENT

from valxel_sdlc import evals
from valxel_sdlc import rehearsal as R
from valxel_sdlc import release_evals as E


@pytest.fixture
def work(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "WORK", tmp_path / "work")
    monkeypatch.setattr(R, "FILES", tmp_path / "files")
    (tmp_path / "work").mkdir()
    (tmp_path / "files").mkdir()
    (tmp_path / "files" / "current.yaml").write_text(CURRENT)
    (tmp_path / "files" / "candidate.yaml").write_text(CANDIDATE)
    R.install()
    return tmp_path / "work"


def _result(case_id, phase="inception_brief", passed=True, must=1.0, cost=0.1, **kw):
    return {"case_id": case_id, "phase": phase, "data_class": "general", "passed": passed, "findings": 0,
            "must_met": must, "critic_agrees": None, "pairwise": None, "cost_usd": cost, "duration_s": 1.0,
            "trace_ids": [], **kw}


def test_the_settings_list_triggers_and_a_bar(work):
    s = json.loads((work / "evals.json").read_text())
    assert "config:models.yaml" in s["triggers"] and "root:evals/cases/*.jsonl" in s["triggers"]
    assert 0 < s["bar"]["pass_rate"] <= 1 and s["bar"]["max_drop"] > 0


def test_the_fingerprint_prefers_the_deployments_config_and_names_what_changed(tmp_path):
    over, default, pkg = tmp_path / "over", tmp_path / "default", tmp_path / "pkg"
    for d in (over, default, pkg / "agents"):
        d.mkdir(parents=True)
    (default / "models.yaml").write_text("roles: {}\n")
    (default / "tools.yaml").write_text("x: 1\n")
    (over / "models.yaml").write_text("roles: {spec: claude-opus}\n")
    (pkg / "agents" / "spec.py").write_text("PROMPT = 'a'\n")
    roots = {"config": [over, default], "package": [pkg]}
    triggers = ["config:models.yaml", "config:tools.yaml", "package:agents/**/*.py"]
    a = R.fingerprint(triggers, roots)
    assert set(a) == {"config:models.yaml", "config:tools.yaml", "package:agents/spec.py"}
    (default / "models.yaml").write_text("roles: {spec: claude-haiku}\n")  # hidden by the overlay
    assert R.fingerprint(triggers, roots) == a
    (pkg / "agents" / "spec.py").write_text("PROMPT = 'b'\n")
    b = R.fingerprint(triggers, roots)
    assert [k for k in a if a[k] != b[k]] == ["package:agents/spec.py"]


def test_no_eval_gateway_or_nothing_changed_skips_them(work, monkeypatch):
    R.fingerprint_step("current")
    R.fingerprint_step("candidate")
    monkeypatch.setenv("REHEARSAL_EVAL_GATEWAY_URL", "http://valxel-llm-gateway-eval.valxel:8080")
    monkeypatch.delenv("REHEARSAL_EVAL_GATEWAY_KEY", raising=False)  # its secret isn't in the store yet
    R.evals_step("candidate")
    assert R.report()["evals"] == {"state": "skipped",
                                   "reason": "no eval gateway (REHEARSAL_EVAL_GATEWAY_URL and _KEY)"}
    (work / "steps.jsonl").unlink()
    monkeypatch.setenv("REHEARSAL_EVAL_GATEWAY_KEY", "k-eval")
    R.evals_step("candidate")
    assert R.report()["evals"] == {"state": "skipped", "reason": "nothing that steers the models changed"}


def test_a_failed_eval_run_is_the_evals_verdict_not_the_rehearsals(work, monkeypatch):
    (work / "fingerprint-current.json").write_text(json.dumps({"config:models.yaml": "a"}))
    (work / "fingerprint-candidate.json").write_text(json.dumps({"config:models.yaml": "b"}))
    monkeypatch.setenv("REHEARSAL_EVAL_GATEWAY_URL", "http://gw")
    monkeypatch.setenv("REHEARSAL_EVAL_GATEWAY_KEY", "k")

    def boom(*a, **k):
        raise AssertionError("gateway refused the key")
    monkeypatch.setattr(R, "_sub", boom)
    assert R.evals_step("candidate", "corpus") == 0
    for s in R.STEPS:
        R.record(s, True, time.time())
    got = R.report()
    assert got["passed"] and got["evals"]["state"] == "error" and "refused" in got["evals"]["reason"]


def test_the_eval_run_calls_only_the_eval_gateway_and_never_the_copy(work, monkeypatch):
    monkeypatch.setenv("REHEARSAL_EVAL_GATEWAY_URL", "http://valxel-llm-gateway-eval.valxel:8080")
    monkeypatch.setenv("REHEARSAL_EVAL_GATEWAY_KEY", "k-eval")
    monkeypatch.setenv("VALXEL_LLM_GATEWAY_URL", "http://valxel-llm-gateway.valxel:8080")  # the serving one
    monkeypatch.setenv("VALXEL_LLM_GATEWAY_API_KEY", "k-serving")
    monkeypatch.setenv("DATABASE_URL", "postgresql://copy")
    monkeypatch.setenv("VALXEL_ROOT", "/app")
    env = R._eval_env()
    assert env["VALXEL_LLM_GATEWAY_URL"].startswith("http://valxel-llm-gateway-eval")
    assert env["VALXEL_LLM_GATEWAY_API_KEY"] == "k-eval" and "k-serving" not in env.values()
    assert "DATABASE_URL" not in env and "REHEARSAL_EVAL_GATEWAY_KEY" not in env
    assert env["VALXEL_ROOT"] == "/app" and env["VALXEL_DELIVERY"] == "stub"


def test_the_corpus_is_replayed_by_both_images_and_judged(work, monkeypatch):
    """The corpus steps in process, offline (stub models): the candidate picks, each image replays,
    the report carries the verdict and the PR's markdown."""
    monkeypatch.setenv("VALXEL_MODE", "stub")
    R.eval_cases("corpus")
    cases = [json.loads(line) for line in (work / "eval-cases.jsonl").read_text().splitlines()]
    assert any(c["id"].startswith("corpus-farm") for c in cases)
    assert any(c["phase"] == "injection" for c in cases)  # the injection suite rides along
    R.eval_run("candidate")
    R.eval_run("current")
    R.record("evals-candidate", True, time.time(), source="corpus", changed=["config:models.yaml"])
    got = R.report()["evals"]
    here = [c for c in cases if c["phase"] not in evals.CODE_PHASES]  # coder and reviewer run in a sandbox
    assert got["source"] == "corpus" and got["cases"] == len(here)
    assert got["state"] in ("passed", "below_bar") and "**Evals:" in got["markdown"]
    assert got["comparison"]["cases"] == len(here)


def test_below_a_floor_or_a_drop_from_the_running_release_is_below_the_bar():
    bar = {"pass_rate": 0.8, "must_met_rate": 0.85, "max_drop": 0.05}
    good = {"results": [_result(f"c{i}") for i in range(10)]}
    assert E.judge(good, good, bar)["state"] == "passed"
    weak = {"results": [_result(f"c{i}", passed=i < 7) for i in range(10)]}
    v = E.judge(None, weak, bar)
    assert v["state"] == "below_bar" and v["below"] == ["pass rate 70%, under the bar of 80%"]
    slipped = {"results": [_result(f"c{i}", passed=i != 0) for i in range(10)]}  # 90%: over the floor
    v = E.judge(good, slipped, bar)
    assert v["state"] == "below_bar" and any("fell from 100% to 90%" in b for b in v["below"])
    assert "| pass rate | 90% | 80% | 100% |" in v["markdown"]


def test_cases_the_running_image_couldnt_score_count_for_the_floors_only():
    bar = {"pass_rate": 0.5, "max_drop": 0.05}
    cand = {"results": [_result("a"), _result("b", phase="inception_roadmap", passed=False)]}
    cur = {"results": [_result("a"), _result("b", phase="inception_roadmap", passed=False, error="unknown phase")]}
    v = E.judge(cur, cand, bar)
    assert v["state"] == "passed" and v["cases"] == 2 and v["comparison"]["cases"] == 1
    assert E.judge(None, {"results": []}, bar)["state"] == "no_cases"


def test_the_committed_corpus_is_sample_products_only():
    from pathlib import Path

    cases = E.corpus(Path(__file__).resolve().parents[1])
    assert cases and all(c.product_id in ("FARM", "SHOP", "DNT") for c in cases)
    org = {c.id: c.ctx["vision"]["org"] if "vision" in c.ctx else c.ctx["component"]
           for c in cases if not c.ctx.get("sandbox_task")}  # eval-sandbox's are synthetic code (test_code_evals)
    assert all(org.get(c.id, "acme-").startswith("acme-") and c.data_class == "general" for c in cases)
    assert {c.phase for c in cases} >= {"triage"}  # synthetic incidents too (staging and weekly drift)
    from valxel_sdlc.ops.incident import PRODUCT_CAUSES

    kinds = {c.label["kind"] for c in cases if c.phase == "triage"}  # one of each kind of failure that happens
    assert kinds <= set(PRODUCT_CAUSES) and kinds >= {"deploy", "feature_flag", "dependency", "capacity", "cost"}
