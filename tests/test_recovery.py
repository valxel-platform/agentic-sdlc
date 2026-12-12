"""Recoveries (ADR 0016): the tool drives Recover. The workspace's Architecture group approves which
repos are read and then the domain map; each job gets a read-only token per org for its repos; the
tool writes Recover's drafts, creating the estate against that approval when there is more than one
domain."""

from __future__ import annotations

import time

import pytest
import yaml
from test_roadmap import gate, make

from valxel_sdlc import estate, provision_queue
from valxel_sdlc.integrations.github import StubGitHub
from valxel_sdlc.integrations.recover import RecoverClient, RecoverError, StubRecover, recover_client
from valxel_sdlc.roadmap import sequence


@pytest.fixture
def gov_root(tmp_path):
    import shutil
    from pathlib import Path

    root = tmp_path / "governance"
    shutil.copytree(Path(__file__).resolve().parents[1] / "examples" / "governance", root)
    return root


def idle(eng, timeout=30.0):
    end = time.monotonic() + timeout
    while eng.running and time.monotonic() < end:
        time.sleep(0.02)
    assert not eng.running


class Tokens:
    def __init__(self):
        self.asked = []

    def scoped(self, org, repositories, permissions):
        self.asked.append((org, sorted(repositories), dict(permissions)))
        return f"ghs_{org}"


def approve(eng, rid, gate_name, who="arch"):
    eng.decide(rid, gate(eng, rid, gate_name)["interrupt_id"], {"decision": "approve", "approver": who})
    idle(eng)
    eng.poke_now(rid)
    idle(eng)


REPOS = ["acme-orders/orders", "acme-orders/orders-web", "acme-pay/ledger"]


def test_a_recovery_reads_only_approved_repos_with_a_read_only_token_per_org(tmp_path, gov_root, monkeypatch):
    eng, svc = make(tmp_path, gov_root)
    svc.github.tokens = Tokens()
    monkeypatch.setenv("VALXEL_CONFIG_REPO", "acme/config")
    svc.github.files[("acme/config", "main", "config/registry.yaml")] = (
        svc.settings.config_dir / "registry.yaml"
    ).read_text()
    rid = eng.create_recovery(
        workspace="wrkspc-clinic", repos=REPOS, prefix="acme-", estate_org="acme-estate", created_by="asha"
    )
    assert rid == "ESTATE-RCV-1"
    g = gate(eng, rid, "repos")
    assert g["approvers"] == ["group:wrkspc-clinic/architecture"] and g["repos"] == REPOS
    assert svc.recover.credentials == []  # nothing read before the gate
    approve(eng, rid, "repos")
    assert svc.github.tokens.asked == [
        ("acme-orders", ["orders", "orders-web"], {"contents": "read"}),
        ("acme-pay", ["ledger"], {"contents": "read"}),
    ]
    assert svc.recover.credentials == [
        {"github.com/acme-orders": "ghs_acme-orders", "github.com/acme-pay": "ghs_acme-pay"}
    ]
    assert "ghs_" not in str(eng._state(rid))  # the tokens went to Recover, not into the thread
    g = gate(eng, rid, "domains")
    assert g["domains"] == ["orders", "pay"] and g["findings"] == [] and "acme-estate/estate-governance" in g["preview"]
    approve(eng, rid, "domains")
    v = eng.recovery_view(rid)
    assert v["status"] == "recorded", v["events"][-3:]
    assert [d["id"] for d in v["domains"]] == ["orders", "pay"] and v["estate_repo"] == "acme-estate/estate-governance"
    files = {p: c for (r, b, p), c in svc.github.files.items() if r == "acme-estate/estate-governance"}
    assert estate.parse_domain(files["domains/orders.yaml"])["level"] == "L0"
    assert estate.parse_domain(files["domains/orders.yaml"])["record_supports"] == "L1"
    assert estate.parse_domain(files["domains/cln.yaml"])["product"] == "CLN"  # the workspace's delivered domain
    assert yaml.safe_load(files["domains/pay/catalog.yaml"])["domain"] == "pay"
    assert estate.parse_estate(files["estate.yaml"])["architects"] == ["group:wrkspc-clinic/architecture"]
    reg = next(c for (r, b, p), c in svc.github.files.items() if r == "acme/config" and b != "main")
    assert "wrkspc-clinic: { estate: { org: acme-estate" in reg


def test_one_domain_and_no_estate_keeps_the_draft_with_the_recovery(tmp_path, gov_root):
    eng, svc = make(tmp_path, gov_root)
    rid = eng.create_recovery(workspace="wrkspc-new", repos=["acme-mono/monolith"], created_by="asha")
    approve(eng, rid, "repos")
    approve(eng, rid, "domains")
    v = eng.recovery_view(rid)
    assert v["status"] == "recorded" and v["record"] == {"kept": "with the recovery: one domain, no estate"}
    assert [d["id"] for d in v["domains"]] == ["acme-mono"] and not svc.github.prs


def test_an_estate_gets_the_recovered_map_and_keeps_its_owners_fields(tmp_path, gov_root):
    eng, svc = make(tmp_path, gov_root)
    svc.recover.repos["wrkspc-shared"] = ["acme-farm/fields"]  # already recovered once
    rid = eng.create_recovery(
        workspace="wrkspc-shared", repos=["acme-farm/crops", "acme-tools/barn"], prefix="acme-", created_by="asha"
    )
    approve(eng, rid, "repos")
    approve(eng, rid, "domains")
    files = {
        p: c
        for (r, b, p), c in svc.github.files.items()
        if r == "acme-estate/estate-governance" and b == f"valxel/{rid}"
    }
    farm = estate.parse_domain(files["domains/farm.yaml"])
    assert farm["product"] == "FARM" and farm["purpose"].startswith("Field records")  # the owners' fields
    assert [r["repo"] for r in farm["repos"]] == ["acme-farm/crops", "acme-farm/fields"]  # Recover's
    assert estate.parse_domain(files["domains/tools.yaml"])["level"] == "L0"
    assert eng.recovery_view(rid)["record"]["estate_pr"]


def test_nothing_is_read_when_the_repos_are_refused(tmp_path, gov_root):
    eng, svc = make(tmp_path, gov_root)
    rid = eng.create_recovery(workspace="wrkspc-new", repos=["acme-mono/monolith"], created_by="asha")
    eng.decide(rid, gate(eng, rid, "repos")["interrupt_id"], {"decision": "abort", "approver": "arch"})
    idle(eng)
    assert eng.recovery_view(rid)["status"] == "dropped" and svc.recover.credentials == []


def test_more_than_one_domain_without_an_estate_org_can_only_be_stopped(tmp_path, gov_root):
    eng, _ = make(tmp_path, gov_root)
    rid = eng.create_recovery(workspace="wrkspc-new", repos=REPOS, prefix="acme-", created_by="asha")
    approve(eng, rid, "repos")
    g = gate(eng, rid, "domains")
    assert g["allowed"] == ["abort"] and "naming estate_org" in g["findings"][0]


def test_a_failed_job_fails_the_recovery(tmp_path, gov_root):
    eng, svc = make(tmp_path, gov_root)
    rid = eng.create_recovery(workspace="wrkspc-new", repos=["acme-mono/monolith"], created_by="asha")
    real = svc.recover.start

    def failing(*a, **kw):
        job = real(*a, **kw)
        job.update(stage="failed", error="clone failed")
        return job

    svc.recover.start = failing
    approve(eng, rid, "repos")
    v = eng.recovery_view(rid)
    assert v["status"] == "failed" and "clone failed" in v["events"][-1]["detail"]


def test_a_recovery_names_repos_as_org_and_repo_and_needs_recover(tmp_path, gov_root):
    eng, svc = make(tmp_path, gov_root)
    with pytest.raises(ValueError, match="org/repo"):
        eng.create_recovery(workspace="w", repos=["https://github.com/acme/x"])
    with pytest.raises(ValueError, match="none given"):
        eng.create_recovery(workspace="w", repos=[])
    svc.recover = None
    with pytest.raises(RecoverError, match="isn't set up"):
        eng.create_recovery(workspace="w", repos=["a/b"])


# --------------------------------------------------------------------------- the worker


def test_the_worker_creates_an_estate_repo_only_against_an_approved_recovery(tmp_path, gov_root):
    eng, _ = make(tmp_path, gov_root)
    rid = eng.create_recovery(
        workspace="wrkspc-new", repos=REPOS, prefix="acme-", estate_org="acme-estate", created_by="asha"
    )
    req = {
        "kind": "estate_repo",
        "payload": {"workspace": "wrkspc-new", "repo": "acme-estate/estate-governance", "backed_by": rid},
    }
    assert provision_queue.check(eng, req) == f"{rid} has no approved domains gate"
    approve(eng, rid, "repos")
    eng.decide(rid, gate(eng, rid, "domains")["interrupt_id"], {"decision": "approve", "approver": "arch"})
    idle(eng)
    assert provision_queue.check(eng, req) == ""
    wrong = {**req, "payload": {**req["payload"], "repo": "evil/estate-governance"}}
    assert "isn't the estate" in provision_queue.check(eng, wrong)
    other = {**req, "payload": {**req["payload"], "workspace": "wrkspc-clinic"}}
    assert "isn't the estate" in provision_queue.check(eng, other)
    assert "no thread" in provision_queue.check(eng, {**req, "payload": {**req["payload"], "backed_by": ""}})
    shared = {**req, "payload": {**req["payload"], "workspace": "wrkspc-shared"}}
    assert provision_queue.check(eng, shared) == "wrkspc-shared has an estate already"


def test_a_feature_or_program_never_backs_an_estate_repo(tmp_path, gov_root):
    eng, _ = make(tmp_path, gov_root)
    pid = eng.create_program(
        workspace="wrkspc-shared", title="x y z", request="one two three", changes=[{"domain": "farm", "what": "a b c"}]
    )
    req = {
        "kind": "estate_repo",
        "payload": {"workspace": "wrkspc-new", "repo": "o/estate-governance", "backed_by": pid},
    }
    assert "only a recovery or an inception" in provision_queue.check(eng, req)


# --------------------------------------------------------------------------- inception's second domain


def test_an_inception_naming_the_estate_org_creates_the_estate_with_its_product(tmp_path, gov_root):
    from valxel_sdlc.inception import Vision, setup

    eng, svc = make(tmp_path, gov_root)
    v = Vision(
        name="Pharmacy",
        org="acme-pharmacy",
        vision="Prescriptions",
        workspace="wrkspc-clinic",
        estate_org="acme-estate",
    )
    assert eng.create_inception(v, created_by="founder", background=True).startswith("INCEPTION-PRD-")
    idle(eng)
    brief = "\n".join(
        [
            "# Pharmacy",
            "",
            "## Product",
            "",
            "- Id: PHA",
            "- Org: acme-pharmacy",
            "- Repo prefix: pha-",
            "",
            "## Data class",
            "",
            "- phi: patient records",
        ]
    )
    svc.github = StubGitHub()
    res = setup.run(
        svc,
        v,
        brief=brief,
        architecture="",
        roadmap="",
        approved_by="council",
        thread_id="INCEPTION-PRD-1",
        config_repo="",
    )
    steps = {s["step"]: s for s in res["steps"]}
    assert steps["estate"]["ok"], steps["estate"]
    files = {p: c for (r, b, p), c in svc.github.files.items() if r == "acme-estate/estate-governance"}
    assert estate.parse_domain(files["domains/pha.yaml"])["product"] == "PHA"
    assert estate.parse_domain(files["domains/cln.yaml"])["product"] == "CLN"
    assert estate.parse_estate(files["estate.yaml"])["architects"] == ["group:wrkspc-clinic/architecture"]
    assert steps["registry_pr"]["line"].endswith("workspace: wrkspc-clinic, domain: pha }")


def test_the_worker_backs_an_estate_with_an_approved_product_gate(tmp_path, gov_root):
    eng, _ = make(tmp_path, gov_root)
    v = {"workspace": "wrkspc-clinic", "estate_org": "acme-estate"}
    eng._state = lambda tid: {"vision": v, "gate_decisions": [{"gate": "product", "decision": "approve"}]}
    req = {
        "kind": "estate_repo",
        "payload": {
            "workspace": "wrkspc-clinic",
            "repo": "acme-estate/estate-governance",
            "backed_by": "INCEPTION-PRD-4",
        },
    }
    assert provision_queue.check(eng, req) == ""
    v["estate_org"] = ""
    assert "isn't the estate" in provision_queue.check(eng, req)


# --------------------------------------------------------------------------- programs from plans, the check


def test_a_program_takes_its_steps_from_recovers_plan(tmp_path, gov_root):
    eng, _ = make(tmp_path, gov_root)
    pid = eng.create_program(
        workspace="wrkspc-shared",
        title="Rebuild farm",
        request="The farm domain, rebuilt",
        plans=[{"domain": "farm", "program": "farm-2027"}],
    )
    from test_roadmap import gate as g

    packet = g(eng, pid, "g1p")
    assert [s["id"] for s in packet["steps"]] == ["farm-01-skeleton", "farm-02-core"]  # the outline one waits
    assert packet["waves"] == [["farm-01-skeleton"], ["farm-02-core"]]


def test_steps_from_a_plan_leave_out_what_needs_an_outline_package():
    plan = {
        "packages": [
            {"id": "d-01-a", "capabilities": ["d#a"]},
            {"id": "d-02-b", "capabilities": ["d#b"], "depends_on": ["d-09-z"]},
            {"id": "d-03-c", "depends_on": ["d-02-b"]},
            {"id": "d-09-z", "status": "outline"},
        ]
    }
    assert [s["id"] for s in sequence.steps_from_plan("d", plan)] == ["d-01-a"]


def test_a_raised_domain_with_no_product_needs_setup(services, gov_root):
    (gov_root / "acme-estate" / "estate-governance" / "domains" / "legacy.yaml").write_text(
        "id: legacy\norganization: acme-legacy\nlevel: L2\n"
    )
    from valxel_sdlc.governance.sources import LocalSource

    services.governance.source = LocalSource(gov_root)
    found = estate.check(services)
    assert [(f["kind"], f["domain"]) for f in found] == [("needs_setup", "legacy")]
    d = estate.read_estate(services, "wrkspc-shared")["domains"][1]
    assert d["org"] == "acme-legacy" and "organization" not in d  # Recover's older field name, read as org


# --------------------------------------------------------------------------- the client


def test_the_client_names_the_workspace_and_uses_the_tools_key():
    import httpx

    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(202, json={"job_id": "j1", "stage": "queued"})

    c = RecoverClient("https://recover.example", "k" * 32, transport=httpx.MockTransport(handler))
    assert c.start("wrkspc-a", ["acme/x"], {"github.com/acme": "t"})["job_id"] == "j1"
    r = seen[0]
    assert r.headers["X-Valxel-Workspace"] == "wrkspc-a" and r.headers["Authorization"] == "Bearer " + "k" * 32
    import json as _json

    body = _json.loads(r.content)
    assert body["scope"] == [{"repo": "https://github.com/acme/x.git"}] and body["credentials"] == {
        "github.com/acme": "t"
    }
    with pytest.raises(RecoverError, match="https"):
        RecoverClient("http://evil.example", "k")


def test_recover_is_the_stub_in_stub_mode_and_needs_its_key_when_configured(monkeypatch):
    assert isinstance(recover_client({}, stub=True), StubRecover)
    assert recover_client({}) is None
    with pytest.raises(RecoverError, match="secret store"):
        recover_client({"VALXEL_RECOVER_URL": "https://recover.example"})
    assert isinstance(
        recover_client({"VALXEL_RECOVER_URL": "https://recover.example", "VALXEL_RECOVER_API_KEY": "k" * 32}),
        RecoverClient,
    )


# --------------------------------------------------------------------------- the API


@pytest.fixture
def client(engine):
    from fastapi.testclient import TestClient
    from test_api import SECRET

    from valxel_sdlc.api.app import create_app
    from valxel_sdlc.web.auth import AuthConfig

    with TestClient(create_app(engine, auth=AuthConfig(mode="dev", secret=SECRET), web_dist=None)) as c:
        yield c


def test_only_a_workspaces_admin_starts_a_recovery(client, engine):
    from test_api import sign_in

    body = {"workspace": "wrkspc-clinic", "repos": ["acme-orders/orders"]}
    sign_in(client, "stranger", orgs=["acme-farm"])
    assert client.post("/api/recoveries", json=body).status_code == 404
    assert client.get("/api/recoveries").json() == []
    ws = engine.services.workspaces
    for login, role in (("meg", "member"), ("ada", "admin")):
        _, token = ws.invite("wrkspc-clinic", {"github_login": login}, role=role, actor="t")
        ws.accept("wrkspc-clinic", token, login=login)
    sign_in(client, "meg")
    r = client.post("/api/recoveries", json=body)
    assert r.status_code == 403 and "admins" in r.json()["detail"]
    sign_in(client, "ada")  # an admin (a dev sign-in counts as a passkey one)
    r = client.post("/api/recoveries", json=body)
    assert r.status_code == 201, r.text
    rid = r.json()["recovery_id"]
    assert client.post("/api/recoveries", json={**body, "repos": ["not a repo"]}).status_code == 422
    assert [x["id"] for x in client.get("/api/recoveries").json()] == [rid]  # a member sees it
    assert client.get(f"/api/recoveries/{rid}").json()["repos"] == ["acme-orders/orders"]
    sign_in(client, "stranger", orgs=["acme-farm"])
    assert client.get(f"/api/recoveries/{rid}").status_code == 404
