"""Programs (ADR 0016): an initiative across a workspace's domains. The estate's architects approve it
at G1-P; each domain accepts or declines its share at its own G0; a wave's releases launch together
after one portfolio release gate, and are rolled back together."""

from __future__ import annotations

import time

import pytest
from test_roadmap import gate, make

from valxel_sdlc import estate
from valxel_sdlc.roadmap import sequence
from valxel_sdlc.roadmap.record import parse_initiative, parse_program, program_path, read_programs, render_program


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
    assert not eng.running, f"still running: {eng.running}"


# --------------------------------------------------------------------------- sequencing


def test_a_breaking_contract_change_expands_then_migrates_then_contracts():
    steps = sequence.steps_from([{"domain": "farm", "what": "Crop plans on the new orders"}],
                                [{"contract": "orders-api", "provider": "shop", "consumers": ["farm", "pay"],
                                  "breaking": True, "what": "orders v2"}])
    assert [(s["id"], s["kind"], s["needs"]) for s in steps] == [
        ("farm", "change", []),
        ("shop-expand-orders-api", "expand", []),
        ("farm-migrate-orders-api", "migrate", ["shop-expand-orders-api"]),
        ("pay-migrate-orders-api", "migrate", ["shop-expand-orders-api"]),
        ("shop-contract-orders-api", "contract", ["farm-migrate-orders-api", "pay-migrate-orders-api"])]
    assert sequence.waves(steps) == [["farm", "shop-expand-orders-api"],
                                     ["farm-migrate-orders-api", "pay-migrate-orders-api"],
                                     ["shop-contract-orders-api"]]
    assert sequence.waves(steps, {"farm", "shop-expand-orders-api"})[0] == ["farm-migrate-orders-api",
                                                                             "pay-migrate-orders-api"]


def test_an_additive_change_ships_before_its_consumers_use_it():
    steps = sequence.steps_from([], [{"contract": "Stock events", "provider": "shop", "consumers": ["farm"]}])
    assert [(s["id"], s["needs"]) for s in steps] == [("shop-stock-events", []),
                                                      ("farm-use-stock-events", ["shop-stock-events"])]


def test_order_errors_are_refused():
    with pytest.raises(sequence.SequenceError, match="need each other"):
        sequence.waves([{"id": "a", "domain": "x", "needs": ["b"]}, {"id": "b", "domain": "y", "needs": ["a"]}])
    with pytest.raises(sequence.SequenceError, match="isn't a step"):
        sequence.waves([{"id": "a", "domain": "x", "needs": ["zz"]}])
    with pytest.raises(sequence.SequenceError, match="has no change"):
        sequence.steps_from([{"domain": "farm", "needs": ["shop"]}], [])
    with pytest.raises(sequence.SequenceError, match="twice"):
        sequence.waves([{"id": "a", "domain": "x"}, {"id": "a", "domain": "y"}])


def test_dropping_a_step_drops_what_needs_it():
    steps = sequence.steps_from([], [{"contract": "c", "provider": "shop", "consumers": ["farm"], "breaking": True}])
    left = sequence.without(steps, {"shop-expand-c"})
    assert left == []
    assert [s["id"] for s in sequence.without(steps, {"shop-contract-c"})] == ["shop-expand-c", "farm-migrate-c"]


def test_a_contract_store_checks_a_waves_contract_steps(services):
    assert sequence.check_wave(services, [{"id": "x", "contract": "c"}]) == []  # none connected: the order only

    class Store:
        def check_step(self, step):
            return ["breaks 2 consumers"] if step["kind"] == "contract" else []

    services.contracts = Store()
    assert sequence.check_wave(services, [{"id": "s", "kind": "contract", "contract": "c"},
                                          {"id": "t", "kind": "change", "contract": ""}]) == ["s: breaks 2 consumers"]


# --------------------------------------------------------------------------- the record


def test_a_program_record_round_trips_and_is_read_from_the_estate(tmp_path, gov_root):
    _eng, svc = make(tmp_path, gov_root)
    prog = {"id": "ESTATE-PRG-1", "title": "Checkout v2", "workspace": "wrkspc-shared", "status": "approved",
            "steps": sequence.steps_from([{"domain": "farm", "what": "x"}], []), "waves": [["farm"]],
            "children": {"farm": "FARM-INI-1"}, "outcome": "Faster checkout", "approved_by": "arch"}
    text = render_program(prog)
    back = parse_program(text, program_path("ESTATE-PRG-1"))
    assert {k: back[k] for k in ("id", "title", "workspace", "status", "waves", "children", "approved_by")} == {
        k: prog[k] for k in ("id", "title", "workspace", "status", "waves", "children", "approved_by")}
    assert back["scope"] == "portfolio" and back["steps"][0]["id"] == "farm" and back["outcome"] == "Faster checkout"
    (gov_root / "acme-estate" / "estate-governance" / program_path("ESTATE-PRG-1")).write_text(text)
    assert [p["id"] for p in read_programs(svc, "wrkspc-shared")["programs"]] == ["ESTATE-PRG-1"]
    assert read_programs(svc, "wrkspc-clinic") == {"repo": "", "sha": "", "programs": []}


def test_an_initiative_names_its_program():
    text = "---\nid: FARM-INI-1\ntitle: x\nprogram: ESTATE-PRG-1\nscope: galaxy\n---\n# x\n"
    i = parse_initiative(text)
    assert i["program"] == "ESTATE-PRG-1" and i["scope"] == "product"


# --------------------------------------------------------------------------- the thread


def start(eng, **kw):
    args = {"workspace": "wrkspc-shared", "title": "Checkout v2", "request": "One checkout for crops and goods",
            "changes": [{"domain": "farm", "what": "Sell crop boxes in checkout"},
                        {"domain": "shop", "what": "Take crop boxes in the cart"}], "created_by": "maria"} | kw
    return eng.create_program(**args)


def test_a_program_needs_an_estate_and_a_plan_that_can_be_ordered(tmp_path, gov_root):
    eng, _svc = make(tmp_path, gov_root)
    with pytest.raises(estate.EstateError, match="has no estate"):
        start(eng, workspace="wrkspc-clinic")
    with pytest.raises(sequence.SequenceError, match="at least one"):
        start(eng, changes=[])
    with pytest.raises(sequence.SequenceError, match="has no change"):
        start(eng, changes=[{"domain": "farm", "needs": ["shop"]}])


def test_the_estates_architects_approve_a_program_at_g1p(tmp_path, gov_root):
    eng, _svc = make(tmp_path, gov_root)
    pid = start(eng)
    assert pid == "ESTATE-PRG-1"
    g = gate(eng, pid, "g1p")
    assert g["approvers"] == ["acme-estate/architects"] and g["findings"] == []
    assert g["allowed"] == ["approve", "retry", "abort"] and "Wave 1:" in g["preview"]
    assert eng.program_summaries(["wrkspc-shared"])[0]["status"] == "awaiting_approval"
    assert eng.program_summaries(["wrkspc-clinic"]) == []


def test_a_domain_missing_from_the_map_or_at_l0_can_only_be_retried_or_stopped(tmp_path, gov_root):
    eng, _ = make(tmp_path, gov_root)
    (gov_root / "acme-estate" / "estate-governance" / "domains" / "legacy.yaml").write_text(
        "id: legacy\nname: Legacy\norg: acme-legacy\n")  # at L0: no product
    pid = start(eng, changes=[{"domain": "legacy", "what": "x"}, {"domain": "garden", "what": "y"}])
    g = gate(eng, pid, "g1p")
    assert g["allowed"] == ["retry", "abort"]
    assert any("legacy is at L0" in f for f in g["findings"]) and any("garden isn't in" in f for f in g["findings"])
    eng.decide(pid, g["interrupt_id"], {"decision": "abort", "approver": "arch"})
    assert eng.view(pid)["status"] == "dropped"


def _approve_children(eng, pid, decline=()):
    idle(eng)
    v = eng.program_view(pid)
    for st in v["steps"]:
        if st["where"] != "this wave":
            continue
        g0 = next(p for p in eng.pending(st["initiative"]) if p.get("gate") == "g0")
        d = "abort" if st["id"] in decline else "approve"
        eng.decide(st["initiative"], g0["interrupt_id"], {"decision": d, "approver": f"po-{st['product_id']}"})
    idle(eng)
    eng.poke_now(pid)
    idle(eng)


def test_each_domain_is_asked_for_its_share_and_a_decline_goes_to_the_architects(tmp_path, gov_root):
    eng, svc = make(tmp_path, gov_root)
    pid = start(eng)
    eng.decide(pid, gate(eng, pid, "g1p")["interrupt_id"], {"decision": "approve", "approver": "arch"})
    idle(eng)
    v = eng.program_view(pid)
    assert {s["id"]: s["initiative"] for s in v["steps"]} == {"farm": "FARM-INI-1", "shop": "SHOP-INI-1"}
    assert eng.initiative_summaries("FARM")[0]["program"] == pid
    rec = svc.github.files[("acme-estate/estate-governance", f"valxel/{pid}", program_path(pid))]
    assert parse_program(rec)["status"] == "approved" and parse_program(rec)["approved_by"] == "arch"
    _approve_children(eng, pid, decline={"shop"})
    g = gate(eng, pid, "replan")
    assert g["declined"] == ["shop"] and g["would_drop"] == ["shop"] and g["approvers"] == ["acme-estate/architects"]
    eng.decide(pid, g["interrupt_id"], {"decision": "drop", "approver": "arch"})
    idle(eng)
    v = eng.program_view(pid)
    assert [s["id"] for s in v["steps"]] == ["farm"]
    assert [p["wait"] for p in v["pending"]] == ["program_ready"]  # farm accepted: waiting for its release
    # FARM's initiative, once recorded, names the program and launches with it.
    ini = next(c for (r, b, p), c in svc.github.files.items() if p == "roadmap/initiatives/FARM-INI-1.md")
    assert parse_initiative(ini)["program"] == pid and parse_initiative(ini)["release_model"] == "launch"


def _ship_dark(eng, iid):
    """Start every candidate of a child initiative and drive its features to production, dark."""
    v = eng.view(iid)
    eng.start_candidates(iid, list(range(len(v["candidates"]))), order="together", by="po")
    idle(eng)
    for f in [f["feature_id"] for f in eng.feature_summaries(iid.split("-", 1)[0]) if f.get("initiative_id") == iid]:
        eng.auto_drive(f)
        idle(eng)


def test_a_waves_releases_launch_together_after_one_portfolio_release_gate(tmp_path, gov_root):
    eng, svc = make(tmp_path, gov_root)
    pid = start(eng)
    eng.decide(pid, gate(eng, pid, "g1p")["interrupt_id"], {"decision": "approve", "approver": "arch"})
    _approve_children(eng, pid)
    for iid in ("FARM-INI-1", "SHOP-INI-1"):
        _ship_dark(eng, iid)
    rels = {iid: eng.initiative_release(iid, create=False)["id"] for iid in ("FARM-INI-1", "SHOP-INI-1")}
    for rid in rels.values():  # each release waits for the program, not its own approvers
        assert [p.get("wait") for p in eng.pending(rid)] == ["program_release"], eng.view(rid)["events"][-3:]
    eng.poke_now(pid)
    idle(eng)
    g = gate(eng, pid, "program_release")
    assert g["lane"] == "FARM" and g["approvers"] == ["acme-farm/release-managers"]
    assert g["releases"] == rels
    eng.decide(pid, g["interrupt_id"], {"decision": "approve", "approver": "rm-farm"})
    g = gate(eng, pid, "program_release")
    assert g["lane"] == "SHOP"
    eng.decide(pid, g["interrupt_id"], {"decision": "approve", "approver": "rm-shop"})
    idle(eng)
    for _ in range(3):  # the releases turn their flags on; the program sees them shipped
        for rid in rels.values():
            eng.poke_now(rid)
        eng.poke_now(pid)
        idle(eng)
    for rid in rels.values():
        r = eng.view(rid)
        assert r["status"] == "shipped", r["events"][-3:]
        assert [g["approver"] for g in r["gate_decisions"] if g["gate"] == "release"] == ["rm-farm, rm-shop"]
    v = eng.program_view(pid)
    assert v["status"] == "done" and v["shipped"] == ["farm", "shop"]
    rec = parse_program(svc.github.files[("acme-estate/estate-governance", f"valxel/{pid}", program_path(pid))])
    assert rec["status"] == "done"
    # Rolled back together: every flag of the wave off, in both products, each change recorded.
    off = eng.program_roll_back(pid, {i: r for i, r in rels.items()})
    assert {o.split(":")[0] for o in off} == {"FARM", "SHOP"}
    for rid in rels.values():
        pid_ = rid.split("-", 1)[0]
        for key in (eng.view(rid).get("flags") or {}).values():
            assert svc.flags.get(pid_, key) is False


def test_a_stopped_portfolio_release_cancels_every_domains_release(tmp_path, gov_root):
    eng, _ = make(tmp_path, gov_root)
    pid = start(eng)
    eng.decide(pid, gate(eng, pid, "g1p")["interrupt_id"], {"decision": "approve", "approver": "arch"})
    _approve_children(eng, pid)
    for iid in ("FARM-INI-1", "SHOP-INI-1"):
        _ship_dark(eng, iid)
    rels = [eng.initiative_release(iid, create=False)["id"] for iid in ("FARM-INI-1", "SHOP-INI-1")]
    eng.poke_now(pid)
    idle(eng)
    eng.decide(pid, gate(eng, pid, "program_release")["interrupt_id"],
               {"decision": "abort", "approver": "rm-farm", "feedback": "not this week"})
    idle(eng)
    assert eng.view(pid)["status"] == "dropped"
    for rid in rels:  # woken by the program stopping, not by the watcher's tick
        assert eng.view(rid)["status"] == "cancelled"


def test_a_release_that_stops_after_launch_rolls_the_wave_back(tmp_path, gov_root):
    eng, _svc = make(tmp_path, gov_root)
    packet = {"wait": "program_launched", "releases": {"FARM-INI-1": "FARM-REL-1", "SHOP-INI-1": "SHOP-REL-1"}}
    states = {"FARM-REL-1": {"status": "shipped"}, "SHOP-REL-1": {"status": "approved"}}
    eng._state = lambda tid: states.get(tid, {})
    assert eng._program_waits(packet) is None  # SHOP still widening its flags
    states["SHOP-REL-1"] = {"status": "cancelled"}
    assert eng._program_waits(packet)["status"] == "failure"
    states["SHOP-REL-1"] = {"status": "shipped"}
    assert eng._program_waits(packet) == {"status": "success"}


def test_a_child_release_follows_its_program(tmp_path, gov_root):
    eng, _ = make(tmp_path, gov_root)
    prog = {"status": "releasing", "releases": {"FARM-INI-1": "FARM-REL-1"}, "approved_by": ""}
    eng._state = lambda tid: prog
    packet = {"wait": "program_release", "program_id": "ESTATE-PRG-1", "release_id": "FARM-REL-1"}
    assert eng._program_waits(packet) is None
    prog.update(status="launching", approved_by="rm-farm, rm-shop")
    assert eng._program_waits(packet) == {"status": "success", "approver": "rm-farm, rm-shop"}
    prog.update(status="rolled_back")
    assert eng._program_waits(packet)["status"] == "failure"


# --------------------------------------------------------------------------- the API


@pytest.fixture
def client(engine):
    from fastapi.testclient import TestClient
    from test_api import SECRET

    from valxel_sdlc.api.app import create_app
    from valxel_sdlc.web.auth import AuthConfig

    with TestClient(create_app(engine, auth=AuthConfig(mode="dev", secret=SECRET), web_dist=None)) as c:
        yield c


BODY = {"workspace": "wrkspc-shared", "title": "Checkout v2", "request": "One checkout for crops and goods",
        "changes": [{"domain": "farm", "what": "Sell crop boxes"}],
        "contracts": [{"contract": "orders-api", "provider": "shop", "consumers": ["farm"], "breaking": True}]}


def test_a_member_of_one_of_its_products_starts_a_program_and_its_architects_decide(client, engine):
    from test_api import sign_in, wait_idle

    sign_in(client, "priya", orgs=["acme-farm"])
    r = client.post("/api/programs", json=BODY)
    assert r.status_code == 201, r.text
    pid = r.json()["program_id"]
    v = wait_idle(engine, pid)
    assert [s["id"] for s in client.get(f"/api/programs/{pid}").json()["steps"]] == [
        "farm", "shop-expand-orders-api", "farm-migrate-orders-api", "shop-contract-orders-api"]
    assert [p["id"] for p in client.get("/api/programs").json()] == [pid]
    [g] = [p for p in v["pending"] if p.get("gate") == "g1p"]
    refused = client.post(f"/api/features/{pid}/decisions/{g['interrupt_id']}", json={"decision": "approve"})
    assert refused.status_code == 403  # not an architect
    sign_in(client, "ines", teams=["acme-estate/architects"], orgs=["acme-farm"])
    ok = client.post(f"/api/features/{pid}/decisions/{g['interrupt_id']}", json={"decision": "approve"})
    assert ok.status_code == 202, ok.text


def test_people_outside_the_workspace_neither_start_nor_see_its_programs(client, engine):
    from test_api import sign_in

    sign_in(client, "priya", orgs=["acme-farm"])
    pid = client.post("/api/programs", json=BODY).json()["program_id"]
    sign_in(client, "maria", orgs=["acme-clinic"])
    assert client.post("/api/programs", json=BODY).status_code == 404
    assert client.get(f"/api/programs/{pid}").status_code == 404
    assert client.get("/api/programs").json() == []
    assert client.get("/api/programs/ESTATE-PRG-99").status_code == 404


def test_a_program_needs_an_estate_and_steps_that_can_be_ordered(client):
    from test_api import sign_in

    sign_in(client, "maria", orgs=["acme-clinic"])
    r = client.post("/api/programs", json={**BODY, "workspace": "wrkspc-clinic", "contracts": []})
    assert r.status_code == 409 and "has no estate" in r.json()["detail"]
    sign_in(client, "priya", orgs=["acme-farm"])
    r = client.post("/api/programs", json={**BODY, "changes": [{"domain": "farm", "what": "x y z", "needs": ["shop"]}],
                                           "contracts": []})
    assert r.status_code == 422 and "has no change" in r.json()["detail"]


def test_programs_reach_domains_only_through_the_core():
    """The program module is the roadmap seam's: it may use the core, never delivery's or ops' internals
    (ADR 0005), so a domain could move to another install without it changing (ADR 0016)."""
    from valxel_sdlc import seams

    cfg = seams.load()
    assert seams.seam_of("roadmap.programs", cfg) == "roadmap" and seams.seam_of("estate", cfg) == "core"
    used = {dst for src, dst in seams.imports() if src == "roadmap.programs"}
    assert used and {seams.seam_of(m, cfg) for m in used} <= {"roadmap", "core"}, used
