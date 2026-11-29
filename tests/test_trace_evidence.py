"""Evidence from the incident's own requests for triage (ops/trace_evidence.py)."""

import io
import json
from types import SimpleNamespace

from valxel_sdlc.integrations.openchoreo import StubOpenChoreo
from valxel_sdlc.ops import error_tracking
from valxel_sdlc.ops import trace_evidence as te

T1, T2 = "4efaaf4d1e8720b39541901950019ee5", "0af7651916cd43dd8448eb211c80319c"
IMAGE = "ghcr.io/acme/pay-api@sha256:" + "a" * 64
RUNTIME = {"openchoreo_project": "pay", "namespace": "acme", "components": {"pay-api": "pay-api"},
           "error_tracking": {"provider": "glitchtip", "url": "https://errors.acme.example"}}
SPANS = [
    {"span_id": "a1", "name": "POST /payments", "parent": "", "duration_ms": 2100.0, "status": "error",
     "message": "upstream failed"},
    {"span_id": "b2", "name": "POST /ledger/entries", "parent": "a1", "duration_ms": 2000.0, "status": "error",
     "message": "timeout after 2s"},
    {"span_id": "c3", "name": "invoke_agent refund-checker", "parent": "a1", "duration_ms": 40.0, "status": "ok"},
    {"span_id": "d4", "name": "execute_tool lookup_order", "parent": "c3", "duration_ms": 12.0, "status": "ok"},
]


def services(**kw):
    oc = StubOpenChoreo()
    oc.traces = {T1: SPANS}
    oc.span_attrs = {(T1, "b2"): {"attributes": {"http.route": "/ledger/entries", "http.response.status_code": 504,
                                                 "http.request.body": "card 4111...", "user.email": "a@b.c"},
                                  "resource": {"service.name": "ledger-api", "service.version": IMAGE}},
                     (T1, "a1"): {"resource": {"service.name": "pay-api", "service.version": IMAGE}}}
    oc.observations = {("pay-api", "production"): {"available": True, "logs": [
        f"ERROR ledger timeout trace.id={T1}", "INFO unrelated", f"WARN retry trace.id={T1}"], "metrics": {}}}

    def built(pid, version):
        return ([{"feature_id": "PAY-F-12", "title": "Batch ledger writes", "release": "PAY-R-4",
                  "deployments": [{"sha": "abc1234def5678"}]}] if version == IMAGE else [])

    return SimpleNamespace(openchoreo=oc, built_by=built, **kw)


def sig(trace_id, issue=""):
    return {"title": "Payments failing", "labels": {"trace_id": trace_id, **({"issue": issue} if issue else {})}}


def test_the_traces_most_signals_share_are_read_first():
    assert te.chosen([sig(T2), sig(T1), sig(T1)]) == [T1, T2]
    assert len(te.chosen([sig(f"{i:032x}") for i in range(1, 9)])) == te.MAX_TRACES


def test_it_finds_where_it_failed_the_change_running_and_the_requests_logs(monkeypatch):
    monkeypatch.setattr(error_tracking, "api_token", lambda pid: "")
    got = te.gather(services(), product_id="PAY", signals=[sig(T1)], component="pay-api", runtime=RUNTIME,
                    data_class="payments")
    [t] = got["traces"]
    assert t["failed_at"]["name"] == "POST /ledger/entries" and t["failed_at"]["service"] == "ledger-api"
    assert t["failed_at"]["message"] == "timeout after 2s"
    # Structural attributes only: never bodies or people's details.
    assert t["failed_at"]["attributes"] == {"http.route": "/ledger/entries", "http.response.status_code": "504"}
    assert t["agent_steps"] == ["invoke_agent refund-checker (40.0 ms, ok)", "execute_tool lookup_order (12.0 ms, ok)"]
    assert t["running"] == [IMAGE] and t["changes"][0]["feature_id"] == "PAY-F-12"
    assert t["changes"][0]["commits"] == ["abc1234def56"]
    assert t["logs"] == [f"ERROR ledger timeout trace.id={T1}", f"WARN retry trace.id={T1}"]
    lines, logs = te.brief(got)
    text = "\n".join(lines)
    assert "failed at: POST /ledger/entries in ledger-api (2000.0 ms): timeout after 2s" in text
    assert "that image came from PAY-F-12 Batch ledger writes (release PAY-R-4, commits abc1234def56)" in text
    assert "4111" not in text and "a@b.c" not in text and len(logs) == 2


def test_a_trace_it_cant_read_is_said():
    got = te.gather(services(), product_id="PAY", signals=[sig(T2)], component="", runtime=RUNTIME,
                    data_class="general")
    assert got["traces"][0] == {"trace_id": T2} and "no spans" in got["notes"][0]
    assert "(not read: " in "\n".join(te.brief(got)[0])


def test_the_errors_frames_and_its_message_only_for_general():
    event = {"entries": [{"type": "exception", "data": {"values": [{"type": "LedgerTimeout",
             "value": "timeout writing entry for patient 123",
             "stacktrace": {"frames": [{"filename": "lib/http.py", "function": "send", "lineNo": 9, "inApp": False},
                                       {"filename": "pay/ledger.py", "function": "write", "lineNo": 42, "inApp": True},
                                       {"filename": "pay/api.py", "function": "pay", "lineNo": 7, "inApp": True}]}}]}}]}

    class Opener:
        def open(self, req, timeout):
            assert req.full_url.endswith("/api/0/issues/77/events/latest/")
            return io.BytesIO(json.dumps(event).encode())

    s = sig(T1, issue="77")
    plain = error_tracking.stack(s, "https://errors.acme.example", "tok", with_message=False, opener=Opener())
    assert plain == {"issue": "77", "type": "LedgerTimeout",
                     "frames": ["pay/api.py:7 in pay", "pay/ledger.py:42 in write"]}
    full = error_tracking.stack(s, "https://errors.acme.example", "tok", with_message=True, opener=Opener())
    assert full["message"].startswith("timeout writing entry")
    assert error_tracking.stack(sig(T1), "https://x", "tok", with_message=True, opener=Opener()) == {}
