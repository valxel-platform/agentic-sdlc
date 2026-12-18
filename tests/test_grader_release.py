"""ADR 0018 (T-204, T-213): the release evals drive the installed candidate and compare stored scores."""

from __future__ import annotations

import json

from valxel_sdlc import rehearsal
from valxel_sdlc.cloud.fakes import MemoryReports
from valxel_sdlc.grader import release

CASES = [{"id": f"case-{i}", "product_id": "FARM", "phase": "spec", "ctx": {}, "label": {"decision": "approve"},
          "output": "# Spec\n## Errors\nSay so.\n"} for i in range(6)]


def _candidate(good: bool):
    made: list[dict] = []

    def run_case(url, case, k):
        fid = f"FARM-FEAT-{len(made) + 1}"
        made.append({"feature_id": fid, "case": case})
        return {"case_id": case["id"], "feature_id": fid, "status": "done"}

    def fetch(url, after, k):
        if after:
            return {"cases": [], "cursor": after}
        n = len(made)
        cases = [{"id": f"x{i}", "feature_id": m["feature_id"], "phase": "spec",
                  "status": "passed" if good or i % 2 else "escalated",
                  "critic": {"items": [{"id": "errors", "met": True, "must": True}]}} for i, m in enumerate(made)]
        return {"cases": cases, "cursor": n}

    return {"run_case": run_case, "fetch": fetch}


def test_the_first_release_is_graded_and_its_scores_kept_for_the_next():
    store = MemoryReports()
    v = release.run("http://candidate", CASES, b"k", store, current_key="", candidate_key="r1", bar={},
                    trials=3, **_candidate(good=True))
    assert v["state"] == "passed" and v["cases"] == 6 and "no stored scores" in v["markdown"]
    assert json.loads(store.get("evals/scores/r1.json"))["spec"]["pass_rate"]["n"] == 18  # 6 cases, 3 trials


def test_a_worse_candidate_is_below_the_bar_against_the_running_releases_stored_scores():
    store = MemoryReports()
    release.run("http://candidate", CASES * 4, b"k", store, current_key="", candidate_key="r1", bar={},
                trials=3, **_candidate(good=True))
    v = release.run("http://candidate", CASES * 4, b"k", store, current_key="r1", candidate_key="r2",
                    bar={"max_drop": 0.05}, trials=3, **_candidate(good=False))
    assert v["state"] == "below_bar" and any("pass_rate 100% -> 50%" in b for b in v["below"])


def test_a_run_the_candidate_never_captured_counts_as_failed():
    store = MemoryReports()
    cand = _candidate(good=True)
    v = release.run("http://candidate", CASES[:1], b"k", store, current_key="", candidate_key="r1", bar={},
                    trials=1, fetch=cand["fetch"],
                    run_case=lambda u, c, k: {"case_id": c["id"], "feature_id": "lost", "status": "timed_out"})
    assert v["scores"]["spec"]["pass_rate"]["rate"] == 0.0


def test_a_release_is_named_by_its_images_not_its_comments():
    a = "data:\n  sdlc_tool_image: ghcr.io/x@sha256:1\n"
    assert rehearsal.release_id(a) == rehearsal.release_id("# hi\n" + a) != rehearsal.release_id(a.replace("1", "2"))


def test_the_grade_step_drives_the_corpus_through_an_in_process_candidate(tmp_path, monkeypatch):
    """The whole release job's grading, in stub mode: no deployed install, no secret, nothing delivered."""
    monkeypatch.setattr(rehearsal, "WORK", tmp_path / "work")
    monkeypatch.setattr(rehearsal, "FILES", tmp_path / "files")
    (tmp_path / "work").mkdir()
    (tmp_path / "files").mkdir()
    (tmp_path / "files" / "candidate.yaml").write_text("data:\n  sdlc_tool_image: x@sha256:2\n")
    (tmp_path / "work" / "evals.json").write_text(json.dumps({"bar": {}, "trials": 1}))
    env = {"REHEARSAL_EVAL_GATEWAY_URL": "http://gw", "REHEARSAL_EVAL_GATEWAY_KEY": "k", "VALXEL_MODE": "stub",
           "REHEARSAL_BUCKET": ""}
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    for k in ("VALXEL_EVAL_INSTALL", "VALXEL_DELIVERY", "VALXEL_GRADER_KEY", "VALXEL_LLM_GATEWAY_URL",
              "VALXEL_LLM_GATEWAY_API_KEY", "VALXEL_AUTH", "VALXEL_SESSION_SECRET", "VALXEL_AUDIT_SINK",
              "VALXEL_AUDIT_KAFKA_BOOTSTRAP", "VALXEL_AUDIT_ANCHOR_BUCKET", "VALXEL_STRICT"):
        monkeypatch.setenv(k, "")  # recorded, so what the step sets or removes is put back after
        monkeypatch.delenv(k)
    monkeypatch.setattr(release.driver, "run_case",
                        lambda url, case, k, **kw: _drive_once(url, case, k, **kw))
    assert rehearsal.grade_step("corpus") == 0
    v = json.loads((tmp_path / "work" / "eval-graded.json").read_text())
    assert v["cases"] >= 5 and set(v["scores"]) >= {"discovery", "inception_brief"}  # and the injection suites
    assert (tmp_path / "work" / "evals" / "scores").exists()  # kept for the next release
    steps = (tmp_path / "work" / "steps.jsonl").read_text().splitlines()
    report = rehearsal.evals_report([json.loads(x) for x in steps])
    assert report["source"] == "black box" and report["state"] in ("passed", "below_bar")


_real_run_case = release.driver.run_case


def _drive_once(url, case, k, **kw):
    return _real_run_case(url, case, k, wait_s=0.05, max_polls=400, sleep=__import__("time").sleep, **kw)


def test_drift_grades_the_running_release_every_week_and_refreshes_its_scores(tmp_path, monkeypatch):
    test_the_grade_step_drives_the_corpus_through_an_in_process_candidate(tmp_path, monkeypatch)
    same = (tmp_path / "files" / "candidate.yaml").read_text()
    (tmp_path / "files" / "current.yaml").write_text(same)  # nothing changed: drift runs anyway
    (tmp_path / "work" / "eval-graded.json").unlink()
    code = rehearsal.grade_step("drift")
    v = json.loads((tmp_path / "work" / "eval-graded.json").read_text())
    rid = rehearsal.release_id(same)
    assert (tmp_path / "work" / "rehearsals" / "drift" / "scores" / f"{rid}.json").exists()
    assert code == (1 if v["state"] == "below_bar" else 0)  # a drop fails the job


def test_a_drift_drop_prints_the_event_line_the_alarm_watches(tmp_path, monkeypatch, capsys):
    test_the_grade_step_drives_the_corpus_through_an_in_process_candidate(tmp_path, monkeypatch)
    same = (tmp_path / "files" / "candidate.yaml").read_text()
    (tmp_path / "files" / "current.yaml").write_text(same)
    monkeypatch.setattr(release, "run", lambda *a, **kw: {"cases": 1, "state": "below_bar", "markdown": "dropped"})
    capsys.readouterr()
    assert rehearsal.grade_step("drift") == 1
    assert f"event=eval-drift-below-bar release={rehearsal.release_id(same)}" in capsys.readouterr().out


CODE = [{"id": f"corpus-sandbox:{p}:dry-streak", "product_id": "FARM", "feature_id": "SANDBOX-dry-streak:T1",
         "phase": p, "data_class": "general", "at": "2026-12-17T00:00:00Z", "config_version": "corpus",
         "status": "passed", "ctx": {"sandbox_task": "dry-streak"}, "label": {"decision": "merged"}, "output": ""}
        for p in ("coder", "reviewer")]


def test_coder_and_reviewer_cases_go_to_the_eval_sandbox_or_the_verdict_says_they_werent_run():
    sent = []

    def sandbox(cases):
        sent.extend(c.id for c in cases)
        return {"results": [{"case_id": c.id, "phase": c.phase, "passed": True, "weakened": False} for c in cases]}

    replays = []
    v = release.run("http://candidate", CASES + CODE, b"k", MemoryReports(), current_key="", candidate_key="r1",
                    bar={}, trials=1, replay=lambda cs: replays.extend(cs) or {"results": []}, sandbox=sandbox,
                    **_candidate(good=True))
    assert sent == [c["id"] for c in CODE] and not replays  # never replayed in this process
    assert {"coder", "reviewer"} <= set(v["scores"]) and "unrun" not in v

    v = release.run("http://candidate", CASES + CODE, b"k", MemoryReports(), current_key="", candidate_key="r1",
                    bar={}, trials=1, **_candidate(good=True))
    assert v["unrun"]["cases"] == 2 and "Not tested: the coder's and reviewer's 2 cases" in v["markdown"]


def test_the_grade_step_uses_an_eval_sandbox_only_where_the_job_has_the_pool(monkeypatch):
    monkeypatch.delenv("VALXEL_SESSION_POOL", raising=False)
    assert rehearsal._eval_sandbox(object(), 5.0) is None
    monkeypatch.setenv("VALXEL_SESSION_POOL", "agent-session")  # never the serving sessions' pool
    assert rehearsal._eval_sandbox(object(), 5.0) is None
    monkeypatch.setenv("VALXEL_SESSION_POOL", "eval-session")
    seen = {}

    def run(services, cases, base, cand, **kw):
        seen.update(kw, same=base == cand)
        return {"candidate": {"results": ["r"]}}

    monkeypatch.setattr("valxel_sdlc.code_eval_runner.run", run)
    svc = type("S", (), {"settings": type("T", (), {"config_dir": "/cfg"})()})()
    assert rehearsal._eval_sandbox(svc, 5.0)(["c"]) == {"results": ["r"]}
    assert seen == {"budget_usd": 5.0, "sides": ("candidate",), "same": True}
