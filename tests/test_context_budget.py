"""Adaptive context (ADR 0019, step 4A): past the fixed caps only into room the model, the role and the
money allow, never into the reserve; what an agent is given is what is kept and shown."""

import dataclasses

import pytest
from test_knowledge import adr, gov_root, make, until_gate  # noqa: F401 - gov_root is a fixture
from test_knowledge_selector import long_context, spy, turn_on

from valxel_sdlc.config import RoleConfig
from valxel_sdlc.context_budget import Adaptive, RoleLimit, _usd_per_token, load
from valxel_sdlc.gateway.prompt import cap_tokens
from valxel_sdlc.knowledge.selector import for_agent

OPUS, SONNET, SMALL = "anthropic/claude-opus-5-5", "anthropic/claude-sonnet-5-5", "anthropic/small"
ROLES = {"architect": RoleLimit(l4=30000, knowledge=20000), "coder": RoleLimit(l4=16000, knowledge=9000)}
CAPS = {"L2": 15000, "L3": 8000, "L4": 10000, "L5": 25000, "reserve": 64000}


def adaptive(svc, *, window=1_000_000, share=0.05, roles=ROLES):
    s = svc.settings
    s.adaptive_context = Adaptive(cost_share=share, roles=roles)
    s.context_caps = dict(CAPS)
    s.context_windows = {r.model: window for r in s.roles.values()}
    s.prices = {**s.prices, "qwen3-coder": (0, 0, 0), "gpt-5.4-2026-03-05": (2, 10, 0.2)}


def big_record(svc, n=400, repos=("acme-clinic/cln-archive",)):
    """More decisions than any budget here holds."""
    inner = svc.knowledge.collect

    def collect(snap, **only):
        pack = inner(snap)
        pack["architecture"] = {**pack["architecture"], "adrs": pack["architecture"]["adrs"] + [
            {**adr(f"ADR-CLN-{i}", repos=repos), "decision": "Patient consent is captured at intake. " * 8}
            for i in range(1000, 1000 + n)]}
        return pack
    svc.knowledge.collect = collect


def ctx_of(svc, **kw):
    return {"product_id": "CLN", "feature_id": "CLN-FEAT-1", "title": "Consent capture at intake", "description": "",
            "parent_texts": {}, "knowledge": svc.knowledge.collect(svc.snapshot("CLN")), **kw}


@pytest.fixture
def ready(tmp_path, gov_root):  # noqa: F811
    eng, svc = make(tmp_path, gov_root)
    turn_on(svc)
    big_record(svc)
    return eng, svc


@pytest.mark.parametrize("role", ["architect", "coder"])
def test_a_role_uses_the_room_its_window_has_up_to_its_own_limit(ready, role):
    _, svc = ready
    fixed = for_agent(svc, ctx_of(svc), role)
    adaptive(svc)
    wide = for_agent(svc, ctx_of(svc), role)
    assert (wide.budget["l4"], wide.budget["held_by"]) == (ROLES[role].l4, "role")
    assert fixed.budget["used"] < wide.budget["used"] <= ROLES[role].knowledge
    assert len(wide.shown) > len(fixed.shown)
    assert svc.settings.role(role).runtime == "claude_code"


@pytest.mark.parametrize("role", ["architect", "coder"])
def test_a_smaller_window_holds_it_and_the_reserve_is_untouched(ready, role):
    _, svc = ready
    # What the fixed caps and the reserve need, the tools, and 5,000 tokens.
    adaptive(svc, window=sum(CAPS.values()) + 5000)
    big = ctx_of(svc, parent_texts={"HLD": "x" * 70000})
    sel = for_agent(svc, big, role)
    assert sel.budget["held_by"] == "window" and 0 < sel.budget["extra"] <= 5000
    adaptive(svc, window=sum(CAPS.values()))  # nothing left over: a critic's prompt may fill its caps
    none = for_agent(svc, big, role)
    assert none.budget["extra"] == 0 and none.budget["l4"] == CAPS["L4"]


def test_room_the_other_layers_leave_is_used_for_the_doer(ready):
    _, svc = ready
    adaptive(svc, window=130_000)
    svc.settings.roles.pop("critic_shadow")
    svc.settings.context_windows[svc.settings.role("critic").model] = 1_000_000
    svc.settings.roles["architect"] = dataclasses.replace(svc.settings.role("architect"), model=SMALL, fallback=())
    svc.settings.context_windows[SMALL], svc.settings.prices["small"] = 130_000, (1, 5, 0.1)
    empty = for_agent(svc, ctx_of(svc), "architect").budget
    full = for_agent(svc, ctx_of(svc, parent_texts={"HLD": "x" * 84000}), "architect").budget
    assert empty["extra"] == 20000 and empty["held_by"] == "role"
    assert full["held_by"] in ("role", "window") and full["extra"] <= empty["extra"]
    svc.settings.context_windows[SMALL] = 90_000
    tight = for_agent(svc, ctx_of(svc, parent_texts={"HLD": "x" * 84000}), "architect").budget
    slack = for_agent(svc, ctx_of(svc), "architect").budget
    assert tight["held_by"] == "window" and slack["held_by"] == "window" and tight["extra"] < slack["extra"]


def test_a_tight_cost_ceiling_holds_it(ready):
    _, svc = ready
    adaptive(svc)
    left = for_agent(svc, ctx_of(svc, budget_remaining_usd=0.50), "architect").budget
    assert left["held_by"] == "cost"
    # The extra tokens cost at most 5% of what the session may spend.
    usd = _usd_per_token(svc.settings, svc.settings.role("architect"))
    assert 0 < left["extra"] * usd <= 0.05 * 0.50
    spent = for_agent(svc, ctx_of(svc, budget_remaining_usd=0.0), "architect").budget
    svc.settings.adaptive_context = None
    assert spent["extra"] == 0 and spent["initial"] == for_agent(svc, ctx_of(svc), "architect").budget["initial"]


def test_the_price_counts_every_turn_a_session_takes(ready):
    _, svc = ready
    # $4 per million in, $0.20 cached; a 1 hour cache write is twice the input price; 39 more turns.
    assert _usd_per_token(svc.settings, RoleConfig("claude_code", OPUS, max_turns=40)) == pytest.approx(15.8e-6)
    assert _usd_per_token(svc.settings, RoleConfig("generic", OPUS)) == pytest.approx(8e-6)
    assert _usd_per_token(svc.settings, RoleConfig("generic", "x/unpriced")) is None


@pytest.mark.parametrize("gone", ["window", "price", "fallback window"])
def test_a_model_we_know_too_little_about_gets_the_fixed_caps(ready, gone):
    _, svc = ready
    role = "coder" if gone.startswith("fallback") else "architect"
    fixed = for_agent(svc, ctx_of(svc), role)
    adaptive(svc)
    if gone == "price":
        svc.settings.roles[role] = dataclasses.replace(svc.settings.role(role), model="anthropic/unpriced")
        svc.settings.context_windows["anthropic/unpriced"] = 1_000_000
    else:
        name = svc.settings.role(role).fallback[-1] if gone.startswith("fallback") else role
        svc.settings.context_windows.pop(svc.settings.role(name).model)
    sel = for_agent(svc, ctx_of(svc), role)
    assert sel.text == fixed.text and sel.budget["extra"] == 0 and "no " in sel.budget["held_by"]


def test_a_role_it_does_not_name_and_a_switched_off_config_are_as_before(ready):
    _, svc = ready
    before = {r: for_agent(svc, ctx_of(svc), r) for r in ("planner", "architect")}
    adaptive(svc, roles={"architect": ROLES["architect"]})
    assert for_agent(svc, ctx_of(svc), "planner") == before["planner"]
    svc.settings.adaptive_context = None
    assert for_agent(svc, ctx_of(svc), "architect") == before["architect"]


def test_the_config_is_checked_when_it_loads():
    roles = {"architect": {}}
    good = {"enabled": True, "roles": {"architect": {"l4": 30000, "knowledge": 20000}}}
    assert load(None, roles) is None and load({**good, "enabled": False}, roles) is None
    assert load(good, roles) == Adaptive(roles={"architect": ROLES["architect"]})
    for bad in ({"roles": {"arhcitect": {"l4": 1, "knowledge": 1}}}, {"cost_share": 0.9}, {"cost_share": 0},
                {"roles": {"architect": {"l4": 10, "knowledge": 20}}}):
        with pytest.raises(ValueError, match="adaptive_context"):
            load({**good, **bad}, roles)


# --------------------------------------------------------------------------- what is delivered


def named(row):
    return [s["id"] for s in row["shown"] if s["kind"] == "decision"]


def test_the_prompt_the_row_the_critic_and_the_gate_agree(ready):
    eng, svc = ready
    adaptive(svc)
    long_context(svc, "# Conventions\n" + "Example convention.\n" * 1300)  # 7,400 tokens of the product's own
    prompts = spy(svc)
    fid = eng.start(product_id="CLN", title="Consent capture at intake")["feature_id"]
    g4 = until_gate(eng, fid, "g4")
    row = [r for r in svc.knowledge_selections.rows(fid) if r["role"] == "architect"][-1]
    writer = [p for ph, r, p in prompts if r == "architect"][-1]
    judge = [p for ph, r, p in prompts if (ph, r) == ("architecture", "critic")][-1]
    assert row["budget"]["extra"] == 20000 and len(named(row)) > 40
    for p in (writer, judge):
        assert all(f"- {i} (" in p for i in named(row)) and cap_tokens(p) <= row["budget"]["l4"]
        assert "Example convention" in p and "was cut to fit" not in p  # with room for both, neither gives way
    assert g4["knowledge"]["shown"] == len(row["shown"])
    assert len(g4["knowledge"]["left_out"]) == len(row["left_out"]) > 0
    # Sizes and which run, no content.
    assert set(row["budget"]) == {"l4", "initial", "effective", "used", "extra", "window", "held_by", "run"}


def test_what_binds_may_take_the_role_s_whole_limit_and_no_more(tmp_path, gov_root):  # noqa: F811
    _, svc = make(tmp_path, gov_root)
    turn_on(svc)
    big_record(svc, n=60, repos=())
    ctx = ctx_of(svc, knowledge_task={"id": "T-1", "repo": "acme-clinic/cln-intake-api", "title": "x"})
    assert for_agent(svc, ctx, "coder").unresolved  # 12,000 characters don't hold 60 decisions
    adaptive(svc, roles={"coder": RoleLimit(l4=16000, knowledge=9000)})
    sel = for_agent(svc, ctx, "coder")
    assert not sel.unresolved and len([s for s in sel.shown if s["kind"] == "decision" and s["full"]]) >= 60
    adaptive(svc, roles={"coder": RoleLimit(l4=16000, knowledge=3500)})
    assert for_agent(svc, ctx, "coder").unresolved


def test_an_oversized_set_stops_the_phase_and_is_recorded(ready):
    eng, svc = ready
    fid = eng.start(product_id="CLN", title="Consent capture at intake")["feature_id"]
    g4 = until_gate(eng, fid, "g4")
    adaptive(svc)
    big_record(svc, n=3000, repos=("acme-clinic/cln-intake-api",))
    prompts = spy(svc)
    eng.decide(fid, g4["interrupt_id"], {"decision": "approve", "approver": "maria"})
    assert [p["type"] for p in eng.pending(fid)] == ["escalation"]
    assert not [r for _, r, _ in prompts if r in ("planner", "coder", "reviewer")]
    last = svc.knowledge_selections.rows(fid)[-1]
    assert last["phase"] == "plan" and last["budget"]["escalated"] is True
    from valxel_sdlc.knowledge.selector import at_gate

    # Nothing was delivered, so nothing is claimed.
    assert at_gate(svc, eng._state(fid), "plan", "planner")["shown"] is None


def test_triage_uses_its_own_budget(ready):
    from valxel_sdlc.agent_calls import run_agent

    _, svc = ready
    adaptive(svc, roles={"ops": RoleLimit(l4=20000, knowledge=12000)})
    prompts = spy(svc)
    about = {"title": "Consent errors", "repo": "acme-clinic/cln-intake-api"}
    call = dict(role="ops", product_id="CLN", thread_id="INC-1", phase="incident", skills=(), tail="t", stub_text="s")
    run_agent(svc, **call, about=about)
    row = svc.knowledge_selections.rows("INC-1")[0]
    assert row["budget"]["extra"] == 10000 and all(f"- {i} (" in prompts[0][2] for i in named(row))
    # A replay is given the record as it was, and leaves no row.
    then = {"architecture": {"adrs": [adr("ADR-THEN")]}}
    run_agent(svc, **call, about={**about, "knowledge": then, "replay": True})
    assert "ADR-THEN" in prompts[1][2] and "ADR-CLN-0001" not in prompts[1][2]
    assert len(svc.knowledge_selections.rows("INC-1")) == 1


# --------------------------------------------------------------------------- step 4's follow-ups


def test_an_unread_binding_source_is_accepted_by_name_or_not_at_all(ready):
    from valxel_sdlc.decisions import low_risk
    from valxel_sdlc.graph import InvalidDecision

    eng, svc = ready
    fid = eng.start(product_id="CLN", title="Consent capture at intake")["feature_id"]
    inner = svc.knowledge.collect
    svc.knowledge.collect = lambda snap, **only: {**inner(snap), "contracts": {}, "errors": {
        "contracts": "TimeoutError: x", "incidents": "TimeoutError: x"}}
    gate = until_gate_accepting(eng, fid, "g4")
    assert gate["knowledge"]["unread"] == ["contracts", "incidents"]
    assert gate["knowledge"]["must_accept"] == ["contracts"]
    assert low_risk({**gate, "low_risk": True}, "general")[0] is False
    with pytest.raises(InvalidDecision, match="worked without contracts"):
        eng.decide(fid, gate["interrupt_id"], {"decision": "approve", "approver": "maria"})
    eng.decide(fid, gate["interrupt_id"], {"decision": "approve", "approver": "maria", "accept_unread": True})
    rec = [g for g in eng.view(fid)["gate_decisions"] if g["gate"] == "g4"][-1]
    assert rec["accepted_unread"] == ["contracts"]


UNREAD = {"contracts": {}, "errors": {"contracts": "TimeoutError: x"}}


@pytest.mark.parametrize("row", ["never written", "stale", "unreadable"])
def test_a_lost_row_never_clears_what_was_unread(ready, row):
    """The selection log is best effort: the requirement comes from the feature's own state."""
    from valxel_sdlc.decisions import low_risk
    from valxel_sdlc.graph import InvalidDecision

    eng, svc = ready
    fid = eng.start(product_id="CLN", title="Consent capture at intake")["feature_id"]
    inner, store = svc.knowledge.collect, svc.knowledge_selections
    add, rows = store.add, store.rows

    def lost(*a):
        raise OSError("disk")

    if row == "stale":  # the architect read everything the first time, and its row says so
        gate = until_gate_accepting(eng, fid, "g4")
        assert gate["knowledge"]["must_accept"] == [] and gate["knowledge"]["shown"] > 0
    svc.knowledge.collect = lambda snap, **only: {**inner(snap), **UNREAD}
    if row == "unreadable":
        store.rows = lost
    else:
        store.add = lost
    if row == "stale":
        eng.decide(fid, gate["interrupt_id"], {"decision": "revise", "approver": "maria", "feedback": "again"})
    gate = until_gate_accepting(eng, fid, "g4")
    assert gate["knowledge"]["must_accept"] == ["contracts"] and gate["knowledge"]["shown"] is None
    assert low_risk({**gate, "low_risk": True}, "general")[0] is False
    with pytest.raises(InvalidDecision, match="worked without contracts"):
        eng.decide(fid, gate["interrupt_id"], {"decision": "approve", "approver": "maria"})
    # Sent back and read again, it is cleared, still with no row to say so.
    svc.knowledge.collect = inner
    eng.decide(fid, gate["interrupt_id"], {"decision": "revise", "approver": "maria", "feedback": "read it"})
    again = until_gate_accepting(eng, fid, "g4")
    assert again["knowledge"]["unread"] == [] and again["knowledge"]["must_accept"] == []
    store.add, store.rows = add, rows
    eng.decide(fid, again["interrupt_id"], {"decision": "approve", "approver": "maria"})


def test_work_that_stands_keeps_what_it_was_done_without():
    from types import SimpleNamespace

    from valxel_sdlc.knowledge.selector import read_by

    svc = SimpleNamespace(knowledge=SimpleNamespace(cfg=SimpleNamespace(settings={"selector": True})))
    first = read_by(svc, {"knowledge": UNREAD})
    part = read_by(svc, {"knowledge": {"errors": {}}}, {"knowledge_read": {"build": first}})  # CI sent one repo back
    assert part["unread"] == ["contracts"] and part["runs"][0] == first["runs"][0] and len(part["runs"]) == 2
    assert read_by(svc, {"knowledge": {"errors": {}}})["unread"] == []
    svc.knowledge.cfg.settings["selector"] = False
    assert read_by(svc, {"knowledge": UNREAD}) == {}


def test_the_row_says_what_was_allocated_at_first_and_in_the_end(tmp_path, gov_root):  # noqa: F811
    from valxel_sdlc.agent_calls import call_agent

    _, svc = make(tmp_path, gov_root)
    turn_on(svc)
    big_record(svc, n=60, repos=("acme-clinic/cln-intake-api",))
    adaptive(svc)
    long_context(svc, "x" * 120000)
    kw = {"budget_remaining_usd": 50.0, "governance": None}
    task = {"id": "T-1", "repo": "acme-clinic/cln-intake-api", "title": "x", "role": "provider"}
    call = dict(role="coder", phase="build", tail="t", skills=(), stub_text="s")
    call_agent(svc, ctx=ctx_of(svc, **kw), **call)
    call_agent(svc, ctx=ctx_of(svc, **kw, knowledge_task=task), **call)
    ordinary, retried = [r["budget"] for r in svc.knowledge_selections.rows("CLN-FEAT-1")]
    assert ordinary["initial"] == ordinary["effective"] == 3429 and ordinary["used"] <= 3429
    assert retried["initial"] == 3429 and retried["effective"] == 9000
    assert 3429 < retried["used"] <= 9000 and "escalated" not in retried


def until_gate_accepting(eng, fid, gate):
    for _ in range(10):
        p = next(x for x in eng.pending(fid) if x["type"] == "gate")
        if p["gate"] == gate:
            return p
        eng.decide(fid, p["interrupt_id"], {"decision": "approve", "approver": "maria", "accept_unread": True})
    raise AssertionError(f"never reached {gate}")


def test_sending_it_back_needs_no_acceptance(ready):
    eng, svc = ready
    inner = svc.knowledge.collect
    svc.knowledge.collect = lambda snap, **only: {**inner(snap), "contracts": {}, "errors": {"contracts": "x"}}
    fid = eng.start(product_id="CLN", title="Consent capture at intake")["feature_id"]
    p = next(x for x in eng.pending(fid) if x["type"] == "gate")
    while not (p.get("knowledge") or {}).get("must_accept"):
        eng.decide(fid, p["interrupt_id"], {"decision": "approve", "approver": "maria"})
        p = next(x for x in eng.pending(fid) if x["type"] == "gate")
    svc.knowledge.collect = inner
    eng.decide(fid, p["interrupt_id"], {"decision": "revise", "approver": "maria", "feedback": "read it again"})
    again = next(x for x in eng.pending(fid) if x["type"] == "gate")
    assert again["gate"] == p["gate"] and again["knowledge"]["must_accept"] == []


def test_a_triage_case_keeps_the_record_without_its_own_incident(ready):
    from valxel_sdlc.ops.incident import about_incident

    _, svc = ready
    inner = svc.knowledge.collect
    svc.knowledge.collect = lambda snap, **only: {**inner(snap), "incidents": {"incidents": [
        {"id": "INC-1", "title": "this one", "cause": "the answer"}, {"id": "INC-0", "title": "an older one"}]}}
    state = {"incident_id": "INC-1", "product_id": "CLN", "title": "Consent errors"}
    about = about_incident(svc, state, {"component": "acme-clinic/cln-intake-api", "signals": [{"title": "500s"}]})
    assert [i["id"] for i in about["knowledge"]["incidents"]["incidents"]] == ["INC-0"]
    turn_on(svc, selector=False)
    assert "knowledge" not in about_incident(svc, state, {"component": "", "signals": []})


def test_the_case_a_triage_leaves_holds_what_its_agent_was_given(tmp_path, gov_root):  # noqa: F811
    from test_remediation import alert

    eng, svc = make(tmp_path, gov_root)
    turn_on(svc)
    fid = eng.create(product_id="CLN", title="Consent capture at intake")
    eng.auto_drive(fid)
    prompts = spy(svc)
    [iid] = eng.ingest(alert())
    [case] = svc.evals.cases(phases=("triage",), labeled=False)
    kept = case.ctx["record_for"]
    assert iid not in [i["id"] for i in kept["knowledge"]["incidents"]["incidents"]]
    assert "ADR-CLN-0001" in next(p for ph, r, p in prompts if (ph, r) == ("incident", "ops"))
    assert "ADR-CLN-0001" in [a["id"] for a in kept["knowledge"]["architecture"]["adrs"]]
