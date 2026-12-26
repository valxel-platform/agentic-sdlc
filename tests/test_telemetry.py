"""Traces of agents' work: one span per session, their runtimes nested under it, content by data class."""

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from valxel_sdlc import telemetry
from valxel_sdlc.gateway import CallTags, PromptLayers
from valxel_sdlc.runtime import AgentTask
from valxel_sdlc.runtime.claude_code import session_options
from valxel_sdlc.runtime.codex import add_otel
from valxel_sdlc.telemetry import Telemetry, TelemetryConfig, TracedRuntime, load_config


def traced(cfg=None):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    cfg = cfg or TelemetryConfig(endpoint="http://collector:4318", trace_url="https://lf.example/traces/{trace_id}",
                                 content={"general": "tool_details", "phi": "full"})
    return Telemetry(cfg, provider=provider, config_version="cfg1"), exporter


def task(data_class="general", phase="build", role="coder"):
    tags = CallTags(product_id="FARM", feature_id="FARM-FEAT-1", phase=phase, role=role, data_class=data_class,
                    workspace="w")
    return AgentTask(role=role, phase=phase, tags=tags, layers=PromptLayers(tools="t", skills="", constitution="", product_context="", feature_context="", tail="do it"))


def test_content_follows_the_data_class_and_a_baa():
    cfg = TelemetryConfig(content={"general": "full", "phi": "full", "payments": "tool_details"})
    assert (cfg.level("general"), cfg.level("phi"), cfg.level("payments"), cfg.level("other")) == ("full", "none", "none", "none")
    cfg.content_store_baa = True
    assert cfg.level("phi") == "full" and cfg.level("payments") == "tool_details"
    with pytest.raises(ValueError, match="content levels"):
        import tempfile
        from pathlib import Path

        d = Path(tempfile.mkdtemp())
        (d / "telemetry.yaml").write_text("content: {general: everything}\n")
        telemetry.load_config(d, env={})


def test_the_shipped_config_keeps_content_off_until_a_store_is_approved(settings):
    cfg = telemetry.load_config(settings.config_dir, env={"VALXEL_OTEL_ENDPOINT": "http://c:4318/"})
    assert cfg.endpoint == "http://c:4318" and {cfg.level(c) for c in ("general", "phi", "payments")} == {"none"}
    assert not Telemetry(telemetry.load_config(settings.config_dir, env={})).enabled


def test_a_claude_code_session_exports_under_the_tools_span():
    tel, exporter = traced()
    t = task()
    with telemetry.labels(task="TASK-2", attempt=1), tel.agent_span(t, "claude_code", model="anthropic/claude-opus-5-5") as span:
        env = tel.subprocess_env(t, "claude_code")
        trace_id, span_id = telemetry.current_ids()
    assert env["TRACEPARENT"] == f"00-{trace_id}-{span_id}-01"
    assert env["CLAUDE_CODE_ENABLE_TELEMETRY"] == "1" and env["OTEL_TRACES_EXPORTER"] == "otlp"
    assert env["OTEL_EXPORTER_OTLP_ENDPOINT"] == "http://collector:4318"
    assert (env["OTEL_LOG_TOOL_DETAILS"], env["OTEL_LOG_USER_PROMPTS"], env["OTEL_LOG_TOOL_CONTENT"]) == ("1", "0", "0")
    assert "valxel.feature_id=FARM-FEAT-1" in env["OTEL_RESOURCE_ATTRIBUTES"] and "valxel.task=TASK-2" in env["OTEL_RESOURCE_ATTRIBUTES"]
    [s] = exporter.get_finished_spans()
    assert s.name == "valxel.agent build/coder"
    assert s.attributes["valxel.task"] == "TASK-2" and s.attributes["valxel.attempt"] == "1"
    assert s.attributes["gen_ai.request.model"] == "claude-opus-5-5" and s.attributes["valxel.config_version"] == "cfg1"
    t.telemetry = {"env": env}
    opts = session_options(t, type("R", (), {"max_turns": 5, "max_call_usd": 1.0})(), "anthropic/claude-opus-5-5",
                           cwd=None, plugin_dirs=[])
    assert opts["env"]["TRACEPARENT"] == env["TRACEPARENT"] and opts["env"]["CLAUDE_CODE_PROMPT_CACHE_TTL"] == "1h"


def test_phi_sessions_carry_structure_only_without_a_baa(tmp_path):
    tel, _ = traced()
    t = task("phi")
    with tel.agent_span(t, "claude_code"):
        env = tel.subprocess_env(t, "claude_code")
    assert (env["OTEL_LOG_TOOL_DETAILS"], env["OTEL_LOG_USER_PROMPTS"], env["OTEL_LOG_TOOL_CONTENT"],
            env["OTEL_LOG_RAW_API_BODIES"]) == ("0", "0", "0", "0")
    section = tel.codex_config(t)
    assert "log_user_prompt = false" in section and 'endpoint = "http://collector:4318/v1/traces"' in section
    add_otel(tmp_path, section)
    add_otel(tmp_path, section)  # a template with its own [otel] keeps it
    assert (tmp_path / "config.toml").read_text().count("[otel]") == 1


def test_every_session_is_a_span_and_the_ledger_knows_its_trace(engine, services):
    tel, exporter = traced()
    services.telemetry = tel
    fid = engine.start(product_id="FARM", title="Offline crop log", description="x")["feature_id"]
    v = engine.auto_drive(fid)
    spans = exporter.get_finished_spans()
    names = {s.name for s in spans}
    assert {"valxel.agent spec/spec", "valxel.agent build/coder", "valxel.agent build/reviewer"} <= names
    coder = [s for s in spans if s.name == "valxel.agent build/coder"]
    assert {s.attributes["valxel.task"] for s in coder} == {t["id"] for t in engine._state(fid)["tasks"]}
    rows = services.ledger.records(fid)
    assert all(r.trace_id for r in rows)  # every call belongs to a traced session
    sessions = v["agent_sessions"]
    assert len(sessions) == len({r.trace_id for r in rows})
    built = [x for x in sessions if x["role"] == "coder"]
    assert built[0]["url"] == f"https://lf.example/traces/{built[0]['trace_id']}" and built[0]["task"].startswith("TASK-")
    g6 = [e for e in v["gate_decisions"] if e["gate"] == "g6"]
    assert g6  # the release was decided with the build sessions in front of it


def test_a_failed_session_is_an_error_span():
    tel, exporter = traced()

    class Boom:
        name, capabilities = "generic", frozenset({"text"})

        def run(self, task):
            raise RuntimeError("provider down")

    with pytest.raises(RuntimeError):
        TracedRuntime(Boom(), tel).run(task())
    [s] = exporter.get_finished_spans()
    assert s.status.status_code.name == "ERROR" and s.attributes["error.type"] == "RuntimeError"
    assert "provider down" not in _exported(s)


MARKER = "SYNTHETIC_782"  # Astra's probe (OBS-01): a value that must never reach a trace store


def _exported(span) -> str:
    """Everything an exporter would send for the span: status, attributes and events."""
    return repr((span.status.description, dict(span.attributes or {}),
                 [(e.name, dict(e.attributes or {})) for e in span.events]))


@pytest.mark.parametrize("data_class", ["general", "phi"])
def test_a_failure_is_marked_by_its_type_and_never_carries_its_message(data_class):
    """OBS-01: neither record_result nor OpenTelemetry's own recording on the enclosing span may export
    an exception's message or stack trace, whatever the data class."""
    tel, exporter = traced(TelemetryConfig(endpoint="http://c", content={"general": "full"}))

    class Boom:
        name, capabilities = "generic", frozenset({"text"})

        def run(self, task):
            raise ValueError(f"duplicate key (email)=({MARKER})")

    with pytest.raises(ValueError):
        TracedRuntime(Boom(), tel).run(task(data_class))
    [s] = exporter.get_finished_spans()
    assert s.status.status_code.name == "ERROR" and s.attributes["error.type"] == "ValueError"
    assert MARKER not in _exported(s) and not [e for e in s.events if e.name == "exception"]


def test_a_failed_request_is_marked_by_its_type_only():
    tel, exporter = traced()
    with pytest.raises(KeyError), tel.request_span("GET", "/api/features/{id}"):
        raise KeyError(MARKER)
    [s] = exporter.get_finished_spans()
    assert s.status.status_code.name == "ERROR" and s.attributes["error.type"] == "KeyError"
    assert MARKER not in _exported(s)


@pytest.mark.parametrize("flag", ['"false"', '"no"', "1", "yes please"])
def test_the_content_store_flag_must_be_a_real_boolean(tmp_path, flag):
    """OBS-01b: a quoted "false" was truthy and turned full content on for PHI."""
    (tmp_path / "telemetry.yaml").write_text(f"content: {{phi: full}}\ncontent_store_baa: {flag}\n")
    with pytest.raises(ValueError, match="content_store_baa must be true or false"):
        load_config(tmp_path, env={})


def test_an_unquoted_false_keeps_phi_content_off(tmp_path):
    (tmp_path / "telemetry.yaml").write_text("content: {phi: full}\ncontent_store_baa: false\n")
    assert load_config(tmp_path, env={}).level("phi") == "none"


def test_full_content_adds_the_prompt_and_reply_for_general_lanes_only():
    tel, exporter = traced(TelemetryConfig(endpoint="http://c", content={"general": "full"}))

    class Echo:
        name, capabilities = "generic", frozenset({"text"})

        def run(self, task):
            from valxel_sdlc.runtime import AgentResult

            return AgentResult(text="the reply", tokens=10, cost_usd=0.01)

    TracedRuntime(Echo(), tel).run(task("general"))
    TracedRuntime(Echo(), tel).run(task("phi"))
    general, phi = exporter.get_finished_spans()
    assert general.events[0].attributes["gen_ai.completion"] == "the reply" and not phi.events


def test_traces_say_whether_they_are_real_work_or_a_test(tmp_path):
    """ADR 0011: real work is "production" by default; replays and trials set "test", which the
    collector sends to Langfuse's test project. Sessions carry the same value as the tool's spans."""
    assert telemetry.load_config(tmp_path, env={}).environment == "production"
    cfg = telemetry.load_config(tmp_path, env={"VALXEL_OTEL_ENDPOINT": "http://c:4318",
                                               "VALXEL_TRACE_ENVIRONMENT": "Test"})
    assert cfg.environment == "test"
    with pytest.raises(ValueError, match="VALXEL_TRACE_ENVIRONMENT"):
        telemetry.load_config(tmp_path, env={"VALXEL_TRACE_ENVIRONMENT": "prod; drop"})

    tel = Telemetry(cfg, provider=TracerProvider(), config_version="cfg1")
    t = task()
    with tel.agent_span(t, "claude_code"):
        env = tel.subprocess_env(t, "claude_code")
    assert "deployment.environment.name=test" in env["OTEL_RESOURCE_ATTRIBUTES"]
    assert 'environment = "test"' in tel.codex_config(t)


def test_eval_replays_trace_as_test():
    """Both ways of replaying past work tag their traces "test" before anything is traced."""
    import inspect

    from valxel_sdlc import cli, code_eval_runner

    assert '"VALXEL_TRACE_ENVIRONMENT": "test"' in inspect.getsource(code_eval_runner)
    assert 'os.environ["VALXEL_TRACE_ENVIRONMENT"] = "test"' in inspect.getsource(cli)


def _row(i, role="coder", *, trace="a" * 32, span="", task="", attempt=1, cost=1.0):
    from types import SimpleNamespace

    return SimpleNamespace(trace_id=trace, span_id=span, ts=i, phase="build", role=role, runtime="stub",
                           model="stub", task_id=task or f"T{i}", attempt=attempt, duration_s=4,
                           total_input=1, output_tokens=1, est_cost_usd=cost, request_id=f"r{i}",
                           extra_skills="")


def test_two_sessions_in_one_trace_are_two_rows():
    """OBS-02: a feature run is one trace; each session is its own row with its own cost."""
    got = telemetry.sessions([_row(1, "coder", span="1" * 16), _row(2, "critic", span="2" * 16)])
    assert [(s["role"], s["calls"], s["cost_usd"]) for s in got] == [("coder", 1, 1.0), ("critic", 1, 1.0)]


def test_calls_within_one_session_stay_one_row():
    got = telemetry.sessions([_row(1, span="1" * 16, task="T1"), _row(2, span="1" * 16, task="T1")])
    assert [(s["calls"], s["cost_usd"]) for s in got] == [(2, 2.0)]


def test_a_retry_is_a_new_session():
    got = telemetry.sessions([_row(1, span="1" * 16, task="T1", attempt=1),
                              _row(2, span="2" * 16, task="T1", attempt=2)])
    assert [s["attempt"] for s in got] == [1, 2]


def test_rows_from_before_span_ids_group_by_role_task_and_attempt():
    got = telemetry.sessions([_row(1, "coder", task="T1"), _row(2, "coder", task="T1"),
                              _row(3, "critic", task="T1"), _row(4, task="T1", attempt=2)])
    assert [(s["role"], s["attempt"], s["calls"]) for s in got] == [("coder", 1, 2), ("critic", 1, 1), ("coder", 2, 1)]
