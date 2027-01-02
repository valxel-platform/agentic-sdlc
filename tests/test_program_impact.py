"""Step 5. Exercise planning and cutover independently of the D10 evaluation."""

from types import SimpleNamespace
from unittest.mock import patch

import httpx
import jwt
import pytest
from test_programs import gov_root, start  # noqa: F401
from test_roadmap import gate, make

from valxel_sdlc.cloud.fakes import MemorySigner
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
        if req.url.path.startswith("/v1/grants/"):
            return httpx.Response(204)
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

    svc.estate_mapper = EstateMapperClient(
        "https://mapper.invalid", MemorySigner(), issuer="https://i", environment="test",
        transport=httpx.MockTransport(respond))
    with patch.object(programs, "read_estate", return_value=e):
        result = programs.plan(svc, {"workspace": "team", "steps": state()["steps"]})
    tokens = [jwt.decode(r.headers["Authorization"][7:], options={"verify_signature": False}) for r in requests]
    assert tokens and all(t["workspace"] == "team" for t in tokens)
    if mode == "complete":
        assert not result["findings"] and "Indirect impact: ledger" in result["impact_notes"][0]
        asked = [r.url.path for r in requests if "/v1/grants/" not in r.url.path]
        assert asked == ["/v1/estate/coverage", "/v1/query/consumers", "/v1/query/impact"]
        assert all(r.url.params["of"] == "org/mono/store" for r in requests if "/v1/query/" in r.url.path)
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


def mapped_estate():
    svc, est = services(), estate()
    est["domains"][0]["components"] = ["org/mono/store"]
    est["domains"][1]["components"] = ["org/mono/cart"]
    est["domains"].append({"id": "crm", "product": "CRM", "components": ["org/mono/client"]})
    coverage = {
        "repos": [
            {
                "repo": "org/mono",
                "commit": "abc123",
                "mapped_at": "2026-12-01T00:00:00Z",
                "not_mapped_yet": [],
                "needs_review": 0,
            }
        ],
        "unresolved_internal": [],
    }
    edge = {"consumer": "org/mono/client", "detail": "GET /prices"}
    svc.estate_mapper = SimpleNamespace(
        coverage=lambda w: coverage,
        consumers=lambda w, c: {"providers": [c], "consumers": [edge]},
        impact=lambda w, c: {
            "changed": [c],
            "affected_by_level": [["org/mono/client"]],
            "shared_tables": {"prices": [c, "org/mono/client"]},
        },
    )
    st = state()
    st["steps"] = sequence.steps_from([], [dict(CHANGE, unaffected={"crm": "Uses only prices"})])
    return svc, est, st, coverage, edge


def test_exception_and_evidence_reach_g1p_and_round_trip_in_program_record():
    from valxel_sdlc.api.models import ProgramContractIn
    from valxel_sdlc.roadmap.record import parse_program, render_program

    svc, est, st, _, _ = mapped_estate()
    change = ProgramContractIn(**CHANGE, unaffected={"crm": "Uses only prices"})
    st["steps"] = sequence.steps_from([], [change.model_dump()])
    with patch.object(programs, "read_estate", return_value=est):
        st.update(programs.plan(svc, st))
        assert not st["findings"]
        assert not programs._removal_review(svc, st).findings
    preview = programs.summary(st)
    for detail in (
        "crm unaffected",
        "Uses only prices",
        "GET /prices",
        "abc123",
        "2026-12-01",
        "shared tables (advisory)",
        "prices (crm, shop)",
    ):
        assert detail in preview
    prog = {**st, "id": st["program_id"], "status": "approved"}
    restored = parse_program(render_program(prog), "programs/ESTATE-PRG-1.md")
    assert restored["steps"][-1]["unaffected"] == {"crm": "Uses only prices"}


@pytest.mark.parametrize("reason", ["", "   ", None, "x" * 501])
def test_an_exception_needs_an_explanation(reason):
    with pytest.raises(sequence.SequenceError, match="needs a reason"):
        sequence.steps_from([], [dict(CHANGE, unaffected={"crm": reason})])


def test_exceptions_cannot_replace_migrations_or_apply_to_other_contracts():
    with pytest.raises(sequence.SequenceError, match="both unaffected and migrating"):
        sequence.steps_from([], [dict(CHANGE, unaffected={"farm": "unaffected"})])
    svc, est, st, _, _ = mapped_estate()
    st["steps"] += sequence.steps_from([], [dict(CHANGE, contract="pricing")])
    with patch.object(programs, "read_estate", return_value=est):
        findings = programs.plan(svc, st)["findings"]
    assert len(findings) == 1 and "pricing: missing consumer crm" in findings[0]


@pytest.mark.parametrize("change", ["caller", "evidence", "component", "product", "commit"])
def test_exception_does_not_cover_changed_evidence_or_new_callers(change):
    svc, est, st, coverage, edge = mapped_estate()
    with patch.object(programs, "read_estate", return_value=est):
        st.update(programs.plan(svc, st))
        assert not st["findings"]
        if change == "caller":
            est["domains"][0]["used_by"]["ledger"] = 1
        elif change == "evidence":
            edge["detail"] = "GET /orders"
        elif change == "component":
            est["domains"][2]["components"].append("org/mono/api")
        elif change == "product":
            est["domains"][2]["product"] = "REPLACEMENT"
        else:
            coverage["repos"][0]["commit"] = "def456"
        blockers = programs._removal_review(svc, st).blockers
        if change == "commit":
            assert not blockers
            return
        assert ("missing consumer ledger" if change == "caller" else "exception evidence changed") in str(blockers)


@pytest.mark.parametrize("gap", ["org/books", "http://store/orders"])
def test_gaps_visible_during_planning_hold_at_removal(gap):
    svc, est, st, coverage, _ = mapped_estate()
    if gap == "org/books":
        est["domains"].append({"id": "ledger", "product": "LED", "components": ["org/books/ledger"]})
    else:
        coverage["unresolved_internal"].append({"caller": "org/mono/reports", "detail": gap})
    with patch.object(programs, "read_estate", return_value=est):
        st.update(programs.plan(svc, st))
        assert not st["findings"] and gap in programs.summary(st)
        blocked = programs.asks(svc, st)
        assert blocked.goto == "g1p" and gap in str(blocked.update["findings"])
        with (
            patch.object(programs, "lane_approvers", return_value=["rm"]),
            patch.object(programs, "interrupt", return_value={"decision": "approve", "approver": "rm"}),
        ):
            assert programs.release_gate(svc, st).goto == "migration_hold"


def test_partial_mapping_names_repository_and_remediation():
    svc, est, st, coverage, _ = mapped_estate()
    coverage["repos"][0].update(needs_review=2, not_mapped_yet=["other"])
    with patch.object(programs, "read_estate", return_value=est):
        findings = programs.plan(svc, st)["findings"]
    assert all(s in str(findings) for s in ["org/mono", "2 need review", "1 not mapped", "Re-run"])


def test_a_disconnected_mapper_cannot_erase_a_planning_gap():
    svc, est, st, coverage, _ = mapped_estate()
    st["steps"] = sequence.steps_from([], [dict(CHANGE, consumers=["farm", "crm"])])
    st["waves"] = [[st["steps"][-1]["id"]]]
    st["shipped"] = [s["id"] for s in st["steps"][:-1]]
    svc.settings.registry["CRM"] = {}
    st["domains"]["crm"] = "CRM"
    coverage["unresolved_internal"] = [{"caller": "unknown", "detail": "orders"}]
    with patch.object(programs, "read_estate", return_value=est):
        st.update(programs.plan(svc, st))
        assert not st["findings"]
        svc.estate_mapper = None
        assert "coverage used at approval is unavailable" in str(programs._removal_review(svc, st).findings)


def clear_callers(svc):
    svc.estate_mapper.consumers = lambda w, c: {"providers": [c], "consumers": []}
    svc.estate_mapper.impact = lambda w, c: {"changed": [c], "affected_by_level": []}


def test_last_observed_consumer_stops_calling_after_approval():
    svc, est, st, _, _ = mapped_estate()
    est["domains"][0].pop("used_by")
    change = dict(CHANGE, consumers=[], unaffected={"crm": "Uses only prices"})
    st["steps"] = sequence.steps_from([], [change])
    st["shipped"] = [st["steps"][0]["id"]]
    with patch.object(programs, "read_estate", return_value=est):
        st.update(programs.plan(svc, st))
        assert not st["findings"]
        clear_callers(svc)
        report = programs._removal_review(svc, st)
        assert not report.blockers
        assert "crm no longer calls" in str(report.notes)


def test_unaffected_nonconsumer_still_blocks_initial_approval():
    svc, est, st, _, _ = mapped_estate()
    clear_callers(svc)
    with patch.object(programs, "read_estate", return_value=est):
        assert "invalid unaffected consumer crm" in str(programs.plan(svc, st)["findings"])


@pytest.mark.parametrize(
    "change", ["commit", "disappeared", "calls", "during_approval", "warehouse", "unrelated_review", "drift"]
)
def test_dark_removal_rechecks_evidence_without_restarting_shipped_work(change):
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.types import Command

    svc, est, st, coverage, edge = mapped_estate()
    svc.program_ask = lambda **kw: kw["title"]
    graph = programs.build_program_graph(svc, InMemorySaver())
    config = {"configurable": {"thread_id": "ESTATE-PRG-1"}}
    approve = {"decision": "approve", "approver": "rm"}
    architect = {"decision": "approve", "approver": "architect"}

    def resume(value):
        return graph.invoke(Command(resume=value), config)["__interrupt__"][0].value

    with (
        patch.object(programs, "read_estate", return_value=est),
        patch.object(programs, "lane_approvers", return_value=["rm"]),
        patch.object(programs, "_record", return_value=({}, [])),
    ):
        initial = dict(st, waves=[], shipped=[], releases={})
        assert graph.invoke(initial, config)["__interrupt__"][0].value["gate"] == "g1p"
        packet = resume(architect)
        for index in range(3):
            assert packet["wait"] == "program_children"
            assert resume({"declined": []})["wait"] == "program_ready"
            releases = {"child": f"release-{index}"}
            if index == 2:
                coverage["repos"][0]["commit"] = "dark-removal"
                if change == "disappeared":
                    clear_callers(svc)
                if change in ("calls", "drift"):
                    edge["detail"] = "GET /catalog"
                if change == "warehouse":
                    coverage["unresolved_internal"] = [
                        {"caller": "org/mono/cart", "detail": "http://legacy-warehouse/purchase-orders"}
                    ]
                if change == "unrelated_review":
                    est["domains"].append({"id": "books", "product": "BOOKS", "components": ["org/books/reader"]})
                    coverage["repos"].append(
                        {"repo": "org/books", "commit": "abc", "needs_review": 1, "not_mapped_yet": []}
                    )
            packet = resume({"status": "success", "releases": releases})
            if index == 2 and change == "disappeared":
                assert "crm no longer calls" in packet["summary"]
            if index == 2 and change not in ("commit", "disappeared"):
                if change == "during_approval":
                    edge["detail"] = "GET /catalog"
                    packet = resume(approve)
                assert packet["allowed"] == ["retry", "abort"]
                review = resume({"decision": "retry", "approver": "rm"})
                assert review["gate"] == "g1p" and review["approvers"] == ["architect"]
                assert "dark-removal" in review["preview"]
                before = graph.get_state(config).values
                assert before["status"] == "releasing" and before["releases"] == releases
                if change in ("warehouse", "unrelated_review"):
                    assert review["impact_questions"]
                    assert resume(architect)["gate"] == "g1p"
                else:
                    assert "GET /catalog" in review["preview"]
                if change == "drift":
                    edge["detail"] = "GET /invoices"
                    again = resume(architect)
                    assert again["gate"] == "g1p" and "GET /invoices" in again["preview"]
                packet = resume(dict(architect, feedback="Only reads the separate catalog"))
                after = graph.get_state(config).values
                assert after["children"] == before["children"] and after["shipped"] == before["shipped"]
                assert after["gate_decisions"][-1]["feedback"] == "Only reads the separate catalog"
                assert after["status"] == "releasing"
            assert packet["gate"] == "program_release" and packet["allowed"] == ["approve", "abort"]
            assert packet["releases"] == releases
            assert resume(approve)["wait"] == "program_launched"
            if index < 2:
                packet = resume({"status": "success"})
        assert graph.invoke(Command(resume={"status": "success"}), config)["status"] == "done"
