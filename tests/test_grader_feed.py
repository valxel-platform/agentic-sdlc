"""ADR 0018 (T-202, T-206): the grader reads what the tool wrote, after the fact, and catches up."""

from __future__ import annotations

from fastapi.testclient import TestClient
from test_api import SECRET, sign_in

from valxel_sdlc import evals
from valxel_sdlc.api.app import create_app
from valxel_sdlc.eval_case import EvalCase
from valxel_sdlc.grader import feed, production
from valxel_sdlc.web.auth import AuthConfig

KEY = "ab" * 32


def _case(i: int, status: str = "passed", items: list | None = None) -> EvalCase:
    return EvalCase(id=f"c{i}", product_id="FARM", feature_id=f"F{i}", phase="spec", data_class="general",
                    at=f"2026-12-0{1 + i % 9}T00:00:00", config_version="", ctx={}, output="x", status=status,
                    critic={"items": items or []})


def test_labels_come_through_the_feed_again_in_order():
    store = evals.InMemoryEvalStore()
    store.capture(_case(1))
    store.capture(_case(2))
    first, cur = store.since(0)
    assert [c.id for c in first] == ["c1", "c2"]
    store.label("F1", "spec", {"decision": "revise"})
    again, cur2 = store.since(cur)
    assert [c.id for c in again] == ["c1"] and again[0].label["decision"] == "revise" and cur2 > cur
    assert store.since(cur2) == ([], cur2)


def test_the_route_answers_only_the_graders_bearer(engine, monkeypatch):
    app = create_app(engine, auth=AuthConfig(mode="dev", secret=SECRET), web_dist=None)
    with TestClient(app) as c:
        monkeypatch.delenv("VALXEL_GRADER_KEY", raising=False)
        assert c.get(feed.PATH).status_code == 404  # no key, no route
        monkeypatch.setenv("VALXEL_GRADER_KEY", KEY)
        assert c.get(feed.PATH).status_code == 401
        wrong = feed.token(bytes.fromhex("cd" * 32))
        assert c.get(feed.PATH, headers={"Authorization": "Bearer " + wrong}).status_code == 401
        engine.services.evals.capture(_case(7))
        r = c.get(feed.PATH, headers={"Authorization": "Bearer " + feed.token(bytes.fromhex(KEY))})
        assert r.status_code == 200 and [x["id"] for x in r.json()["cases"]] == ["c7"]


def test_the_production_grader_counts_overturns_and_invented_reasons_and_catches_up(tmp_path):
    store = evals.InMemoryEvalStore()
    k = bytes.fromhex(KEY)

    def fetch(base, after, key):
        assert key == k
        return feed.page(store, after, limit=2)  # small pages: the loop reads them all

    sent: list[str] = []

    def send(base, proposals, key):
        sent.extend(p["case_id"] for p in proposals)
        return [p["case_id"] for p in proposals]

    store.capture(_case(1, items=[{"id": "a", "located": "nowhere"}]))
    store.capture(_case(2))
    store.capture(_case(3, status="escalated"))
    state = production.DirStore(tmp_path)
    out = production.run_once("http://tool", k, state, fetch=fetch, send=send, send_floors=lambda *a: None)
    assert out["metrics"]["FARM/spec"]["cases"] == 3 and out["metrics"]["FARM/spec"]["invented_location"] == 1
    assert out["metrics"]["FARM/spec"]["escalation_rate"] == round(1 / 3, 4)
    store.label("F2", "spec", {"decision": "revise"})  # the critic passed it; people sent it back
    store.label("F3", "spec", {"decision": "approve"})  # the critic escalated it; people approved it
    # from its cursor: only the labels
    out = production.run_once("http://tool", k, state, fetch=fetch, send=send, send_floors=lambda *a: None)
    m = out["metrics"]["FARM/spec"]
    assert m["cases"] == 3 and m["labelled"] == 2 and m["critic_false_pass"] == 1 and m["critic_false_fail"] == 1
    assert m["first_time_rate"] == 0.5 and out["proposals"] == 3
    assert sorted(sent) == ["c1", "c2", "c3"]  # each flagged once, however often it's read
    fresh = production.DirStore(tmp_path / "again")  # a new grader with no state reads it all and agrees
    again = production.run_once("http://tool", k, fresh, fetch=fetch, send=send, send_floors=lambda *a: None)
    assert again["metrics"] == out["metrics"]


def test_flagged_cases_wait_for_an_owner_who_accepts_relabels_or_rejects(engine, monkeypatch):
    monkeypatch.setenv("VALXEL_GRADER_KEY", KEY)
    monkeypatch.setenv("VALXEL_EVAL_APPROVERS", "dev")
    store = engine.services.evals
    for i in (1, 2, 3):
        store.capture(_case(i))
    store.label("F1", "spec", {"decision": "approve"})
    auth = {"Authorization": "Bearer " + feed.token(bytes.fromhex(KEY))}
    with TestClient(create_app(engine, auth=AuthConfig(mode="dev", secret=SECRET), web_dist=None)) as c:
        props = {"proposals": [{"case_id": f"c{i}", "why": ["critic_false_pass"], "cause": "grader"}
                               for i in (1, 2, 3, 9)]}
        assert c.post("/internal/grader/proposals", json=props).status_code == 401
        assert c.post("/internal/grader/proposals", json=props, headers=auth).json()["flagged"] == ["c1", "c2", "c3"]
        sign_in(c, "dev")
        listed = c.get("/api/evals/proposals").json()
        assert [p["id"] for p in listed] == ["c1", "c2", "c3"] and {p["cause"] for p in listed} == {"grader"}
        assert c.post("/api/evals/proposals/c2", json={"decision": "reject"}).status_code == 422  # say why
        rejected = c.post("/api/evals/proposals/c2", json={"decision": "reject", "reason": "a flaky stub"})
        assert rejected.status_code == 200
        r = c.post("/api/evals/proposals/c3", json={"decision": "relabel", "label_decision": "revise",
                                                    "reason": "the critic was right"}).json()
        assert r["label"]["decision"] == "revise" and r["curation"]["by"] == "dev"
        assert r["curation"]["cause"] == "grader"  # the grader's guess stands unless the person says otherwise
        assert c.post("/api/evals/proposals/c1", json={"decision": "accept", "cause": "luck"}).status_code == 422
        r = c.post("/api/evals/proposals/c1", json={"decision": "accept", "cause": "prompt"}).json()
        assert r["curation"]["cause"] == "prompt"
        assert c.get("/api/evals/proposals").json() == []
        assert c.post("/internal/grader/proposals", json=props, headers=auth).json()["flagged"] == []  # ruled on
    picked = {x.id for x in store.cases(phases=("spec",))}
    assert "c2" not in picked and {"c1", "c3"} <= picked  # the rejected case isn't replayed
    monkeypatch.setenv("VALXEL_EVAL_APPROVERS", "someone-else")
    with TestClient(create_app(engine, auth=AuthConfig(mode="dev", secret=SECRET), web_dist=None)) as c:
        sign_in(c, "dev")
        assert c.get("/api/evals/proposals").status_code == 403
