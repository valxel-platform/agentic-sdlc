"""The inception thread: the product council's brief gate and product gate, and the setup that
records an approved product as pull requests."""

from __future__ import annotations

import time

import pytest
import yaml
from fastapi.testclient import TestClient

from test_api import SECRET, sign_in, wait_idle
from valxel_sdlc.api.app import create_app
from valxel_sdlc.governance.errors import GovernanceError
from valxel_sdlc.governance.manifest import parse_manifest
from valxel_sdlc.inception import setup
from valxel_sdlc.web.auth import AuthConfig

COUNCIL = ["valxel-platform/product-council"]
BODY = {"name": "Aqua Watch", "org": "acme-water",
        "vision": "Small farms lose crops because nobody sees soil moisture until too late. Alert the manager's phone.",
        "goals": ["Fewer dry-field incidents (measure: under 2 a month per farm)",
                  "Less water used (measure: 15% less per hectare)"],
        "users": ["Farm managers: out in the fields on a phone"], "budget_usd": 1500}


@pytest.fixture
def client(engine):
    app = create_app(engine, auth=AuthConfig(mode="dev", secret=SECRET), web_dist=None)
    with TestClient(app) as c:
        yield c


def decide(client, engine, tid, decision, **extra):
    v = wait_idle(engine, tid)
    [item] = [p for p in v["pending"] if p["type"] == "gate"]
    r = client.post(f"/api/features/{tid}/decisions/{item['interrupt_id']}", json={"decision": decision, **extra})
    assert r.status_code == 202, r.text
    return item


def test_only_starters_begin_and_only_the_council_decides(client, engine):
    sign_in(client, "priya", orgs=["acme-farm"])
    assert client.post("/api/inceptions", json=BODY).status_code == 403
    sign_in(client, "lead", teams=COUNCIL)
    tid = client.post("/api/inceptions", json=BODY).json()["feature_id"]
    assert tid == "INCEPTION-PRD-1"
    v = wait_idle(engine, tid)
    [gate] = v["pending"]
    assert gate["gate"] == "brief" and gate["approvers"] == COUNCIL and "# Product brief: Aqua Watch" in gate["preview"]
    assert v["kind"] == "inception" and v["status"] == "brief_gate" and v["architecture"] == ""
    sign_in(client, "priya", orgs=["acme-farm"])
    r = client.post(f"/api/features/{tid}/decisions/{gate['interrupt_id']}", json={"decision": "approve"})
    assert r.status_code == 403
    assert [i["id"] for i in client.get("/api/inceptions").json()] == [tid]


def test_two_gates_then_setup_opens_the_pull_requests(client, engine, services, monkeypatch):
    monkeypatch.setenv("VALXEL_REGISTRY_REPO", "valxel-platform/sdlc-register")
    sign_in(client, "lead", teams=COUNCIL)
    tid = client.post("/api/inceptions", json=BODY).json()["feature_id"]
    decide(client, engine, tid, "revise", feedback="Name agronomists as users too")
    v = wait_idle(engine, tid)
    assert any(e["node"] == "brief_gate" and e["kind"] == "revise" for e in v["events"])
    assert v["status"] == "brief_gate"
    decide(client, engine, tid, "approve")
    item = decide(client, engine, tid, "approve")
    assert item["gate"] == "product" and item["monthly_usd"] == {"dev": 5.0, "staging": 5.0, "production": 15.0}
    assert item["capacity"]["tier"] == 3 and item["capacity"]["stages"]["pilot"]["monthly_usd"] > 0
    assert "# Product architecture" in item["preview"] and "# Roadmap" in item["preview"]
    v = wait_idle_status(engine, tid, "set_up")
    s = v["setup"]
    assert s["ok"] and s["product_id"] == "AW" and s["governance_repo"] == "acme-water/aw-governance"
    gh = services.github
    files = {path for (repo, branch, path) in gh.files if repo == "acme-water/aw-governance"}
    # The product's security repo, beside its governance repo: private, from the platform's template.
    assert gh.repos["acme-water/aw-security"]["created"]["template"] == "valxel-platform/template-security"
    assert gh.repos["acme-water/aw-security"]["created"]["private"] is True
    assert {"product.yaml", "constitution.md", "roadmap/goals.yaml", "roadmap/initiatives/AW-INI-1.md",
            "architecture/product-architecture.md", "runtime/capacity.yaml"} <= files
    # Its own contracts, starting from the platform's: the product changes them from here on.
    assert {"contracts/events/product.events.v1.schema.json", "contracts/events/product.flag_cohorts.v1.schema.json"} <= files
    registry = gh.files[("valxel-platform/sdlc-register", "valxel/register-aw", "registry.yaml")]
    assert "AW: { kind: product, org: acme-water, repo: aw-governance" in registry
    assert [st["step"] for st in s["steps"]] == ["governance_repo", "security_repo", "governance_pr", "registry_pr",
                                                 "data_planes", "telemetry_pr",
                                                 "environments", "teams"]
    # The planes wait for the product's AWS accounts; the environments for the planes.
    by = {st["step"]: st for st in s["steps"]}
    assert by["data_planes"]["waiting"] and by["environments"]["waiting"] == ["aw-nonprod", "aw-prod"]
    assert by["telemetry_pr"]["skipped"]  # no infrastructure repo here either
    import yaml

    manifest = yaml.safe_load(gh.files[("acme-water/aw-governance", "valxel/inception", "product.yaml")])
    assert manifest["runtime"]["stage"] == "pilot" and manifest["runtime"]["data_planes"]["production"] == "aw-prod"


def wait_idle_status(engine, tid, status, timeout=10.0):
    import time

    end = time.time() + timeout
    while time.time() < end:
        v = engine.view(tid)
        if tid not in engine.running and v["status"] == status:
            return v
        time.sleep(0.02)
    raise TimeoutError(f"{tid} never reached {status}")


def test_dropping_at_the_brief_gate_writes_nothing(client, engine, services):
    sign_in(client, "lead", teams=COUNCIL)
    tid = client.post("/api/inceptions", json=BODY).json()["feature_id"]
    decide(client, engine, tid, "abort", feedback="Not this year")
    v = wait_idle_status(engine, tid, "dropped")
    assert v["architecture"] == "" and not v["setup"]
    assert not [k for k in services.github.files if k[0] == "acme-water/aw-governance"]


def test_an_existing_product_gets_one_pull_request(client, engine, services):
    sign_in(client, "lead", teams=COUNCIL, orgs=["acme-farm"])
    tid = client.post("/api/inceptions", json={**BODY, "name": "Farm app", "org": "", "product_id": "FARM"}).json()["feature_id"]
    decide(client, engine, tid, "approve")
    decide(client, engine, tid, "approve")
    s = wait_idle_status(engine, tid, "set_up")["setup"]
    assert [st["step"] for st in s["steps"]] == ["governance_pr"] and s["governance_repo"] == "acme-farm/farm-governance"
    files = {path for (repo, branch, path) in services.github.files if repo == "acme-farm/farm-governance"
             and branch == setup.BRANCH}
    assert "architecture/product-architecture.md" in files and "product.yaml" not in files


def test_the_records_setup_writes_load_as_a_product(services):
    from valxel_sdlc.config import RegistryEntry, RepoPointer
    from valxel_sdlc.inception import Vision
    from valxel_sdlc.inception.run import run

    v = Vision(name="Aqua Watch", org="acme-water", vision="Alert farm managers when fields run dry.",
               goals=["Fewer dry fields (measure: under 2 a month)"], users=["Farm managers"], budget_usd=1500)
    [b] = run(services, v)
    a, r = run(services, v, brief=b.text)
    files = setup.governance_files(v, b.text, a.text, r.text, "lead")
    s = services.settings
    entry = RegistryEntry(product_id="AW", governance=RepoPointer(org="acme-water", repo="aw-governance", ref="main"),
                          data_class="general", workspace="wrkspc-aw", kind="product")
    product, _ = parse_manifest(files["product.yaml"], entry, s.limits, {**s.registry, "AW": entry}, s.tools,
                                s.quality, s.repos)
    assert product.repo_prefix == "aw-" and product.approvers["g4"] == ["acme-water/architects"]
    assert yaml.safe_load(files["roadmap/goals.yaml"])["goals"][0]["id"] == "GOAL-AW-1"
    assert "goal: GOAL-AW-1" in files["roadmap/initiatives/AW-INI-1.md"]
    text = "products:\n  FARM: { kind: product }\n\nother: 1\n"
    once = setup.add_to_registry(text, setup.registry_line(b.text))
    assert once.index("  AW:") < once.index("other: 1") and setup.add_to_registry(once, setup.registry_line(b.text)) == once


def test_a_feature_can_build_on_the_founding_decisions(services):
    """Inception's ADRs reach the record later designs read: citing one is no longer a finding."""
    from types import SimpleNamespace as NS

    from valxel_sdlc.inception import Vision
    from valxel_sdlc.inception.run import run
    from valxel_sdlc.knowledge import design_review, render
    from valxel_sdlc.knowledge.sources import GovernanceArchitecture

    v = Vision(name="Aqua Watch", org="acme-water", vision="Alert farm managers when fields run dry.",
               goals=["Fewer dry fields (measure: under 2 a month)"], users=["Farm managers"], budget_usd=1500)
    [b] = run(services, v)
    a, r = run(services, v, brief=b.text)
    files = setup.governance_files(v, b.text, a.text, r.text, "lead")

    src = NS(resolve=lambda *_: "abc1234", read=lambda o, repo, path, sha, optional=False: files.get(path),
             list=lambda o, repo, d, sha: sorted(p for p in files if p.startswith(d + "/")))
    gov = NS(org="acme-water", repo="aw-governance", ref="main", full_name="acme-water/aw-governance")
    source = GovernanceArchitecture(NS(governance=NS(source=src), settings=NS(entry=lambda _: NS(governance=gov))))
    pack = {"architecture": source.collect(NS(product=NS(product_id="AW"), dependencies={}), {})}

    assert [x["id"] for x in pack["architecture"]["adrs"]] == ["ADR-AW-1", "ADR-AW-2"]
    record = files["architecture/decisions/ADR-AW-1.md"]
    assert "## Alternatives\n\nDynamoDB\n" in record and "one relational store to back up" in record
    assert "ADR-AW-1 (accepted): keep records in Postgres" in render(pack) and "NFR-1" in render(pack)
    hld = "# HLD: x\n## Builds on\n- ADR-AW-1: keep records in Postgres\n## ADRs\n- ADR-AW-FEAT-1-1: y\n"
    assert design_review(hld, pack)["findings"] == []


def test_an_existing_products_decisions_are_never_written_over(services):
    from valxel_sdlc.inception import Vision, checks, formats
    from valxel_sdlc.inception.run import context_for, run

    v = Vision(name="Clinic", org="acme-clinic", vision="Patients book their own visits.", product_id="CLN",
               goals=["Fewer calls (measure: under 20 a day)"], users=["Patients"], budget_usd=1500, existing=True)
    [b] = run(services, v)
    ctx = context_for(services, v, "architecture", brief=b.text)
    assert "ADR-CLN-0001" in ctx["adr_ids"]
    a, r = run(services, v, brief=b.text)
    new = [x["id"] for x in formats.adrs(a.text)]
    assert not set(new) & set(ctx["adr_ids"])
    files = setup.governance_files(v, b.text, a.text, r.text, "lead")
    assert f"architecture/decisions/{new[0]}.md" in files and "architecture/overview.md" not in files
    reused = a.text.replace(new[0] + ":", "ADR-CLN-0001:")
    assert "ADR-CLN-0001 is already used: give this decision the next free number" in checks.architecture(reused, ctx)


def test_an_adr_line_splits_into_its_parts():
    from valxel_sdlc.inception.formats import adr_parts

    full = "use X (fast) (alternatives: Y; Z (old); consequences: cost)"
    assert adr_parts(full) == ("use X (fast)", "Y; Z (old)", "cost")
    assert adr_parts("use X (alternatives: Y).") == ("use X", "Y", "")
    assert adr_parts("use X, alternatives: Y") == ("use X, alternatives: Y", "", "")


def existing_farm(client, engine):
    """An inception for the existing FARM product, waiting at its product gate."""
    sign_in(client, "lead", teams=COUNCIL, orgs=["acme-farm"])
    body = {**BODY, "name": "Farm app", "org": "", "product_id": "FARM"}
    tid = client.post("/api/inceptions", json=body).json()["feature_id"]
    decide(client, engine, tid, "approve")
    wait_idle(engine, tid)
    return tid


def test_a_decision_recorded_after_the_draft_sends_the_plan_back(client, engine, services, monkeypatch):
    from valxel_sdlc.inception import formats

    tid = existing_farm(client, engine)
    real = setup.recorded_decisions
    monkeypatch.setattr(setup, "recorded_decisions", lambda *a: real(*a) | {"ADR-FARM-1"})
    decide(client, engine, tid, "approve")
    v = wait_idle(engine, tid)
    assert [p["gate"] for p in v["pending"]] == ["product"]  # it asks again, with the decisions renumbered
    ids = [a["id"] for a in formats.adrs(v["architecture"])]
    assert ids and "ADR-FARM-1" not in ids
    assert not [k for k in services.github.files if k[1] == setup.BRANCH]  # nothing was written
    decide(client, engine, tid, "approve")
    wait_idle_status(engine, tid, "set_up")
    written = {path for (_, branch, path) in services.github.files if branch == setup.BRANCH}
    assert "architecture/decisions/ADR-FARM-2.md" in written and "architecture/decisions/ADR-FARM-1.md" not in written


def test_an_unreadable_record_stops_setup_and_can_be_resumed(client, engine, services, monkeypatch):
    tid = existing_farm(client, engine)
    real = setup.recorded_decisions

    def unreadable(*_):
        raise GovernanceError("GitHub 502 reading the record")

    monkeypatch.setattr(setup, "recorded_decisions", unreadable)
    decide(client, engine, tid, "approve")
    end = time.time() + 20
    while time.time() < end and not (engine.errors.get(tid) and tid not in engine.running):
        time.sleep(0.02)
    assert "502" in str(engine.errors.get(tid))
    assert not [k for k in services.github.files if k[1] == setup.BRANCH]
    monkeypatch.setattr(setup, "recorded_decisions", real)
    engine.resume(tid)
    wait_idle_status(engine, tid, "set_up")
    assert [k for k in services.github.files if k[1] == setup.BRANCH]


def test_an_unreadable_record_never_passes_for_an_empty_one(services, monkeypatch):
    from valxel_sdlc.inception import Vision
    from valxel_sdlc.inception.run import context_for

    def unreadable(*_, **__):
        raise GovernanceError("GitHub 502 reading the record")

    v = Vision(name="Clinic", org="acme-clinic", vision="x", product_id="CLN", existing=True)
    plat = {"catalog": {}, "capacity": None}
    monkeypatch.setattr(services.governance.source, "list", unreadable)
    with pytest.raises(GovernanceError):
        context_for(services, v, "architecture", plat=plat)
