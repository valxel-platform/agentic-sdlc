"""ADR 0013: the platform's readers take both generations of goal-event names while components move
to their own prefix. A mixed deployment (one component on each) counts every event once."""

from __future__ import annotations

from types import SimpleNamespace

from valxel_sdlc import reconcile
from valxel_sdlc.ops import observability as obs
from valxel_sdlc.outcomes import instrumentation
from valxel_sdlc.standard_files.conformance import GOAL_EVENTS


class Logs:
    """A source that ignores the phrase, the worst case for counting a line twice."""

    def __init__(self, rows):
        self.rows, self.phrases = rows, []

    def entries(self, **kw):
        self.phrases.append(kw["phrase"])
        return self.rows


def _services(logs):
    snap = SimpleNamespace(product=SimpleNamespace(runtime={"namespace": "emr", "openchoreo_project": "emr"}))
    return SimpleNamespace(cohort_logs=logs, snapshot=lambda pid: snap)


STATE = {"product_id": "EMR", "events": [{"node": "deploy_staging", "at": "2026-12-28T10:00:00+00:00"}]}


def test_g6_sees_both_components_goal_events_once_each():
    logs = Logs([("emr-old-api", 'valxel.events {"checkin_completed": 3}'),
                 ("emr-new-api", 'product.events {"checkin_completed": 2, "checkin_abandoned": 1}')])
    check = instrumentation.staging_check(_services(logs), STATE, [{"event": "checkin_completed"},
                                                                   {"event": "checkin_abandoned"}], "staging")
    assert check["fired"] == {"checkin_completed": 5, "checkin_abandoned": 1} and check["missing"] == []
    assert sorted(logs.phrases) == ["product.events", "valxel.events"]
    assert instrumentation.line({"a": 1}).startswith("product.events ")  # what the tool itself writes


def test_dataset_reconciliation_reads_both_markers_once_each():
    from test_datasets import notes

    logs = Logs([("emr-notes-api", 'valxel.datasets {"emr.notes": {"published": 4}}'),
                 ("emr-notes-worker", 'product.datasets {"emr.notes": {"applied": 4}}'),
                 ("emr-knowledge", 'product.datasets {"emr.notes": {"applied": 4}}')])
    check = reconcile.staging_check(_services(logs), STATE, [notes()], "staging")
    assert check["checked"] and check["problems"] == []
    counts = reconcile.parse(logs.rows)
    assert counts["emr-notes-api"] == {"emr.notes": {"published": 4}}
    assert counts["emr-notes-worker"] == {"emr.notes": {"applied": 4}}


def test_the_dashboard_reads_the_components_own_names_and_the_legacy_ones():
    tpl = {"version": 1, "panels": ["product-events", "dataset-events"]}
    plan = {"components": {"acme/emr-new-api": {"template": "t", "version": 1, "availability_pct": 99.5},
                           "acme/valxel-legacy": {"template": "t", "version": 1, "availability_pct": 99.5}}}
    exprs = [t["expr"] for p in obs.dashboard("EMR", plan, {"templates": {"t": tpl}})["panels"]
             for t in p.get("targets", [])]
    assert any('__name__=~"emr_new_api_events_total|valxel_events_total", component="emr-new-api"' in e for e in exprs)
    assert any('emr_new_api_dataset_events_total|reporting_dataset_events_total|valxel_dataset_events_total' in e
               for e in exprs)
    # A component approved before the rule, whose name can't be a prefix, keeps its legacy names.
    assert any('__name__=~"valxel_events_total|valxel_events_total", component="valxel-legacy"' in e for e in exprs)


def test_conformance_accepts_a_components_goal_events_or_the_legacy_counter():
    assert GOAL_EVENTS.search('emr_new_api_events_total{event="checkin_completed"} 1\n')
    assert GOAL_EVENTS.search("# TYPE valxel_events_total counter\n")
    assert not GOAL_EVENTS.search('worker_events_total{outcome="applied"} 3\n')  # not a goal event
