"""ADR 0018 (T-208): the tool asks, the grader does it beside the tool, the tool acts on the result."""

from __future__ import annotations

import hashlib
import hmac
import json

from fastapi.testclient import TestClient
from test_api import SECRET, sign_in

from valxel_sdlc import evals, safe_mode
from valxel_sdlc.api.app import create_app
from valxel_sdlc.eval_case import EvalCase
from valxel_sdlc.grader import feed, governance, production, requests
from valxel_sdlc.web.auth import AuthConfig

KEY = "ab" * 32
AUTH = {"Authorization": "Bearer " + feed.token(bytes.fromhex(KEY))}


def _client(engine):
    return TestClient(create_app(engine, auth=AuthConfig(mode="dev", secret=SECRET), web_dist=None))


def test_a_safe_mode_replay_is_queued_for_the_grader_and_its_result_is_a_check(engine, monkeypatch):
    monkeypatch.setenv("VALXEL_GRADER_KEY", KEY)
    monkeypatch.setenv("VALXEL_EVAL_APPROVERS", "maya")
    safe_mode.enter(engine.cluster, ["FARM"], [{"source": "drift", "phase": "spec"}])
    with _client(engine) as c:
        sign_in(c, "maya")
        r = c.post("/api/safe-mode/FARM/replay", json={"note": "", "phases": ["spec"]}).json()
        assert r["started"] and r["request"]
        assert c.get("/internal/grader/requests").status_code == 401
        [req] = c.get("/internal/grader/requests", headers=AUTH).json()["requests"]
        assert req["kind"] == "safe_mode" and req["phases"] == ["spec"]
        took = c.post("/internal/grader/results", json={"id": req["id"], "result": {"normal": True, "says": "Back"}},
                      headers=AUTH).json()
        assert took["taken"] and c.get("/internal/grader/requests", headers=AUTH).json()["requests"] == []
        again = c.post("/internal/grader/results", json={"id": req["id"], "result": {}}, headers=AUTH)
        assert not again.json()["taken"]
    checks = safe_mode.get(engine.cluster, "FARM").get("checks") or []
    assert checks and checks[-1]["normal"] is True and checks[-1]["source"] == "replay"


def test_a_governance_pull_request_gets_a_status_from_the_graders_result(engine, monkeypatch):
    monkeypatch.setenv("VALXEL_GRADER_KEY", KEY)
    gh = engine.services.github
    gov = engine.services.settings.registry["FARM"].governance.full_name
    event = {"action": "opened", "repository": {"full_name": gov},
             "pull_request": {"number": 7, "head": {"sha": "h" * 40, "ref": "x"}, "base": {"sha": "b" * 40}}}
    monkeypatch.setenv("VALXEL_GITHUB_WEBHOOK_SECRET", "s3cret")
    body = json.dumps(event).encode()
    sig = "sha256=" + hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()
    with _client(engine) as c:
        r = c.post("/api/webhooks/github", content=body, headers={"x-hub-signature-256": sig,
                                                                 "x-github-event": "pull_request"})
        assert r.status_code == 202
        pending = [s for s in gh.statuses if s.get("context") == requests.STATUS]
        assert pending and pending[-1]["state"] == "pending"
        [req] = c.get("/internal/grader/requests", headers=AUTH).json()["requests"]
        c.post("/internal/grader/results", json={"id": req["id"], "result": {"state": "below_bar", "says": "spec: "
                                                                               "pass_rate 90% -> 60%"}}, headers=AUTH)
    statuses = [s for s in gh.statuses if s.get("context") == requests.STATUS]
    assert statuses and statuses[-1]["state"] == "failure" and statuses[-1]["sha"] == "h" * 40


def _case(i: int, feature: str) -> EvalCase:
    return EvalCase(id=f"case-{i}", product_id="FARM", feature_id=feature, phase="spec", data_class="general",
                    at=f"2026-12-01T00:{i:02d}:00", config_version="", output="x", status="passed",
                    ctx={"governance": {"product": {"sha": "old"}}}, label={"decision": "approve"})


def test_a_lesson_is_never_judged_on_the_cases_it_came_from():
    store = evals.InMemoryEvalStore()
    for i in range(60):
        store.capture(_case(i, f"FARM-FEAT-{i}"))
    from types import SimpleNamespace

    svc = SimpleNamespace(evals=store, settings=None)
    seen: list[list[str]] = []

    def run(cases):
        seen.append([c.ctx["governance"]["product"]["sha"] for c in cases])
        sha = cases[0].ctx["governance"]["product"]["sha"]
        return {"results": [{"phase": "spec", "case_id": c.id, "passed": sha == "base" or i % 2 == 0, "must_met": 1.0}
                            for i, c in enumerate(cases)]}

    locked = [c for c in store.cases(product_id="FARM", stable=True) if evals.locked(c.id)]
    source = locked[0].feature_id
    got = governance.check(svc, {"product_id": "FARM", "base": "base", "head": "head"}, run=run,
                           sources=lambda s, r: [source], bar={"max_drop": 0.05})
    assert set(seen[0]) == {"base"} and set(seen[1]) == {"head"} and len(seen[0]) == len(locked) - 1
    assert got["state"] == "below_bar" and "pass_rate" in got["says"]


def test_the_grader_does_what_the_tool_asks_and_keeps_drift_running(tmp_path):
    from types import SimpleNamespace

    store = production.DirStore(tmp_path)
    posted, drifted = [], []
    reqs = [{"id": "r1", "kind": "safe_mode", "product_id": "FARM", "phases": ["spec"]},
            {"id": "r2", "kind": "governance", "product_id": "FARM", "base": "b", "head": "h"}]
    services = SimpleNamespace(evals=None)
    from dataclasses import dataclass

    @dataclass
    class Svc:
        evals: object = None

    n = production.do_requests("http://tool", b"k", store, Svc(),
                               get=lambda b, k: reqs, post=lambda b, i, r, k: posted.append((i, r)),
                               replay=lambda s, notes, pid, phases: {"normal": True, "says": "fine"},
                               governance=lambda s, r: {"state": "passed", "says": "ok"},
                               drift_run=lambda s, notes: drifted.append(1))
    assert n == 2 and posted == [("r1", {"normal": True, "says": "fine"}), ("r2", {"state": "passed", "says": "ok"})]
    assert drifted == [1] and services.evals is None
