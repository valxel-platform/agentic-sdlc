"""A security finding reaches the product it is about, and only that one (security tracker S42): two
products in different workspaces have a component with the same name."""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import time

import pytest
from fastapi.testclient import TestClient
from test_alarm_queues import FIXTURES, Queues
from test_guardduty_signals import finding as threat
from test_image_rescan import finding as vulnerable

from valxel_sdlc.api.app import create_app
from valxel_sdlc.ops import alarm_queues, signals
from valxel_sdlc.ops.signal_tokens import derive
from valxel_sdlc.ops.signals import resolve_product, retry_unplaced
from valxel_sdlc.web.auth import AuthConfig

DEV, PROD, UNKNOWN = "111111111111", "333333333333", "444444444444"  # FARM's two, and nobody's
AZURE = "1b2c3d4e-0000-4000-8000-00000000aa03"
NAME = "shared-api"
DIGEST = "sha256:" + "a" * 64  # test_image_rescan's


class AnyQueues(Queues):
    """Google Cloud's reader also says whose workspace's account reads the project."""

    def alarm_messages(self, *, account, region, after=None, product_id=""):
        return super().alarm_messages(account=account, region=region, after=after)

    def ack_alarms(self, *, account, region, acks, after=None, product_id=""):
        return super().ack_alarms(account=account, region=region, acks=acks, after=after)


class World:
    """CLN and FARM both have a shared-api; only FARM declares an account, unless a test says so."""

    def __init__(self, engine, monkeypatch):
        self.engine, self.runtime, self.pages = engine, {}, []
        real, trigger = engine.services.snapshot, engine.services.pager.trigger
        self.cloud = (real("FARM").product.runtime or {})["cloud"]
        self.repo = {p: real(p).product.repos[0].name for p in ("CLN", "FARM")}
        for p in self.repo:
            self.runtime[p] = {"components": {self.repo[p]: NAME}}

        self.broken: set[str] = set()

        def snapshot(pid, *a, **k):
            if pid in self.broken:
                raise ConnectionError("governance repo away")
            snap = real(pid, *a, **k)
            if pid not in self.runtime:
                return snap
            snap, product = copy.copy(snap), copy.copy(snap.product)
            object.__setattr__(product, "runtime", {**(product.runtime or {}), **self.runtime[pid]})
            object.__setattr__(snap, "product", product)
            return snap

        monkeypatch.setattr(engine.services, "snapshot", snapshot)
        monkeypatch.setattr(engine.services.pager, "trigger",
                            lambda i, **k: (self.pages.append(i), trigger(i, **k))[1])
        monkeypatch.setattr(signals, "RUNNING_S", 0)  # each send reads what runs now
        engine.services.aws_tags = self.queue = AnyQueues()
        monkeypatch.setenv("VALXEL_SIGNALS_TOKEN", "t0k")
        self.client = TestClient(create_app(engine, auth=AuthConfig(mode="dev", secret="x" * 40), web_dist=None))

    def send(self, how, event, cloud="aws"):
        """The same event as the cloud's own queue holds it, or as its push route gets it."""
        kind, where, route = {"aws": ("account", event.get("account"), "inspector"),
                              "gcp": ("project", "farm-prod", "scc"),
                              "azure": ("subscription", AZURE, "defender")}[cloud]
        if how == "queue":
            self.queue.PROVIDER = cloud
            held = json.loads(base64.b64decode(event["message"]["data"])) if cloud == "gcp" else event
            self.queue.held[(where, self.cloud["region"])] = [json.dumps(held)]
            alarm_queues.run(self.engine)
            assert self.queue.acked
        else:
            token = derive("t0k", kind, where)
            r = self.client.post(f"/api/signals/{route}" + ("" if cloud == "aws" else f"?token={token}"), json=event,
                                 headers={"authorization": f"Bearer {token}"})
            assert r.status_code == 202

    def incident(self, pid):
        sig = self.engine.services.signals
        [i] = sig.open_incidents(pid)
        return sig.for_incident(i)[0]

    def unreadable(self, *pids):
        """These products' configuration can't be read, until called again."""
        self.broken = set(pids)

    def open(self):
        sig = self.engine.services.signals
        return {p for p in self.engine.services.settings.registry if sig.open_incidents(p)}

    def runs(self, pid, digest, name=NAME):
        """The product's production runs this image, as a component called `name`."""
        oc = self.engine.services.openchoreo
        self.runtime[pid]["components"] = {self.repo[pid]: name}
        oc.deployments[name] = "production"
        oc.images = {**getattr(oc, "images", {}), (name, "r1"): f"ghcr.io/x/{name}@{digest}"}


@pytest.fixture
def world(engine, monkeypatch):
    return World(engine, monkeypatch)


@pytest.fixture(params=["queue", "webhook"])
def how(request):
    return request.param


def test_a_threat_goes_to_the_product_in_that_account_whatever_the_name(world, how):
    world.send(how, threat(severity=9.5, workload=NAME))
    assert world.open() == {"FARM"} and world.engine.unmatched_signals() == []
    assert {p["product_id"] for p in world.pages} == {"FARM"}


def test_two_products_in_the_account_with_the_name_get_a_person_not_a_guess(world, how):
    world.runtime["CLN"]["cloud"] = world.cloud
    world.send(how, threat(severity=9.5, workload=NAME))
    assert world.open() == set()
    [row] = world.engine.unmatched_signals()
    assert "run there: 2" in row["reason"] and "unread" not in row
    # Two workspaces: neither is told about what may be the other's.
    [page] = world.pages
    assert page["product_id"] == "platform" and PROD in page["why"] and NAME not in json.dumps(page)


def test_one_workspaces_products_are_paged_when_the_finding_is_surely_theirs(world, monkeypatch):
    world.runtime["CLN"]["cloud"] = world.cloud
    monkeypatch.setattr(world.engine.services.workspaces, "workspace_of", lambda p: "one")
    world.engine.services.pager.routing_keys.update(CLN="k1", FARM="k2", platform="k3")
    world.send("queue", threat(severity=9.5, workload=NAME))
    assert [p["product_id"] for p in world.pages] == ["CLN", "FARM"]


def test_a_threat_on_the_account_itself_is_its_one_products(world, how):
    world.send(how, threat(severity=9.8, workload=""))
    assert world.open() == {"FARM"} and world.pages


def test_a_critical_threat_in_an_unknown_account_pages_the_platform(world):
    world.send("webhook", threat(severity=9.8, workload=NAME, account=UNKNOWN))
    assert world.open() == set() and len(world.engine.unmatched_signals()) == 1
    assert [p["product_id"] for p in world.pages] == ["platform"]
    world.pages.clear()
    world.send("webhook", threat(severity=8.0, workload=NAME, account=UNKNOWN))  # high: kept, no page
    assert len(world.engine.unmatched_signals()) == 2 and world.pages == []


def test_a_development_threat_is_not_a_production_incident_but_a_critical_one_pages(world, how):
    world.send(how, threat(severity=8.0, workload=NAME, account=DEV))
    assert world.open() == set() and world.pages == []
    assert [s["title"] for s in world.engine.cluster.get("env-health:FARM:dev")]
    world.send(how, threat(severity=9.5, workload=NAME, account=DEV))
    assert world.open() == set() and [p["product_id"] for p in world.pages][:1] == ["FARM"]


def test_a_product_that_cant_be_read_is_unknown_not_absent(world, how):
    """FARM looks like the only one there: CLN runs there too, and its configuration can't be read."""
    world.runtime["CLN"]["cloud"] = world.cloud
    world.unreadable("CLN")
    world.send(how, threat(severity=9.5, workload=NAME))
    assert world.open() == set()
    [row] = world.engine.unmatched_signals()
    assert row["unread"] == ["CLN"] and [p["product_id"] for p in world.pages] == ["platform"]
    assert retry_unplaced(world.engine) == 0 and len(world.engine.unmatched_signals()) == 1  # still away
    # Readable again: tried again, and two products by that name is still a person's call.
    world.unreadable()
    assert retry_unplaced(world.engine) == 1
    [row] = world.engine.unmatched_signals()
    assert "unread" not in row and world.open() == set()


def test_a_threat_waiting_for_an_unrelated_product_opens_once_it_is_read(world, how):
    world.unreadable("CLN")
    world.send(how, threat(severity=9.5, workload=NAME))
    assert world.open() == set()
    world.unreadable()
    assert retry_unplaced(world.engine) == 1
    assert world.open() == {"FARM"} and world.engine.unmatched_signals() == []


def fails_once(obj, name, monkeypatch, *, after=False):
    """The next call of obj.name stops the work, before or after it did its part."""
    real, left = getattr(obj, name), [1]

    def call(*a, **k):
        if left and not after:
            raise ConnectionError(f"stopped at {left.pop()}")
        out = real(*a, **k)
        if left:
            raise ConnectionError(f"stopped at {left.pop()}")
        return out

    monkeypatch.setattr(obj, name, call)


@pytest.mark.parametrize("stop", ["storing the signal", "after storing it", "starting the incident", "retiring"])
def test_a_retry_that_stops_anywhere_loses_nothing_and_opens_one_incident(world, how, stop, monkeypatch):
    world.unreadable("CLN")
    world.send(how, threat(severity=9.5, workload=NAME))
    world.unreadable()
    store = world.engine.services.signals
    fails_once(*{"storing the signal": (store, "add"), "after storing it": (store, "add"),
                 "starting the incident": (world.engine, "_submit"), "retiring": (store, "retire_unmatched")}[stop],
               monkeypatch, after=stop == "after storing it")
    if stop == "retiring":  # the incident is open; only the record is left
        with pytest.raises(ConnectionError):
            retry_unplaced(world.engine)
    else:
        assert retry_unplaced(world.engine) == 0
    assert len(store.waiting()) == 1
    assert retry_unplaced(world.engine) == 1
    [incident] = store.open_incidents("FARM")
    assert store.waiting() == [] and world.engine.started(incident)
    assert [r["feature_id"] for r in world.engine.index.all() if r["feature_id"] == incident] == [incident]


def test_a_restart_before_the_incident_runs_loses_nothing(world, monkeypatch):
    """The local pool holds the job and the process stops: the incident is picked up again, once."""
    engine = world.engine
    assert engine.queue is None
    world.unreadable("CLN")
    world.send("queue", threat(severity=9.5, workload=NAME))
    world.unreadable()
    held = []
    with monkeypatch.context() as m:
        m.setattr(engine._pool, "submit", held.append)
        assert retry_unplaced(engine) == 1
    [incident] = engine.services.signals.open_incidents("FARM")
    assert len(held) == 1 and engine.services.signals.waiting() == []
    # The restart: what only this process knew is gone.
    engine.running.clear()
    engine.queued.pop(incident, None)
    assert engine.recover_stranded() == [incident]
    engine._pool.submit(lambda: None).result(timeout=30)
    for _ in range(300):
        if not engine.is_running(incident):
            break
        time.sleep(0.1)
    assert engine.services.signals.open_incidents("FARM") == [incident]
    assert engine._state(incident)["triage"] and engine.recover_stranded() == []


def test_a_record_stays_while_its_incident_is_only_in_memory(world, monkeypatch):
    engine, store = world.engine, world.engine.services.signals
    world.unreadable("CLN")
    world.send("queue", threat(severity=9.5, workload=NAME))
    world.unreadable()
    with monkeypatch.context() as m:  # it's on its way, and nothing is saved yet
        m.setattr(engine, "_submit", lambda thread_id, payload: engine.running.add(thread_id))
        assert retry_unplaced(engine) == 0
        assert retry_unplaced(engine) == 0
    assert len(store.waiting()) == 1 and len(store.open_incidents("FARM")) == 1


def test_a_newer_record_of_the_same_finding_outlives_the_older_retry(world, monkeypatch):
    world.unreadable("CLN")
    world.send("queue", threat(severity=9.5, workload=NAME))
    world.unreadable()
    store, ingest = world.engine.services.signals, world.engine.ingest

    def meanwhile(signals, **k):  # the same finding arrives again, and can't be placed, during the retry
        out = ingest(signals, **k)
        store.add_unmatched({**signals[0], "title": "newer", "unread": ["CLN", "FARM"]}, "still away")
        monkeypatch.setattr(world.engine, "ingest", ingest)
        return out

    monkeypatch.setattr(world.engine, "ingest", meanwhile)
    assert retry_unplaced(world.engine) == 1
    assert [r["title"] for r in store.waiting()] == ["newer"]
    assert retry_unplaced(world.engine) == 1
    assert store.waiting() == [] and len(store.open_incidents("FARM")) == 1


def test_an_old_finding_is_not_starved_by_newer_ones(world):
    world.unreadable("CLN")
    world.send("queue", threat(severity=9.5, workload=NAME))
    for n in range(600):  # none of these waits for anything
        world.engine.services.signals.add_unmatched({"fingerprint": f"n{n}", "labels": {}}, "no product")
    world.unreadable()
    assert retry_unplaced(world.engine) == 1 and world.open() == {"FARM"}


def test_a_waiting_finding_that_is_resolved_isnt_opened_later(world):
    world.unreadable("CLN")
    world.send("queue", threat(severity=9.5, workload=NAME))
    world.send("queue", threat(severity=9.5, workload=NAME, archived=True))
    world.unreadable()
    retry_unplaced(world.engine)
    assert world.open() == set()


def ns(env, namespace="default", project="farm"):
    """A workload's namespace, as OpenChoreo 1.3 names it."""
    name = f"dp-{namespace}-{project}-{env}"
    return f"{name}-{hashlib.sha256(name.encode()).hexdigest()[:8]}"


def test_in_a_shared_account_the_namespace_says_which_environment(world, how):
    world.runtime["FARM"] |= {"cloud": {**world.cloud, "accounts": {"dev": PROD, "production": PROD}},
                              "namespace": "default", "openchoreo_project": "farm"}

    def seen(namespace, fid):
        event = threat(severity=9.5, workload=NAME)
        event["detail"]["arn"] = fid
        event["detail"]["resource"]["kubernetesDetails"]["kubernetesWorkloadDetails"]["namespace"] = namespace
        world.pages.clear()
        world.send(how, event)

    # No proof, or a name that only looks like production: kept, and FARM's on-call is told.
    for n, namespace in enumerate(("kube-system", "dp-default-farm-production-0", ns("production", project="x"))):
        seen(namespace, f"f{n}")
        assert world.open() == set() and world.pages[0]["product_id"] == "FARM"
    assert len(world.engine.unmatched_signals()) == 3
    seen(ns("dev"), "f8")
    assert world.open() == set() and world.engine.cluster.get("env-health:FARM:dev")
    seen(ns("production"), "f9")
    assert world.open() == {"FARM"}


def test_an_image_is_told_to_each_product_that_runs_it_under_any_name(world, how):
    event = vulnerable(repo="their-registry/base-api")
    world.runs("CLN", "sha256:" + "b" * 64)  # the same name, another image
    world.runs("FARM", "sha256:" + "c" * 64)
    world.send(how, event)
    assert world.open() == set() and len(world.engine.unmatched_signals()) == 1
    world.runs("CLN", DIGEST, "intake")
    world.runs("FARM", DIGEST, "field")
    world.send(how, event)
    assert world.open() == {"CLN", "FARM"}
    for p in ("CLN", "FARM"):  # each in its own words: the other's repository, account and tags stay out
        said = json.dumps({k: v for k, v in world.incident(p).items() if k != "at"})
        assert "CVE-2026-1234" in said and DIGEST in said
        assert "their-registry" not in said and PROD not in said and "4f2c1d0" not in said
    # Fixed: production runs another image by now, and both still hear it.
    world.runs("FARM", "sha256:" + "d" * 64, "field")
    world.send(how, vulnerable(repo="their-registry/base-api", status="CLOSED"))
    for p in ("CLN", "FARM"):
        [i] = world.engine.services.signals.open_incidents(p) or [None]
        assert i is None or world.engine.services.signals.for_incident(i)[-1]["status"] == "resolved"


def test_an_image_in_the_products_own_account_still_needs_to_be_running(world, how):
    world.runtime["CLN"]["components"] = {world.repo["CLN"]: "intake"}
    world.runs("FARM", "sha256:" + "b" * 64)
    world.send(how, vulnerable(repo=NAME))  # the right name and account, a digest production doesn't run
    assert world.open() == set() and len(world.engine.unmatched_signals()) == 1
    world.runs("FARM", DIGEST)
    world.send(how, vulnerable(repo=NAME))
    assert world.open() == {"FARM"} and world.incident("FARM")["labels"]["account"] == PROD  # its own: in full


def test_one_failed_lookup_doesnt_lose_a_product_that_runs_the_image(world, how, monkeypatch):
    world.runs("CLN", DIGEST, "intake")
    world.runs("FARM", DIGEST, "field")
    oc = world.engine.services.openchoreo
    real, away = oc.release_image, {"intake"}

    def release_image(*, component, **k):
        if component in away:
            raise ConnectionError("cluster away")
        return real(component=component, **k)

    monkeypatch.setattr(oc, "release_image", release_image)
    world.send(how, vulnerable(repo=NAME))
    assert world.open() == {"FARM"}  # told now
    assert world.engine.unmatched_signals()[0]["unread"] == ["CLN"]
    away.clear()
    assert retry_unplaced(world.engine) == 1
    assert world.open() == {"CLN", "FARM"} and world.engine.unmatched_signals() == []


@pytest.mark.parametrize("cloud", ["gcp", "azure"])
def test_google_cloud_and_azure_threats_end_to_end(world, how, cloud):
    name = {"gcp": "gcp/scc-threat.json", "azure": "azure/defender-alert.json"}[cloud]
    event = json.loads((FIXTURES / name).read_text())
    for p in ("CLN", "FARM"):
        world.runtime[p]["components"] = {world.repo[p]: "farm-field-worker"}
    where = {"gcp": "farm-prod", "azure": AZURE.upper()}[cloud]
    world.cloud = {"provider": cloud, "region": "r", "accounts": {"production": where}}
    world.runtime["FARM"]["cloud"] = world.cloud
    world.send(how, event, cloud)
    assert world.open() == {"FARM"} and world.engine.unmatched_signals() == []
    world.runtime["CLN"]["cloud"] = world.cloud  # and with both there, neither
    for i in world.engine.services.signals.open_incidents("FARM"):
        world.engine.services.signals.close(i)
    world.send(how, event, cloud)
    assert world.open() == set() and len(world.engine.unmatched_signals()) == 1


def test_any_other_signal_with_a_name_two_products_use_matches_neither(world):
    alert = {"source": "prometheus", "component": NAME, "product_id": "", "labels": {}}
    assert resolve_product(world.engine.services, alert) == ("", "")
    assert resolve_product(world.engine.services, {**alert, "product_id": "CLN"}) == ("CLN", world.repo["CLN"])


def test_a_finding_that_cant_be_kept_is_not_acknowledged(world, monkeypatch):
    def fails(*a):
        raise RuntimeError("database away")

    monkeypatch.setattr(world.engine.services.signals, "add_unmatched", fails)
    world.queue.held[(PROD, "us-east-2")] = [json.dumps(threat(severity=9.5, workload=NAME))]
    world.runtime["CLN"]["cloud"] = world.cloud
    with pytest.raises(RuntimeError):
        alarm_queues.run(world.engine)
    assert world.queue.acked == []
