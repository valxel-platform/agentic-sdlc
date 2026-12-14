"""Uptime checks (T-190): one uptime-check Resource per BFF, planned until OpenChoreo runs it, and
each environment's address set from the BFF's once it's deployed there."""

from __future__ import annotations

from types import SimpleNamespace

from valxel_sdlc.graph.infra import GRADER_TYPE, UPTIME_TYPE, uptime_addresses, uptime_plan
from valxel_sdlc.integrations.openchoreo import check_promotion


class _OpenChoreo:
    def __init__(self, url: str, existing: list[str] | None = None):
        self.url, self.binds, self.existing = url, [], existing or []

    def deployment(self, *, component, env, project=None, namespace=None):
        return {"state": "ready", "url": self.url}

    def bind_resource(self, **kw):
        check_promotion(kw["env"], kw["actor_type"], kw["pipeline"])
        self.binds.append(kw)
        return {"release": "r1"}

    def list_resources(self, *, project, namespace=None):
        return [{"name": n, "type": UPTIME_TYPE} for n in self.existing]


def _snap(cloud="aws", repos=(("acme/emr-bff", "bff"), ("acme/emr-intake", "provider"))):
    product = SimpleNamespace(repos=[SimpleNamespace(name=n, role=r) for n, r in repos],
                              runtime={"openchoreo_project": "emr", "namespace": "default",
                                       "cloud": {"provider": cloud}})
    return SimpleNamespace(product=product, lane_of_repo=lambda: {})


def test_each_bff_gets_one_check_until_openchoreo_runs_it():
    oc = _OpenChoreo("")
    [res] = uptime_plan(SimpleNamespace(openchoreo=oc), {"product_id": "EMR"}, _snap())
    assert (res["name"], res["type"], res["owner"], res["project"]) == ("emr-bff-uptime", UPTIME_TYPE, "emr-bff", "emr")
    assert res["parameters"] == {"component": "emr-bff",
                                 "tags": {"valxel:product": "EMR", "valxel:resource": "emr-bff-uptime"}}
    oc.existing = ["emr-bff-uptime"]
    assert uptime_plan(SimpleNamespace(openchoreo=oc), {"product_id": "EMR"}, _snap()) == []


def test_google_cloud_labels_and_no_bff_no_check():
    [res] = uptime_plan(SimpleNamespace(openchoreo=_OpenChoreo("")), {"product_id": "EMR"}, _snap("gcp"))
    assert res["parameters"]["tags"] == {"valxel_product": "emr", "valxel_resource": "emr-bff-uptime"}
    assert uptime_plan(SimpleNamespace(openchoreo=_OpenChoreo("")), {"product_id": "EMR"},
                       _snap(repos=(("acme/emr-intake", "provider"),))) == []


def _state(env: str, bound_by: str) -> dict:
    spec = {"name": "emr-bff-uptime", "type": UPTIME_TYPE, "project": "emr", "namespace": "default",
            "parameters": {"component": "emr-bff", "tags": {}}}
    return {"deployments": {
        "resource:emr-bff-uptime": {"repo": "resource:emr-bff-uptime", "kind": "resource", "env": env,
                                    "size": "small", "pipeline": ["development", "staging", "production"],
                                    "spec": spec, "bound_by": bound_by}}}


def test_the_check_requests_the_bffs_address_once_its_deployed():
    oc = _OpenChoreo("https://emr-bff.development.example/")
    note = uptime_addresses(SimpleNamespace(openchoreo=oc), _state("development", "agent:dev"), "dev")
    assert "emr-bff" in note
    [b] = oc.binds
    assert b["configs"] == {"url": "https://emr-bff.development.example/auth/me"}
    assert (b["env"], b["actor_type"], b["retain"]) == ("development", "agent", False)


def test_production_is_rebound_on_behalf_of_its_approver():
    oc = _OpenChoreo("https://emr.example.com")
    uptime_addresses(SimpleNamespace(openchoreo=oc), _state("production", "alice@acme"), "production")
    assert oc.binds[0]["actor"] == "alice@acme" and oc.binds[0]["actor_type"] == "human"


def test_no_https_address_means_nothing_checked_yet():
    for url in ("", "http://emr-bff.internal"):
        oc = _OpenChoreo(url)
        assert uptime_addresses(SimpleNamespace(openchoreo=oc), _state("development", "agent:dev"), "dev") == ""
        assert oc.binds == []


def test_each_agent_gets_its_graders_alarms_and_no_address():
    """ADR 0017: the platform watches each agent's eval grader with the cloud's log alarms; nothing to
    set per environment, so uptime_addresses leaves it alone."""
    oc = _OpenChoreo("https://x.example")
    snap = _snap(repos=(("acme/emr-agent", "agent"),))
    [res] = uptime_plan(SimpleNamespace(openchoreo=oc), {"product_id": "EMR"}, snap)
    assert (res["name"], res["type"], res["owner"]) == ("emr-agent-grader", GRADER_TYPE, "emr-agent")
    assert res["outputs"] == {}
    assert res["parameters"]["component"] == "emr-agent"
    state = _state("development", "agent:dev")
    state["deployments"]["resource:emr-bff-uptime"]["spec"]["type"] = GRADER_TYPE
    assert uptime_addresses(SimpleNamespace(openchoreo=oc), state, "dev") == "" and oc.binds == []
