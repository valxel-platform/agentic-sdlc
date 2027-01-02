"""The runtime publisher's permission (integrations/estate_publisher.py): who gets one, and what it can do."""

import time

import jwt
import pytest
from test_estate_mapping import ENVIRONMENT, client_of, mapper  # noqa: F401

from valxel_sdlc.integrations import estate_publisher as pub
from valxel_sdlc.integrations.estate_mapper import EstateMapperError, EstateMapperScale

URL = "/internal/estate-mapper/publisher-token"
WHO = "system:serviceaccount:valxel:valxel-obs-payments"


class Cluster:
    """The cluster's TokenReview: it knows its own live tokens, and checks the audience asked for."""

    def __init__(self):
        self.live, self.asked = {}, 0

    def token(self, sub, aud=pub.AUDIENCE, live=True):
        t = jwt.encode({"sub": sub, "aud": [aud], "n": len(self.live)}, "k" * 32)
        if live:
            self.live[t] = (sub, aud)
        return t

    def _call(self, method, path, body=None):
        assert (method, path) == ("POST", "/apis/authentication.k8s.io/v1/tokenreviews")
        self.asked += 1
        sub, aud = self.live.get(body["spec"]["token"], ("", ""))
        if aud not in body["spec"]["audiences"]:
            return {"status": {"error": "no"}}
        return {"status": {"authenticated": True, "user": {"username": sub}, "audiences": [aud]}}


@pytest.fixture
def cluster():
    return Cluster()


@pytest.fixture
def client(engine, mapper, cluster, monkeypatch):  # noqa: F811
    from fastapi.testclient import TestClient
    from test_api import SECRET

    from valxel_sdlc.api.app import create_app
    from valxel_sdlc.web.auth import AuthConfig

    monkeypatch.setenv(pub.PUBLISHERS_ENV, f'{{"{WHO}": "wrkspc-clinic"}}')
    monkeypatch.setenv("VALXEL_ESTATE_MAPPER_ISSUER", "https://sdlc.example.test")
    monkeypatch.setattr(engine.services, "estate_mapper", client_of(mapper))
    engine.services.estate_mapper.scale = EstateMapperScale("valxel/estate-mapper", kube=cluster)
    monkeypatch.setattr(engine.services.estate_mapper, "_up", lambda: None)
    with TestClient(create_app(engine, auth=AuthConfig(mode="dev", secret=SECRET), web_dist=None)) as c:
        yield c


def ask(client, token):
    return client.post(URL, headers={"Authorization": f"Bearer {token}"})


def acts(engine):
    return [e["data"] for e in engine.services.audit.outbox.events() if e["data"]["action"] == "estate.publish"]


def test_a_publisher_gets_a_short_token_that_only_publishes_to_its_own_workspace(client, engine, mapper, cluster):  # noqa: F811
    r = ask(client, cluster.token(WHO))
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    c = jwt.decode(r.json()["access_token"], mapper.signer.public_pem, algorithms=["RS256"],
                   audience=f"urn:valxel:estate-mapper:{ENVIRONMENT}")
    assert (c["workspace"], c["scope"]) == ("wrkspc-clinic", "runtime.publish")
    assert (c["client_id"], c["sub"]) == ("valxel-obs", WHO)
    assert c["exp"] - c["iat"] <= 300
    g = mapper.grants[("wrkspc-clinic", c["grant_id"])]
    assert (g["scopes"], g["repos"], g["client_id"], g["sub"]) == (["runtime.publish"], [], "valxel-obs", WHO)
    assert g["expires"] <= time.time() + 600
    (a,) = acts(engine)
    assert a["actor"]["id"] == WHO and a["outcome"] == "success"
    assert ask(client, cluster.token(WHO)).json() != r.json()  # a grant each time


def test_no_one_else_gets_one(client, engine, mapper, cluster):  # noqa: F811
    other = "system:serviceaccount:valxel:valxel-obs-other"
    assert client.post(URL).status_code == 401
    for stranger in ("", "x", cluster.token(other)):
        assert ask(client, stranger).status_code == 401
    assert ask(client, cluster.token(WHO, live=False)).status_code == 401  # forged, expired, or its pod is gone
    assert ask(client, cluster.token(WHO, aud="https://kubernetes.default.svc")).status_code == 401  # its other token
    lie = cluster.token(WHO)
    # What the cluster says counts, not what the token says.
    cluster.live[lie] = ("system:serviceaccount:evil:x", pub.AUDIENCE)
    assert ask(client, lie).status_code == 401
    assert mapper.grants == {} and acts(engine) == []


def test_a_paused_workspaces_publisher_gets_none(client, engine, mapper, cluster, monkeypatch):  # noqa: F811
    ws = engine.services.workspaces
    monkeypatch.setattr(ws, "paused", lambda w: {"reason": "incident"})
    r = ask(client, cluster.token(WHO))
    assert r.status_code == 403 and "incident" in r.json()["detail"]
    assert [a["outcome"] for a in acts(engine)] == ["denied"]
    assert mapper.grants == {}


def test_nothing_is_there_from_outside_the_cluster(client, cluster):
    r = client.post(URL, headers={"Authorization": f"Bearer {cluster.token(WHO)}", "Host": "sdlc.example.test"})
    assert r.status_code == 404 and cluster.asked == 0  # not even the cluster's API hears of it


def test_nothing_is_there_without_publishers(client, cluster, monkeypatch):
    monkeypatch.delenv(pub.PUBLISHERS_ENV)
    assert ask(client, cluster.token(WHO)).status_code == 404


def test_an_unrecorded_permission_isnt_given_and_a_mapper_that_is_away_says_so(client, engine, mapper, cluster,  # noqa: F811
                                                                              monkeypatch):
    def down(*a, **k):
        raise RuntimeError("no audit")

    with monkeypatch.context() as m:
        m.setattr(engine.services.audit, "record", down)
        with pytest.raises(RuntimeError, match="no audit"):
            ask(client, cluster.token(WHO))
    assert mapper.grants == {}

    def away(*a):
        raise EstateMapperError("away")

    monkeypatch.setattr(engine.services.estate_mapper, "publisher_token", away)
    assert ask(client, cluster.token(WHO)).status_code == 503


def test_pods_another_process_started_get_the_whole_idle_time(monkeypatch):
    class Kube:
        replicas = 0

        def _call(self, method, path, body=None):
            if method == "PATCH":
                self.replicas = body["spec"]["replicas"]
            return {"spec": {"replicas": self.replicas}}

    now = [1000.0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    kube = Kube()
    watcher = EstateMapperScale("valxel/estate-mapper", idle_s=900, kube=kube)
    now[0] += 5000
    assert watcher.idle(0) == 0
    kube.replicas = 1  # the API started one for a publisher
    now[0] += 60
    assert watcher.idle(0) == 1
    now[0] += 900
    assert watcher.idle(0) == 0
