"""Step 5. Exercise planning and cutover independently of the D10 evaluation."""

from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from test_programs import gov_root, start  # noqa: F401
from test_roadmap import gate, make

from valxel_sdlc.integrations.estate_mapper import EstateMapperClient
from valxel_sdlc.roadmap import programs, sequence

CHANGE = {"contract": "orders", "provider": "shop", "breaking": True, "consumers": ["farm"]}


def state():
    steps = sequence.steps_from([], [CHANGE])
    return {
        "workspace": "team",
        "program_id": "ESTATE-PRG-1",
        "product_id": "ESTATE",
        "title": "Orders",
        "steps": steps,
        "waves": [[steps[-1]["id"]]],
        "shipped": [s["id"] for s in steps[:-1]],
        "domains": {"shop": "SHOP", "farm": "FARM"},
        "releases": {"initiative": "release"},
    }


def estate():
    return {
        "repo": "org/estate",
        "architects": ["architect"],
        "domains": [{"id": "shop", "product": "SHOP", "used_by": {"farm": 1}}, {"id": "farm", "product": "FARM"}],
    }


def services():
    return SimpleNamespace(
        settings=SimpleNamespace(registry={"SHOP": {}, "FARM": {}}), snapshot=lambda _: SimpleNamespace(product=None)
    )


def test_g1p_names_omitted_consumer_and_cannot_approve(tmp_path, gov_root):  # noqa: F811
    eng, _ = make(tmp_path, gov_root)
    shop = gov_root / "acme-estate/estate-governance/domains/shop.yaml"
    shop.write_text(shop.read_text() + "\nused_by: {farm: 1, ledger: 2}\n")
    pid = start(eng, changes=[], contracts=[CHANGE])
    packet = gate(eng, pid, "g1p")
    assert packet["allowed"] == ["retry", "abort"]
    assert "missing consumer ledger" in packet["findings"][0] and "ledger" in packet["preview"]
    assert not eng._state(pid).get("children")


def test_reverse_edges_and_same_named_contracts_cannot_cover_other_migrations():
    est = estate()
    del est["domains"][0]["used_by"]
    est["domains"][1]["depends_on"] = {"shop": 1}
    steps = sequence.steps_from([], [CHANGE, dict(CHANGE, consumers=[])])
    with patch.object(programs, "read_estate", return_value=est):
        out = programs.plan(services(), {"workspace": "team", "steps": steps})
    assert len(out["findings"]) == 1 and "missing consumer farm" in out["findings"][0]


@pytest.mark.parametrize("mode", ["complete", "unmapped", "partial", "offline", "omitted"])
def test_mapper_checks_exact_approved_components_and_workspace(mode):
    e, svc = estate(), services()
    e["domains"][0]["components"] = ["org/mono/store"]
    e["domains"][1]["components"] = ["org/mono/cart"]
    e["domains"].append({"id": "ledger", "product": "LED", "components": ["org/mono/books"]})
    caller = {"unmapped": "org/mono/unknown", "omitted": "org/mono/books"}.get(mode, "org/mono/cart")
    requests = []

    def respond(req):
        requests.append(req)
        if mode == "offline":
            return httpx.Response(503, text="private error")
        if req.url.path == "/v1/estate/coverage":
            return httpx.Response(
                200,
                json={
                    "repos": [
                        {
                            "repo": "org/mono",
                            "commit": "abc",
                            "needs_review": 0,
                            "not_mapped_yet": ["cart"] if mode == "partial" else [],
                        }
                    ]
                },
            )
        if req.url.path == "/v1/query/consumers":
            return httpx.Response(200, json={"providers": ["org/mono/store"], "consumers": [{"consumer": caller}]})
        return httpx.Response(
            200, json={"changed": ["org/mono/store"], "affected_by_level": [[caller], ["org/mono/books"]]}
        )

    svc.estate_mapper = EstateMapperClient("https://mapper.invalid", "test", transport=httpx.MockTransport(respond))
    with patch.object(programs, "read_estate", return_value=e):
        result = programs.plan(svc, {"workspace": "team", "steps": state()["steps"]})
    assert requests and all(r.headers["X-Valxel-Workspace"] == "team" for r in requests)
    if mode == "complete":
        assert not result["findings"] and "Indirect impact: ledger" in result["impact_notes"][0]
        assert [r.url.path for r in requests] == ["/v1/estate/coverage", "/v1/query/consumers", "/v1/query/impact"]
        assert all(r.url.params["of"] == "org/mono/store" for r in requests[1:])
    else:
        assert result["findings"] and "private error" not in str(result)
        if mode == "omitted":
            assert "missing consumer ledger" in result["findings"][0]


@pytest.mark.parametrize("reason", ["unshipped", "changed", "new", "store", "unavailable"])
def test_removal_blocked_before_asking_provider_and_after_approval(reason):
    st, svc, est = state(), services(), estate()
    if reason == "unshipped":
        st["shipped"].pop()
    elif reason == "changed":
        est["domains"][1]["product"] = "NEW"
    elif reason == "new":
        est["domains"][0]["used_by"]["ledger"] = 1
    elif reason == "store":
        svc.contracts = SimpleNamespace(check_step=lambda step: ["farm not verified"])
    with (
        patch.object(
            programs, "read_estate", return_value=est, side_effect=OSError if reason == "unavailable" else None
        ),
        patch.object(programs, "lane_approvers", return_value=["rm"]),
        patch.object(programs, "interrupt", return_value={"decision": "approve", "approver": "rm"}),
    ):
        blocked = programs.asks(svc, st)
        assert blocked.goto == "g1p" and blocked.update["findings"]
        held = programs.release_gate(svc, st)
        assert held.goto == "migration_hold" and held.update["hold_reasons"]
        assert "approved_by" not in held.update


def test_recovered_consumer_requires_fresh_approval():
    st, svc = state(), services()
    with (
        patch.object(programs, "read_estate", return_value=estate()),
        patch.object(programs, "lane_approvers", return_value=["rm"]),
        patch.object(
            programs,
            "interrupt",
            side_effect=[{"decision": "retry", "approver": "rm"}, {"decision": "approve", "approver": "rm"}],
        ),
    ):
        assert programs.migration_hold(svc, st).goto == "release_gate"
        assert programs.release_gate(svc, st).goto == "wait_launched"


def test_checkpointed_graph_blocks_a_new_consumer_and_rechecks_after_retry():
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.types import Command

    svc, est = services(), estate()
    svc.program_ask = lambda **kw: kw["title"]
    graph = programs.build_program_graph(svc, InMemorySaver())
    config = {"configurable": {"thread_id": "ESTATE-PRG-1"}}
    approve = {"decision": "approve", "approver": "rm"}

    def resume(value):
        return graph.invoke(Command(resume=value), config)["__interrupt__"][0].value

    with (
        patch.object(programs, "read_estate", return_value=est),
        patch.object(programs, "lane_approvers", return_value=["rm"]),
        patch.object(programs, "_record", return_value=({}, [])),
    ):
        initial = dict(state(), waves=[], shipped=[], releases={})
        assert graph.invoke(initial, config)["__interrupt__"][0].value["gate"] == "g1p"
        packet = resume(approve)
        for index in range(3):
            assert packet["wait"] == "program_children"
            assert resume({"declined": []})["wait"] == "program_ready"
            gate_packet = resume({"status": "success", "releases": {"child": f"release-{index}"}})
            assert gate_packet["allowed"] == ["approve", "abort"]
            if index == 2:
                est["domains"][0]["used_by"]["ledger"] = 1
                held = resume(approve)
                assert held["allowed"] == ["retry", "abort"] and "ledger" in held["summary"]
                assert graph.get_state(config).values["status"] == "releasing"
                del est["domains"][0]["used_by"]["ledger"]
                assert resume({"decision": "retry", "approver": "rm"})["allowed"] == ["approve", "abort"]
            assert resume(approve)["wait"] == "program_launched"
            if index < 2:
                packet = resume({"status": "success"})
        assert graph.invoke(Command(resume={"status": "success"}), config)["status"] == "done"


def test_empty_inventory_does_not_authorize_removal():
    est = estate()
    est["domains"][0]["used_by"] = {}
    steps = sequence.steps_from([], [dict(CHANGE, consumers=[])])
    with patch.object(programs, "read_estate", return_value=est):
        result = programs.plan(services(), {"workspace": "team", "steps": steps})
    assert "no verified consumer inventory" in result["findings"][0]


def test_a_retry_cannot_reassign_a_shipped_migration():
    st, svc, est = state(), services(), estate()
    svc.settings.registry["NEW"] = {}
    est["domains"][1]["product"] = "NEW"
    with patch.object(programs, "read_estate", return_value=est):
        for _ in range(2):
            st.update(programs.plan(svc, st))
            assert st["domains"]["farm"] == "FARM"
            assert "product changed" in st["findings"][0]
