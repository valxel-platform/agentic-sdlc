"""ADR 0013 (O2): the tool's own SLOs. Each queued run and each audit record is counted once against
its 5-minute deadline, in_time or late, including one that never finishes; overdue ones show after
15 minutes. Postgres tests need VALXEL_TEST_DATABASE_URL."""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from valxel_sdlc import audit_events as ae
from valxel_sdlc import metrics
from valxel_sdlc.run_queue import Claim, MemoryRunQueue

DB = os.environ.get("VALXEL_TEST_DATABASE_URL")
needs_db = pytest.mark.skipif(not DB, reason="set VALXEL_TEST_DATABASE_URL to run Postgres tests")


def _count(name: str, outcome: str) -> float:
    return metrics.REGISTRY.counters[name][(("outcome", outcome),)]


def _delta(name):
    before = {o: _count(name, o) for o in metrics.DEADLINE_OUTCOMES}
    return lambda: {o: _count(name, o) - before[o] for o in metrics.DEADLINE_OUTCOMES}


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_both_outcomes_exist_at_zero_from_the_start():
    text = metrics.REGISTRY.text()
    for name in ("valxel_queue_start_deadline_total", "valxel_audit_delivery_deadline_total"):
        for outcome in ("in_time", "late"):
            assert f'{name}{{outcome="{outcome}"}}' in text


def test_a_run_counts_once_when_it_starts_or_as_late_when_its_deadline_passes_first():
    clock, runs = Clock(), _delta("valxel_queue_start_deadline_total")
    q = MemoryRunQueue(clock=clock)
    quick, slow, never = q.enqueue("F-1", None), q.enqueue("F-2", None), q.enqueue("F-3", None)
    clock.t += 60
    job = q.claim("w", 600)
    assert Claim(q, "w", job.id).still_ours()
    assert Claim(q, "w", job.id).still_ours()  # a second start (a lost claim taken again) counts nothing
    assert runs() == {"in_time": 1, "late": 0}
    clock.t += 300  # the other two are past their deadline, not started
    assert q.late() == 2 and q.late() == 0
    metrics.runs_late(2)
    assert runs() == {"in_time": 1, "late": 2}
    job = q.claim("w", 600)
    assert job.id == slow and Claim(q, "w", job.id).still_ours()  # starting late changes nothing
    assert runs() == {"in_time": 1, "late": 2}
    assert not Claim(q, "other", never).still_ours()  # not its claim: no start
    clock.t += 600
    assert q.depth()["overdue"] == 1 and quick != never


def test_an_audit_record_counts_once_on_delivery_or_as_late_when_the_sink_is_down_past_it():
    sink, delivered = ae.MemorySink(), _delta("valxel_audit_delivery_deadline_total")
    a = ae.Auditor(ae.InMemoryOutbox(), sink)
    a.record("api.post", actor="ann", resource=("features", ["fresh"]))
    assert a.relay() == 1
    assert delivered() == {"in_time": 1, "late": 0}

    old = (datetime.now(UTC) - timedelta(seconds=metrics.DEADLINE_S + 5)).isoformat()
    a.outbox.add("", ae.event("api.post", actor="ann", resource=("features", ["stale"]), at=old))
    a.record("api.post", actor="ann", resource=("features", ["new"]))
    sink.fail = True
    with pytest.raises(ae.AuditUnavailable):
        a.relay()
    a._count_late(500)  # the watcher's sweep while the sink is down: only the one past its deadline
    assert delivered() == {"in_time": 1, "late": 1}
    sink.fail = False
    assert a.relay() == 2  # delivered now: the late one isn't counted again, the new one is in time
    assert delivered() == {"in_time": 2, "late": 1}
    assert metrics.REGISTRY.hists["valxel_audit_delivery_seconds"][()][-1] > metrics.DEADLINE_S


def test_overdue_audit_records_are_those_unconfirmed_after_15_minutes():
    sink = ae.MemorySink()
    a = ae.Auditor(ae.InMemoryOutbox(), sink)
    very_old = (datetime.now(UTC) - timedelta(seconds=metrics.OVERDUE_S + 5)).isoformat()
    a.outbox.add("", ae.event("api.post", actor="ann", resource=("features", ["x"]), at=very_old))
    a.record("api.post", actor="ann", resource=("features", ["y"]))
    assert a.overdue() == 1
    a.relay()
    assert a.overdue() == 0
    assert ae.Auditor(ae.InMemoryOutbox()).overdue() == 0  # nothing relays: nothing is overdue


def test_the_scrape_shows_the_overdue_gauges():
    class Engine:
        queue = MemoryRunQueue()
        services = type("S", (), {"audit": ae.Auditor(ae.InMemoryOutbox(), ae.MemorySink())})()
        jobs = None

        def watcher_jobs(self):
            return []

    g = metrics.gauges(Engine())
    assert g["valxel_queue_overdue"] == [({}, 0.0)] and g["valxel_audit_overdue"] == [({}, 0.0)]


@pytest.fixture
def pool():
    from psycopg.rows import dict_row

    from valxel_sdlc import tenancy

    with tenancy.make_pool(DB, max_size=4, kwargs={"autocommit": True, "prepare_threshold": 0,
                                                   "row_factory": dict_row}) as p:
        yield p


@needs_db
def test_postgres_counts_each_runs_deadline_once(pool):
    from valxel_sdlc.run_queue import PostgresRunQueue
    from valxel_sdlc.tenancy import PLATFORM, bound

    with bound(PLATFORM):
        q = PostgresRunQueue(pool)
        with pool.connection() as conn:
            conn.execute("delete from valxel_run_queue")
        tag = uuid.uuid4().hex[:8]
        quick, slow, never = (q.enqueue(f"F-{tag}-{i}", None) for i in range(3))
        with pool.connection() as conn:
            conn.execute("update valxel_run_queue set enqueued_at = now() - interval '10 minutes' where id = %s",
                         (slow,))
            conn.execute("update valxel_run_queue set enqueued_at = now() - interval '20 minutes' where id = %s",
                         (never,))
        a = q.claim("w", 60)
        assert a.id == quick
        outcome, waited = q.start("w", quick)
        assert outcome == "in_time" and waited < 60
        assert q.start("w", quick)[0] == ""  # counted already
        assert q.start("someone-else", slow) is None
        assert q.late() == 2 and q.late() == 0  # both past the deadline, neither started
        assert q.depth()["overdue"] == 1  # only the 20-minute one is past 15 minutes
        b = q.claim("w", 60)
        assert b.id == slow and q.start("w", slow)[0] == ""  # its late count stands


@needs_db
def test_postgres_outbox_counts_overdue_by_when_it_was_written(pool):
    with pool.connection() as conn:
        conn.execute("drop table if exists valxel_audit_outbox cascade")
        conn.execute("drop table if exists valxel_audit_relay")
    box = ae.PostgresOutbox(pool)
    a = ae.Auditor(box, ae.MemorySink())
    a.record("api.post", actor="ann", resource=("features", ["x"]))
    assert a.overdue() == 0 and box.older(0, -1) == 1
    assert a.relay() == 1 and a.overdue() == 0
    assert box.cursor(a.DEADLINES) == box.cursor(a.RELAY) == 1
