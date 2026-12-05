"""The realm's sign-in addresses per environment (infra.realm_redirects, wave 4.4): set from the BFF's
address once it's deployed there, re-bound idempotently, production on behalf of its approver."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from valxel_sdlc import access_model as am
from valxel_sdlc.graph.infra import realm_redirects
from valxel_sdlc.integrations.openchoreo import check_promotion

PARAMS = {"realm": "emr", "apis": [{"audience": "emr-intake", "permissions": ["intake.read"], "calls": []}],
          "apps": [{"client": "emr-bff", "kind": "web", "calls": ["emr-intake"]}],
          "roles": [{"name": "Clerk", "permissions": ["intake.read"]}]}


class _OpenChoreo:
    def __init__(self, url: str):
        self.url, self.binds = url, []

    def deployment(self, *, component, env, project=None, namespace=None):
        return {"state": "ready", "url": self.url}

    def bind_resource(self, **kw):
        check_promotion(kw["env"], kw["actor_type"], kw["pipeline"])
        self.binds.append(kw)
        return {"release": "emr-realm-r1"}


def _state(env: str, bound_by: str) -> dict:
    spec = {"name": "emr-realm", "type": am.RESOURCE_TYPE, "project": "emr", "namespace": "default",
            "parameters": PARAMS}
    return {"deployments": {
        "resource:emr-realm": {"repo": "resource:emr-realm", "kind": "resource", "env": env, "size": "small",
                               "pipeline": ["development", "staging", "production"], "spec": spec,
                               "bound_by": bound_by},
        "acme/emr-bff": {"repo": "acme/emr-bff", "component": "emr-bff", "role": "bff", "env": env},
        "acme/emr-intake": {"repo": "acme/emr-intake", "component": "emr-intake", "role": "provider", "env": env}}}


def test_dev_gets_the_bffs_address_and_nothing_else():
    oc = _OpenChoreo("https://emr-bff.development.example")
    note = realm_redirects(SimpleNamespace(openchoreo=oc), _state("development", "agent:dev"), "dev")
    assert "emr-bff" in note and len(oc.binds) == 1
    b = oc.binds[0]
    assert b["env"] == "development" and b["actor_type"] == "agent" and b["retain"] is True
    assert b["configs"]["apps"]["emr-bff"]["redirectUris"] == [
        "https://emr-bff.development.example/login/oauth2/code/keycloak"]


def test_production_is_rebound_on_behalf_of_its_approver():
    oc = _OpenChoreo("https://emr-bff.example.com")
    realm_redirects(SimpleNamespace(openchoreo=oc), _state("production", "alice@acme"), "production")
    assert oc.binds[0]["actor"] == "alice@acme" and oc.binds[0]["actor_type"] == "human"


def test_an_agent_can_never_rebind_production():
    with pytest.raises(Exception):  # noqa: B017 - check_promotion's own refusal
        check_promotion("production", "agent", ("development", "staging", "production"))


def test_no_address_yet_means_no_sign_in_and_no_binding():
    oc = _OpenChoreo("")
    assert realm_redirects(SimpleNamespace(openchoreo=oc), _state("development", "agent:dev"), "dev") == ""
    assert oc.binds == []


def test_nothing_to_do_without_a_realm():
    oc = _OpenChoreo("https://x")
    assert realm_redirects(SimpleNamespace(openchoreo=oc), {"deployments": {}}, "dev") == ""
