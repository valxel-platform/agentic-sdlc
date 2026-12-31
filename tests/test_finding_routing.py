"""A security finding reaches the product it is about, and only that one (security tracker S42): two
products in different workspaces have a component with the same name."""

from __future__ import annotations

import copy
import json

import pytest
from fastapi.testclient import TestClient
from test_alarm_queues import Queues
from test_guardduty_signals import finding as threat
from test_image_rescan import finding as vulnerable

from valxel_sdlc.api.app import create_app
from valxel_sdlc.ops import alarm_queues
from valxel_sdlc.ops.signal_tokens import derive
from valxel_sdlc.ops.signals import from_inspector, resolve_product, resolve_products
from valxel_sdlc.web.auth import AuthConfig

DEV, PROD, UNKNOWN = "111111111111", "333333333333", "444444444444"  # FARM's two, and nobody's
NAME = "shared-api"
DIGEST = "sha256:" + "a" * 64  # test_image_rescan's


class World:
    """CLN and FARM both have a shared-api; only FARM declares an account, unless a test says so."""

    def __init__(self, engine, monkeypatch):
        self.engine, self.runtime, self.pages = engine, {}, []
        real, trigger = engine.services.snapshot, engine.services.pager.trigger
        self.cloud = (real("FARM").product.runtime or {})["cloud"]
        self.repo = {p: real(p).product.repos[0].name for p in ("CLN", "FARM")}
        for p in self.repo:
            self.runtime[p] = {"components": {self.repo[p]: NAME}}

        def snapshot(pid, *a, **k):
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
        engine.services.aws_tags = self.queue = Queues()
        monkeypatch.setenv("VALXEL_SIGNALS_TOKEN", "t0k")
        self.client = TestClient(create_app(engine, auth=AuthConfig(mode="dev", secret="x" * 40), web_dist=None))

    def send(self, how, event):
        if how == "queue":
            self.queue.held[(event["account"], "us-east-2")] = [json.dumps(event)]
            alarm_queues.run(self.engine)
            assert self.queue.acked
        else:
            token = derive("t0k", "account", event["account"])
            r = self.client.post("/api/signals/inspector", json=event, headers={"authorization": f"Bearer {token}"})
            assert r.status_code == 202

    def open(self):
        sig = self.engine.services.signals
        return {p for p in self.engine.services.settings.registry if sig.open_incidents(p)}

    def runs(self, pid, digest):
        oc = self.engine.services.openchoreo
        oc.deployments[NAME] = "production"
        oc.images = {(NAME, "r1"): f"ghcr.io/x/{NAME}@{digest}"}
        self.runtime[pid]["openchoreo_project"] = "runs-it"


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
    assert "run there: 2" in row["reason"]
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


def test_a_shared_image_opens_an_incident_in_each_product_that_runs_it(world, how, monkeypatch):
    world.runtime["CLN"]["cloud"] = world.cloud
    event = vulnerable(repo=NAME)
    world.send(how, event)  # nobody's production runs this digest
    assert world.open() == set() and len(world.engine.unmatched_signals()) == 1
    for p in ("CLN", "FARM"):
        monkeypatch.setitem(world.runtime[p], "components", {world.repo[p]: NAME})
        world.runs(p, DIGEST)
    world.send(how, event)
    assert world.open() == {"CLN", "FARM"}
    # Fixed: production runs another image by now, and both still hear it.
    world.runs("FARM", "sha256:" + "b" * 64)
    [closed] = from_inspector(vulnerable(repo=NAME, status="CLOSED"))
    assert {p for p, _ in resolve_products(world.engine.services, closed)} == {"CLN", "FARM"}


def test_an_image_kept_in_another_account_needs_the_running_digest(world):
    """The account that builds images isn't the one that runs them, so it can't vouch for a product."""
    del world.runtime["CLN"]["components"]
    event = {**vulnerable(repo=NAME), "account": UNKNOWN}
    world.send("webhook", event)
    assert world.open() == set()
    world.runs("FARM", DIGEST)
    world.send("webhook", event)
    assert world.open() == {"FARM"}


@pytest.mark.parametrize(("source", "label"), [("scc", "project"), ("defender", "subscription")])
def test_google_cloud_and_azure_findings_are_placed_the_same_way(world, source, label):
    world.runtime["FARM"]["cloud"] = {"accounts": {"production": "Farm-Prod"}}
    sig = {"source": source, "category": "security", "component": NAME, "status": "firing", "fingerprint": "f",
           "labels": {label: "farm-prod", "finding_type": "x"}}
    assert resolve_product(world.engine.services, sig) == ("FARM", world.repo["FARM"])
    assert resolve_product(world.engine.services, {**sig, "labels": {label: "other"}}) == ("", "")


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
