"""The catch-up (T-196): what Grafana and GlitchTip sent while the tool couldn't receive them."""

import io
import json
import shutil
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from valxel_sdlc.config import load_settings
from valxel_sdlc.engine import FeatureEngine
from valxel_sdlc.ops import catch_up
from valxel_sdlc.ops.signals import from_alertmanager
from valxel_sdlc.services import build_services

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "governance"
T0 = 1_800_000_000.0


@pytest.fixture
def engine(tmp_path):
    root = tmp_path / "governance"
    shutil.copytree(EXAMPLES, root)
    s = load_settings(mode="stub", database_url="", artifact_dir=tmp_path / "artifacts",
                      governance_source="local", governance_root=root)
    return FeatureEngine(build_services(s), InMemorySaver())


def grafana(status="firing"):
    return {"alerts": [{"status": status, "fingerprint": "abc", "startsAt": "2026-12-11T00:00:00Z",
                        "labels": {"alertname": "ErrorBudgetBurn", "valxel_product": "FARM",
                                   "component": "farm-field-api", "severity": "warning"},
                        "annotations": {"summary": "farm-field-api is burning its error budget"}}]}


def test_a_grafana_alert_not_resent_within_its_repeat_interval_has_cleared(engine, monkeypatch):
    [sig] = from_alertmanager(grafana())
    [iid] = engine.ingest([{**sig, "seen": catch_up._iso(T0)}])
    assert catch_up.run(engine, clock=lambda: T0 + 4 * 3600)["changes"] == 0  # a resend is still due
    out = catch_up.run(engine, clock=lambda: T0 + 5 * 3600)
    assert out["grafana"] == [iid]
    assert [s["status"] for s in engine.services.signals.for_incident(iid)] == ["firing", "resolved"]


def test_a_grafana_signal_from_before_the_catch_up_is_left_alone(engine, monkeypatch):
    [sig] = from_alertmanager(grafana())
    sig.pop("seen")
    engine.ingest([sig])
    assert catch_up.run(engine, clock=lambda: T0 + 30 * 86400)["changes"] == 0


def test_after_a_gap_glitchtip_issues_first_seen_during_it_open_incidents(engine, monkeypatch):
    monkeypatch.setattr(catch_up, "api_token", lambda pid: "tok" if pid == "PAY" else "")
    issues = [{"id": "7", "title": "KeyError: 'amount'", "firstSeen": catch_up._iso(T0 + 600),
               "project": {"slug": "pay-ledger-api"}},
              {"id": "3", "title": "Old and known", "firstSeen": catch_up._iso(T0 - 86400),
               "project": {"slug": "pay-ledger-api"}}]
    asked = []

    class Opener:
        def open(self, req, timeout):
            asked.append((req.full_url, req.headers["Authorization"]))
            return io.BytesIO(json.dumps(issues).encode())

    monkeypatch.setattr("urllib.request.build_opener", lambda: Opener())
    catch_up.run(engine, clock=lambda: T0)  # alive, no gap yet: GlitchTip isn't asked
    assert asked == []
    out = catch_up.run(engine, clock=lambda: T0 + 3600)
    [(url, auth)] = asked
    assert url.startswith("https://errors.pay.example.dev/api/0/organizations/pay/issues/?") and auth == "Bearer tok"
    [iid] = out["alarms"]["incidents"]
    [sig] = engine.services.signals.for_incident(iid)
    assert sig["fingerprint"] == "glitchtip:PAY:7" and sig["labels"]["caught_up"] == "true"
