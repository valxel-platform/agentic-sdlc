"""Synthetic checks (T-190): each product's BFF probed from outside; three failures in a row open an
incident, the next success resolves it."""

import http.server
import shutil
import threading
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from valxel_sdlc.config import load_settings
from valxel_sdlc.engine import FeatureEngine
from valxel_sdlc.ops import synthetic
from valxel_sdlc.services import build_services

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "governance"
PRODUCT = "acme-farm/farm-governance/product.yaml"


@pytest.fixture
def engine(tmp_path):
    root = tmp_path / "governance"
    shutil.copytree(EXAMPLES, root)
    p = root / PRODUCT
    p.write_text(p.read_text().replace("- name: acme-farm/farm-mobile\n  role: consumer",
                                       "- name: acme-farm/farm-mobile\n  role: consumer\n"
                                       "- name: acme-farm/farm-bff\n  role: bff"))
    s = load_settings(mode="stub", database_url="", artifact_dir=tmp_path / "artifacts",
                      governance_source="local", governance_root=root)
    e = FeatureEngine(build_services(s), InMemorySaver())
    e.deployed = {"state": "ready", "url": "https://farm.example.com"}
    e.asked = []

    def deployment(**kw):
        e.asked.append(kw)
        return e.deployed

    e.services.openchoreo.deployment = deployment
    return e


def test_it_probes_each_production_bff(engine):
    seen = []
    assert synthetic.run(engine, probe=lambda url: seen.append(url) or "") == {"probed": 1, "incidents": []}
    assert seen == ["https://farm.example.com"]
    assert engine.asked == [{"component": "farm-bff", "env": "production", "project": "farm", "namespace": None}]


def test_three_failures_in_a_row_open_an_incident_and_a_success_resolves_it(engine):
    down = lambda url: "unreachable (ConnectionRefusedError)"  # noqa: E731
    assert synthetic.run(engine, probe=down)["incidents"] == []
    assert synthetic.run(engine, probe=down)["incidents"] == []
    [iid] = synthetic.run(engine, probe=down)["incidents"]
    [sig] = engine.services.signals.for_incident(iid)
    assert (sig["source"], sig["severity"], sig["status"]) == ("synthetic", "sev1", "firing")
    assert "ConnectionRefusedError" in sig["detail"] and sig["fingerprint"] == "synthetic:FARM:farm-bff"
    assert synthetic.run(engine, probe=down)["incidents"] == []  # still down: no second signal
    assert synthetic.run(engine, probe=lambda url: "")["incidents"] == [iid]
    assert [s["status"] for s in engine.services.signals.for_incident(iid)] == ["firing", "resolved"]
    assert engine.cluster.get(synthetic.NOTE) == {}


def test_a_success_between_failures_starts_the_count_again(engine):
    down = lambda url: "HTTP 503"  # noqa: E731
    for probe in (down, down, lambda url: "", down, down):
        assert synthetic.run(engine, probe=probe)["incidents"] == []


@pytest.mark.parametrize("deployed", [{"state": "absent"}, {"state": "progressing", "url": "https://x"},
                                      {"state": "ready", "url": ""}, {"state": "ready", "url": "http://farm"}])
def test_a_bff_not_live_or_without_an_https_address_isnt_probed(engine, deployed):
    engine.deployed = deployed
    assert synthetic.run(engine, probe=lambda url: pytest.fail("probed"))["probed"] == 0


class _Handler(http.server.BaseHTTPRequestHandler):
    status = 200

    def do_GET(self):
        self.send_response(type(self).status)
        if 300 <= type(self).status < 400:
            self.send_header("Location", "http://169.254.169.254/")
        self.end_headers()

    def log_message(self, *a):
        pass


@pytest.mark.parametrize(("status", "why"), [(200, ""), (302, ""), (401, ""), (404, ""), (500, "HTTP 500"),
                                             (503, "HTTP 503")])
def test_an_answer_below_500_is_up_and_redirects_arent_followed(status, why):
    _Handler.status = status
    server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        assert synthetic.probe(f"http://127.0.0.1:{server.server_port}/") == why
    finally:
        server.shutdown()


def test_nothing_listening_is_a_failure():
    assert synthetic.probe("http://127.0.0.1:9/").startswith("unreachable")
