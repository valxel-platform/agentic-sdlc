"""A message a channel didn't take is tried again, by any replica, until it's sent or no longer matters."""

import time

import pytest

from valxel_sdlc.cluster import MemoryCluster
from valxel_sdlc.notify import GIVE_UP_S, UNSENT, Notifier

ITEM = {"feature_id": "CLN-FEAT-1", "interrupt_id": "abc", "gate": "g1", "approvers": ["maria", "raj"]}


def later(s):
    return lambda: time.time() + s


def notifier(path, cluster, down, sent):
    def email(to, subject, text):
        if to in down:
            raise OSError("mail is down")
        sent.append(to)

    def post(text):
        if "chat" in down:
            raise OSError("chat is down")
        sent.append("chat")

    n = Notifier(path, send_email=email, post=post)
    n.cluster = cluster
    return n


def test_only_the_channel_that_failed_is_tried_again_and_by_another_replica(tmp_path):
    cluster, down, sent = MemoryCluster(), {"maria@x.example", "chat"}, []
    n = notifier(tmp_path / "a", cluster, down, sent)
    for who in ("maria", "raj"):
        n.set(who, [], email=f"{who}@x.example")
    n.needed(ITEM, "Walk-in intake")
    assert sent == ["raj@x.example"] and len(cluster.get(UNSENT)) == 2
    other = notifier(tmp_path / "b", cluster, down, sent)
    assert other.retry() == 0 and all(m["tries"] == 1 for m in cluster.get(UNSENT))  # not due yet
    assert other.retry(clock=later(61)) == 0 and all(m["tries"] == 2 for m in cluster.get(UNSENT))
    down.clear()
    assert other.retry(clock=later(61)) == 0  # the wait doubled
    assert other.retry(clock=later(200)) == 2
    assert sorted(sent) == ["chat", "maria@x.example", "raj@x.example"] and cluster.get(UNSENT) == []


def test_after_a_day_it_is_given_up_and_the_job_says_so(tmp_path):
    cluster = MemoryCluster()
    n = notifier(tmp_path, cluster, {"chat"}, [])
    n.set("maria", [])
    n.needed(ITEM)
    with pytest.raises(RuntimeError, match="needed CLN-FEAT-1:abc"):
        n.retry(clock=later(GIVE_UP_S + 1))
    assert cluster.get(UNSENT) == []


def test_nobody_is_told_late_about_a_decision_already_made(engine, monkeypatch):
    n, posted = engine.services.notifier, []
    n.set("maria", ["acme-farm/product-owners"])

    def down(text):
        raise OSError

    n._post = down
    fid = engine.start(product_id="FARM", title="Offline crop log", description="x")["feature_id"]
    [g1] = engine.pending(fid)
    n.needed({**g1, "feature_id": fid, "interrupt_id": "made-already", "approvers": ["maria"]})
    n.needed({**g1, "feature_id": fid, "interrupt_id": g1["interrupt_id"], "approvers": ["maria"]})
    n._post = posted.append
    monkeypatch.setattr("valxel_sdlc.notify.RETRY_S", 0)
    engine.cluster.put(UNSENT, [{**m, "due": 0} for m in engine.cluster.get(UNSENT)])
    assert engine.retry_notifications() == 1 and len(posted) == 1 and engine.cluster.get(UNSENT) == []
    assert "retry_notifications" in {j.name for j in engine.watcher_jobs()}
