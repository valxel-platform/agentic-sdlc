"""The OpenChoreo client's observability reads: which observability plane a data plane reports to
(dataplanes.py registers a plane again when it reports elsewhere), and a trace's spans and a span's
details from the observer (triage)."""

from __future__ import annotations

from typing import ClassVar

from valxel_sdlc.integrations.mcp_client import McpError
from valxel_sdlc.integrations.openchoreo import OpenChoreoMcp


class PlaneApi:
    """get_data_plane answering with whatever record the test gives it."""

    name = "openchoreo"
    SCHEMAS: ClassVar[dict] = {"get_data_plane": {"namespace_name", "name"}}

    def __init__(self, answer=None, fail=False):
        self.answer, self.fail, self.calls = answer, fail, []

    def tool_names(self):
        return list(self.SCHEMAS)

    def tool_schema(self, tool):
        return {"properties": {k: {"type": "string"} for k in self.SCHEMAS[tool]}}

    def call(self, tool, args):
        self.calls.append((tool, args))
        if self.fail:
            raise McpError("not found")
        return self.answer


def test_a_data_plane_names_its_observability_plane_under_spec():
    api = PlaneApi(
        {
            "name": "acme-nonprod",
            "spec": {"observabilityPlaneRef": {"kind": "ClusterObservabilityPlane", "name": "acme-nonprod"}},
        }
    )
    got = OpenChoreoMcp(api, default_namespace="acme").data_plane(name="acme-nonprod")
    assert got == {"state": "ready", "name": "acme-nonprod", "observability": "acme-nonprod"}
    assert api.calls == [("get_data_plane", {"namespace_name": "acme", "name": "acme-nonprod"})]


def test_a_data_plane_names_its_observability_plane_at_the_top_in_snake_case():
    got = OpenChoreoMcp(PlaneApi({"name": "p", "observability_plane_ref": {"name": "nonprod"}})).data_plane(name="p")
    assert got["observability"] == "nonprod"


def test_an_older_answer_without_a_reference_says_nothing_about_observability():
    """Absent, not empty: dataplanes.py registers again only when the control plane says which."""
    assert OpenChoreoMcp(PlaneApi({"name": "p", "spec": {}})).data_plane(name="p") == {"state": "ready", "name": "p"}
    assert OpenChoreoMcp(PlaneApi({"name": "p", "spec": {"observabilityPlaneRef": "nonprod"}})).data_plane(
        name="p"
    ) == {"state": "ready", "name": "p"}  # not a record: ignored


def test_a_data_plane_that_isnt_there_is_absent():
    assert OpenChoreoMcp(PlaneApi(fail=True)).data_plane(name="p") == {"state": "absent", "name": "p"}
    assert OpenChoreoMcp(PlaneApi(None)).data_plane(name="p") == {"state": "absent", "name": "p"}
    assert OpenChoreoMcp(PlaneApi(["unexpected"])).data_plane(name="p") == {"state": "ready", "name": "p"}


class Observer:
    name = "openchoreo-observer"

    def __init__(self, answers=None, fail=()):
        self.answers, self.fail, self.calls = answers or {}, set(fail), []

    def tool_names(self):
        return ["query_trace_spans", "get_span_details"]

    def call(self, tool, args):
        self.calls.append((tool, args))
        if tool in self.fail:
            raise McpError("down")
        return self.answers.get(tool)


class NoApi:
    name = "openchoreo"

    def tool_names(self):
        return []

    def call(self, tool, args):
        raise AssertionError("the API server isn't asked for traces")


def test_a_traces_spans_come_from_the_observer_in_order():
    obs = Observer(
        {
            "query_trace_spans": {
                "spans": [
                    {
                        "spanId": "a1",
                        "spanName": "POST /orders",
                        "spanKind": "SERVER",
                        "parentSpanId": "",
                        "startTime": "2026-11-30T01:00:00Z",
                        "endTime": "2026-11-30T01:00:01Z",
                        "durationNs": 1_234_000_000,
                        "status": {"code": "ERROR", "message": "db timeout"},
                    },
                    {"spanId": "b2", "spanName": "SELECT", "parentSpanId": "a1", "durationNs": 5_000_000},
                    "not a span",
                ]
            }
        }
    )
    got = OpenChoreoMcp(NoApi(), default_namespace="acme", observer=obs).trace_spans(
        trace_id="t1", env="production", project="clinic", minutes=60
    )
    assert got["available"]
    assert got["spans"][0] == {
        "span_id": "a1",
        "name": "POST /orders",
        "kind": "SERVER",
        "parent": "",
        "start": "2026-11-30T01:00:00Z",
        "end": "2026-11-30T01:00:01Z",
        "duration_ms": 1234.0,
        "status": "error",
        "message": "db timeout",
    }
    assert got["spans"][1]["status"] == "unset" and got["spans"][1]["parent"] == "a1"
    assert len(got["spans"]) == 2  # what isn't a span is skipped
    [(tool, args)] = obs.calls
    assert tool == "query_trace_spans"
    assert args["trace_id"] == "t1" and args["namespace"] == "acme" and args["project"] == "clinic"
    assert args["environment"] == "production" and args["sort_order"] == "asc"


def test_spans_without_a_project_leave_it_out():
    obs = Observer({"query_trace_spans": {"spans": []}})
    OpenChoreoMcp(NoApi(), observer=obs).trace_spans(trace_id="t1", env="production")
    [(_, args)] = obs.calls
    assert "project" not in args


def test_no_observer_or_a_failing_one_gives_no_spans():
    assert OpenChoreoMcp(NoApi()).trace_spans(trace_id="t", env="production") == {"available": False, "spans": []}
    down = OpenChoreoMcp(NoApi(), observer=Observer(fail={"query_trace_spans"}))
    assert down.trace_spans(trace_id="t", env="production") == {"available": False, "spans": []}


def test_a_spans_details_come_from_the_observer():
    obs = Observer(
        {
            "get_span_details": {
                "attributes": {"http.route": "/orders"},
                "resourceAttributes": {"service.name": "orders"},
            }
        }
    )
    got = OpenChoreoMcp(NoApi(), observer=obs).span_details(trace_id="t1", span_id="a1")
    assert got == {"attributes": {"http.route": "/orders"}, "resource": {"service.name": "orders"}}
    assert obs.calls == [("get_span_details", {"trace_id": "t1", "span_id": "a1"})]


def test_span_details_are_empty_without_an_observer_or_an_answer():
    assert OpenChoreoMcp(NoApi()).span_details(trace_id="t", span_id="s") == {}
    assert (
        OpenChoreoMcp(NoApi(), observer=Observer(fail={"get_span_details"})).span_details(trace_id="t", span_id="s")
        == {}
    )
    assert OpenChoreoMcp(NoApi(), observer=Observer({"get_span_details": "nonsense"})).span_details(
        trace_id="t", span_id="s"
    ) == {"attributes": {}, "resource": {}}
