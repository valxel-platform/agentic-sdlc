"""ADR 0013: products emit goal events, dataset counts and flag cohorts under product names
(`product.*` log markers, `<component>_*` metrics). The platform reads only those; a `valxel.*` line
or `valxel_*` series from a product is not evidence."""

from __future__ import annotations

from types import SimpleNamespace

from valxel_sdlc import reconcile
from valxel_sdlc.ops import cohorts
from valxel_sdlc.ops import observability as obs
from valxel_sdlc.outcomes import instrumentation
from valxel_sdlc.standard_files.conformance import GOAL_EVENTS


class Logs:
    def __init__(self, rows):
        self.rows, self.phrases = rows, []

    def entries(self, **kw):
        self.phrases.append(kw["phrase"])
        return self.rows


def _services(logs):
    snap = SimpleNamespace(product=SimpleNamespace(runtime={"namespace": "emr", "openchoreo_project": "emr"}))
    return SimpleNamespace(cohort_logs=logs, snapshot=lambda pid: snap)


STATE = {"product_id": "EMR", "events": [{"node": "deploy_staging", "at": "2026-12-28T10:00:00+00:00"}]}


def test_g6_counts_product_events_and_ignores_the_old_marker():
    logs = Logs([("emr-api", 'product.events {"checkin_completed": 2}'),
                 ("emr-old", 'valxel.events {"checkin_completed": 3}')])
    check = instrumentation.staging_check(_services(logs), STATE, [{"event": "checkin_completed"}], "staging")
    assert check["fired"] == {"checkin_completed": 2}
    assert logs.phrases == ["product.events"]
    assert instrumentation.line({"a": 1}).startswith("product.events ")


def test_reconciliation_and_cohorts_read_only_product_markers():
    rows = [("emr-notes-api", 'product.datasets {"emr.notes": {"published": 4}}'),
            ("emr-notes-worker", 'valxel.datasets {"emr.notes": {"applied": 4}}')]
    assert reconcile.parse(rows) == {"emr-notes-api": {"emr.notes": {"published": 4}}}
    assert reconcile.MARKER == "product.datasets" and reconcile.TRANSFORMS == "product.transform.run"
    assert cohorts.MARKER == "product.flag_cohorts"
    assert cohorts._record('valxel.flag_cohorts {"flag": "x"}') is None


def test_the_dashboard_reads_the_components_own_names_only():
    tpl = {"version": 1, "panels": ["product-events", "dataset-events"]}
    plan = {"components": {"acme/emr-new-api": {"template": "t", "version": 1, "availability_pct": 99.5}}}
    exprs = [t["expr"] for p in obs.dashboard("EMR", plan, {"templates": {"t": tpl}})["panels"]
             for t in p.get("targets", [])]
    assert any("increase(emr_new_api_events_total{component=" in e for e in exprs)
    assert any("rate(emr_new_api_dataset_events_total{component=" in e for e in exprs)
    assert not any("valxel_" in e or "reporting_dataset" in e for e in exprs)


def test_conformance_needs_the_components_goal_event_counter():
    assert GOAL_EVENTS.search('emr_new_api_events_total{event="checkin_completed"} 1\n')
    assert not GOAL_EVENTS.search('valxel_events_total{event="checkin_completed"} 1\n')
    assert not GOAL_EVENTS.search("# TYPE valxel_events_total counter\n")
    assert not GOAL_EVENTS.search('worker_events_total{outcome="applied"} 3\n')  # not a goal event
