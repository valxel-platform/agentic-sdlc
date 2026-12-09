"""T-188: the tool's operator hears about the tool, on every channel that is set, and a page
resolves when the problem is over."""

from __future__ import annotations

import pytest

from valxel_sdlc import metrics as m
from valxel_sdlc import notify
from valxel_sdlc import watcher_jobs as wj
from valxel_sdlc.cluster import MemoryCluster


@pytest.fixture
def channels(monkeypatch):
    """Every channel set, each recording what it would send."""
    sent: dict[str, list] = {"webhook": [], "pagerduty": [], "email": []}
    monkeypatch.setenv("VALXEL_NOTIFY_WEBHOOK", "https://hooks.example.com/T0/B0/x")
    monkeypatch.setenv("VALXEL_OPERATOR_PAGERDUTY_KEY", "pd-routing-key")
    monkeypatch.setenv("VALXEL_OPERATOR_EMAIL", "ops@example.com, oncall@example.com")
    monkeypatch.setenv("VALXEL_SMTP_HOST", "smtp.example.com")
    monkeypatch.setattr(notify, "_webhook", lambda text: sent["webhook"].append(text))
    monkeypatch.setattr(notify, "_post_json", lambda url, body: sent["pagerduty"].append((url, body)))
    monkeypatch.setattr(notify, "_smtp", lambda to, subject, text: sent["email"].append((to, subject)))
    return sent


def test_every_channel_that_is_set_hears_it_and_a_page_resolves(channels):
    assert notify.operator("audit: 1500 records are waiting", key="health:audit", severity="critical") == [
        "webhook", "pagerduty", "email"]
    [(url, page)] = channels["pagerduty"]
    assert url == "https://events.pagerduty.com/v2/enqueue"
    assert page["event_action"] == "trigger" and page["dedup_key"] == "valxel-tool:health:audit"
    assert page["payload"]["severity"] == "critical" and page["routing_key"] == "pd-routing-key"
    assert [to for to, _ in channels["email"]] == ["ops@example.com", "oncall@example.com"]
    notify.operator("audit is back within its threshold.", key="health:audit", resolved=True)
    resolve = channels["pagerduty"][-1][1]
    assert resolve == {"routing_key": "pd-routing-key", "dedup_key": "valxel-tool:health:audit",
                       "event_action": "resolve"}
    assert channels["webhook"][-1].startswith("Resolved: ")


def test_one_channel_down_doesnt_stop_the_others(channels, monkeypatch):
    def down(text):
        raise OSError("webhook down")

    monkeypatch.setattr(notify, "_webhook", down)
    assert notify.operator("queue: waited too long") == ["pagerduty", "email"]


def test_without_channels_nothing_is_sent_and_a_problem_keeps_its_key(monkeypatch):
    for name in ("VALXEL_NOTIFY_WEBHOOK", "VALXEL_OPERATOR_PAGERDUTY_KEY", "VALXEL_OPERATOR_EMAIL"):
        monkeypatch.delenv(name, raising=False)
    assert notify.operator("anything") == []
    pages = []
    monkeypatch.setenv("VALXEL_OPERATOR_PAGERDUTY_KEY", "k")
    monkeypatch.setattr(notify, "_post_json", lambda url, body: pages.append(body["dedup_key"]))
    notify.operator("queue: the oldest of 3 queued runs has waited 17 minutes")
    notify.operator("queue: the oldest of 9 queued runs has waited 41 minutes")
    assert pages[0] == pages[1]  # the same problem, numbers aside: one page, not two


def test_the_health_check_pages_once_and_resolves_when_its_over(channels):
    cluster, clock = MemoryCluster(), [1000.0]

    class Engine:
        queue = None
        services = type("S", (), {"audit": None})()

    Engine.cluster = cluster
    c = m.Checker(Engine(), alert=wj._webhook_alert, clock=lambda: clock[0])

    def replica(requests, errors):
        cluster.put("metrics:a", {"at": clock[0], "counters": {"valxel_http_requests_total": [
            [{"code": "2xx"}, requests - errors], [{"code": "5xx"}, errors]]}})
        cluster.put("metrics:replicas", {"a": clock[0]})

    replica(10, 0)
    c.run()
    clock[0] += 300
    replica(60, 12)
    c.run()
    clock[0] += 300
    replica(110, 12)  # fifty more, none failed
    c.run()
    actions = [(b["event_action"], b["dedup_key"]) for _, b in channels["pagerduty"]]
    assert actions == [("trigger", "valxel-tool:health:api"), ("resolve", "valxel-tool:health:api")]
    assert channels["pagerduty"][0][1]["payload"]["severity"] == "critical"


def test_a_stale_watcher_job_pages_and_its_recovery_resolves(channels):
    t = [1_800_000_000.0]
    jobs = wj.Jobs(MemoryCluster(), alert=wj._webhook_alert, clock=lambda: t[0])
    fail = {"on": True}

    def run():
        if fail["on"]:
            raise RuntimeError("down")

    job = wj.Job("drift", run, every=60, stale_hours=1)
    jobs.tick([job])
    t[0] += 2 * 3600 + 61
    jobs.tick([job])
    fail["on"] = False
    t[0] += 61
    jobs.tick([job])
    actions = [(b["event_action"], b["dedup_key"]) for _, b in channels["pagerduty"]]
    assert actions == [("trigger", "valxel-tool:watcher-job:drift"), ("resolve", "valxel-tool:watcher-job:drift")]


def test_a_callers_own_alert_still_gets_the_text():
    said: list[str] = []
    wj.say(said.append, "hello", key="k", resolved=True)
    assert said == ["hello"]
