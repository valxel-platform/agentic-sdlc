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
    assert json.loads(store.get("scores/r1.json"))["spec"]["pass_rate"]["n"] == 18  # 6 cases, 3 trials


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
