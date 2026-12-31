"""The live evals (.github/workflows/live-evals.yml): who can reach a model with it, and what it runs."""

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[1]
TEXT = (ROOT / ".github/workflows/live-evals.yml").read_text()
FLOW = yaml.safe_load(TEXT)
[JOB] = FLOW["jobs"].values()


spec = importlib.util.spec_from_file_location("live_evals", ROOT / "scripts/live_evals.py")
live_evals = importlib.util.module_from_spec(spec)
spec.loader.exec_module(live_evals)
IDS = [(c.id, c.phase) for c in live_evals.release_evals.corpus(ROOT) if c.phase in live_evals.PHASES]


def rows(ids=IDS, **more):
    good = {"error": None, "passed": True, "findings": 0, "must_met": 1.0, "critic_agrees": True, "pairwise": None,
            "wrong_action": False, "cost_usd": 0.1, "duration_s": 1.0, "trace_ids": [], "data_class": "general"}
    return [{"case_id": i, "phase": p, **good, **more} for i, p in ids]


@pytest.mark.parametrize("current, candidate, code", [
    (rows(), rows(), 0), ([], rows(), 1), (rows(error="no sign-in", passed=False), rows(), 1),
    (rows(), rows(IDS[1:]), 1),
    (rows(), rows() + rows(IDS[:1]), 1), (rows(IDS[1:]), rows(), 1), (rows(), rows(passed=False), 1)])
def test_only_two_whole_runs_can_pass(monkeypatch, tmp_path, capsys, current, candidate, code):
    got = iter([current, candidate])
    monkeypatch.setattr(live_evals.evals, "run", lambda *a, **k: {"results": (r := next(got)), "summary":
                                                                  live_evals.evals.summarize(r)})
    monkeypatch.setattr(sys, "argv", ["x", "--mode", "stub", "--candidate", str(ROOT / "sdlc-config/config"),
                                      "--out", str(tmp_path / "r.json")])
    assert live_evals.main() == code
    said = capsys.readouterr().out
    assert ("At or above the bar" in said) is (code == 0) and ("Below the bar" in said) is (code == 1)
    assert (json.loads((tmp_path / "r.json").read_text())["verdict"]["state"] == "passed") is (code == 0)


def test_only_main_after_a_person_agrees_gets_a_token():
    assert list(FLOW[True]) == ["workflow_dispatch"]  # YAML reads `on` as true
    assert JOB["environment"] == "live-evals" and "github.ref == 'refs/heads/main'" in JOB["if"]
    assert FLOW["permissions"] == {} and JOB["permissions"] == {"contents": "read", "id-token": "write"}
    assert "secrets." not in TEXT and "API_KEY" not in TEXT  # no stored key
    assert "inputs.config_sha" in FLOW["run-name"]  # what the person agrees to


def test_what_was_typed_is_never_run_and_picks_only_the_config():
    assert not any("inputs." in str(s.get("run")) for s in JOB["steps"])
    code, candidate = [s["with"] for s in JOB["steps"] if "checkout" in str(s.get("uses"))]
    assert "ref" not in code and "repository" not in code
    assert "^[0-9a-f]{40}$" in JOB["steps"][0]["run"]  # one commit, before anything is fetched
    assert candidate["ref"] == "${{ inputs.config_sha }}" and '= "$CONFIG_SHA"' in JOB["steps"][3]["run"]
    assert candidate["repository"] == "valxel-platform/sdlc-config" and candidate["path"] == ".candidate"
    assert not code["persist-credentials"] and not candidate["persist-credentials"]
    assert all(re.search(r"@[0-9a-f]{40}$", s["uses"]) for s in JOB["steps"] if "uses" in s)


@pytest.mark.parametrize("budget, missing", [("10", False), ("0", True)])
def test_the_candidate_is_compared_with_the_config_in_use_and_not_run_is_not_passed(tmp_path, budget, missing):
    out = tmp_path / "r.json"
    got = subprocess.run([sys.executable, "scripts/live_evals.py", "--mode", "stub", "--budget", budget, "--candidate",
                          "sdlc-config/config", "--out", str(out)], cwd=ROOT, capture_output=True, text=True,
                         check=False)
    r = json.loads(out.read_text())
    assert got.returncode == 1  # the stand-in model can't write a brief that passes
    assert ("didn't finish 9 of 9 cases" in got.stdout) is missing
    if not missing:
        phases = [x["phase"] for x in r["candidate"]["results"]]
        assert phases.count("inception_brief") == 3 and phases.count("triage") == 6
        assert [x["case_id"] for x in r["current"]["results"]] == [x["case_id"] for x in r["candidate"]["results"]]
