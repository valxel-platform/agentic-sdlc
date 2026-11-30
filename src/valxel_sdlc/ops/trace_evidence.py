"""Evidence from the incident's own requests, for triage (ops/incident.py).

The incident's signals name requests by trace id (error reports and alerts carry it; correlate.py
joins on it). For a few of them, this reads what the instrumentation kept, through the same
places triage already reads from, and turns it into a short brief:

- the request's spans (OpenChoreo's observer, query_trace_spans and get_span_details): which call
  failed and with what status, the slowest hop, and the agent's steps (gen_ai span names), from
  structure only: span attributes are kept only from a short list of structural keys (route,
  status code, method, error type, model, tool name), never content;
- the image that was running (the spans' service.version), and from it the release, feature and
  commit that put it there (trace_links.built_by): the change actually running, not a guess from
  "recent changes";
- the request's own log lines (the observer's logs, searched for the trace id);
- the error's exception type and innermost in-app frames (GlitchTip's latest event), and its
  message only for products whose reviewed data class is general.

Everything is best effort: whatever can't be read is said, and triage works from the rest. The
brief goes to the agent wrapped as untrusted, like the logs.
"""

from __future__ import annotations

import logging

from . import error_tracking
from .correlate import trace_ids

log = logging.getLogger(__name__)

MAX_TRACES = 3
MAX_LOG_LINES = 15
GEN_AI = ("invoke_agent", "execute_tool", "chat", "create_agent", "embeddings", "text_completion")
# Structural span attributes triage may see; anything else (bodies, prompts, headers, ids) is left out.
KEEP = ("http.route", "http.request.method", "http.response.status_code", "url.path", "rpc.system", "rpc.service",
        "rpc.method", "rpc.grpc.status_code", "db.system", "db.system.name", "db.operation.name",
        "messaging.system", "messaging.operation.type", "messaging.destination.name", "error.type",
        "exception.type", "gen_ai.operation.name", "gen_ai.request.model", "gen_ai.tool.name",
        "gen_ai.agent.name", "server.address", "peer.service")
RESOURCE = ("service.name", "service.version", "deployment.environment.name")


def chosen(signals: list[dict]) -> list[str]:
    """The trace ids to read: those most signals share first, then the newest."""
    counts: dict[str, int] = {}
    order: list[str] = []
    for sig in reversed(signals or []):
        for t in sorted(trace_ids(sig)):
            if t not in counts:
                order.append(t)
            counts[t] = counts.get(t, 0) + 1
    return sorted(order, key=lambda t: -counts[t])[:MAX_TRACES]


def keep_attrs(attrs: dict) -> dict:
    return {k: str(v)[:120] for k, v in (attrs or {}).items() if k in KEEP}


def summarize(spans: list[dict], details: dict[str, dict]) -> dict:
    """The failing hop, the slowest one and the agent's steps, from a trace's spans."""
    by_id = {s["span_id"]: s for s in spans}
    errors = [s for s in spans if s.get("status") == "error"]

    def depth(s: dict) -> int:
        n, seen = 0, set()
        while s.get("parent") in by_id and s["span_id"] not in seen:
            seen.add(s["span_id"])
            s, n = by_id[s["parent"]], n + 1
        return n

    # The deepest erroring span is usually where the failure started; its parents report it.
    first_error = max(errors, key=depth) if errors else None
    root = next((s for s in spans if s.get("parent") not in by_id), spans[0] if spans else None)
    slowest = max((s for s in spans if s is not root), key=lambda s: s.get("duration_ms", 0), default=None)
    agent = [s for s in spans if s.get("name", "").split(" ", 1)[0] in GEN_AI]
    out: dict = {"spans": len(spans), "errors": len(errors)}
    if root:
        out["request"] = {"name": root["name"], "duration_ms": root.get("duration_ms", 0),
                          "status": root.get("status")}
    for key, span in (("failed_at", first_error), ("slowest", slowest)):
        if span:
            d = details.get(span["span_id"]) or {}
            service = (d.get("resource") or {}).get("service.name")
            out[key] = {"name": span["name"], "duration_ms": span.get("duration_ms", 0), "status": span.get("status"),
                        **({"message": span["message"]} if span.get("message") and key == "failed_at" else {}),
                        **({"service": service} if service else {}),
                        **({"attributes": keep_attrs(d.get("attributes") or {})} if d.get("attributes") else {})}
    if agent:
        out["agent_steps"] = [f"{s['name']} ({s.get('duration_ms', 0)} ms, {s.get('status')})" for s in agent[:12]]
    return out


def read_spans(oc, tid: str, env: str, project, namespace) -> tuple[list[dict], dict[str, dict]]:
    """A trace's spans and the details of the few that matter (errors, the root, the slowest)."""
    try:
        got = oc.trace_spans(trace_id=tid, env=env, project=project, namespace=namespace)
    except Exception:  # noqa: BLE001 - a read that fails is said, not fatal
        return [], {}
    spans = got.get("spans") or [] if got.get("available") else []
    if not spans:
        return [], {}
    ids = {s["span_id"] for s in spans}
    wanted = {s["span_id"] for s in spans if s.get("status") == "error"}
    wanted |= {s["span_id"] for s in spans if s.get("parent") not in ids}
    wanted.add(max(spans, key=lambda s: s.get("duration_ms", 0))["span_id"])
    details: dict[str, dict] = {}
    for sid in sorted(wanted)[:6]:
        try:
            details[sid] = oc.span_details(trace_id=tid, span_id=sid, env=env, namespace=namespace) or {}
        except Exception:  # noqa: BLE001 - one span's details are a nicety
            details[sid] = {}
    return spans, details


def _changes(services, product_id: str, versions: list[str]) -> list[dict]:
    """The features whose releases put those images there (trace_links.built_by, via the engine)."""
    built = getattr(services, "built_by", None)
    found: list[dict] = []
    for v in versions:
        try:
            found += built(product_id, v) if callable(built) else []
        except Exception:  # the change lookup is best effort (logged)
            log.info("built_by failed for %s", v, exc_info=True)
    return [{"feature_id": c["feature_id"], "title": c.get("title", ""), "release": c.get("release", ""),
             "commits": sorted({d.get("sha", "")[:12] for d in c.get("deployments") or []} - {""})}
            for c in found[:3]]


def _logs(oc, comp: str, tid: str, env: str, project, namespace) -> list[str]:
    try:
        lines = oc.observe(component=comp, env=env, project=project, namespace=namespace, minutes=360,
                           search=tid).get("logs") or []
    except Exception:  # noqa: BLE001 - no logs is said by their absence
        return []
    return [line for line in lines if tid in line][:MAX_LOG_LINES]


def gather(services, *, product_id: str, signals: list[dict], component: str, runtime: dict,
           data_class: str, env: str = "production") -> dict:
    """The brief for up to MAX_TRACES of the incident's requests: {"traces", "errors", "notes"}."""
    oc = services.openchoreo
    project, namespace = runtime.get("openchoreo_project"), runtime.get("namespace")
    comp = (runtime.get("components") or {}).get(component, component) if component else ""
    notes: list[str] = []
    out: list[dict] = []
    for tid in chosen(signals):
        one: dict = {"trace_id": tid}
        spans, details = read_spans(oc, tid, env, project, namespace)
        if not spans:
            notes.append(f"{tid}: no spans from the observability plane (sampled out, not indexed yet, "
                         "or unavailable)")
        else:
            one.update(summarize(spans, details))
            versions = sorted({str((d.get("resource") or {}).get("service.version") or "")
                               for d in details.values()} - {""})
            if versions:
                one["running"] = versions
                changes = _changes(services, product_id, versions)
                if changes:
                    one["changes"] = changes
        if comp:
            one["logs"] = _logs(oc, comp, tid, env, project, namespace)
        out.append(one)
    # The errors behind the signals: their exception and where it was thrown.
    base, token = _glitchtip(runtime), error_tracking.api_token(product_id)
    named = [s for s in signals if (s.get("labels") or {}).get("issue")][-3:]
    errors = [e for e in (error_tracking.stack(s, base, token, with_message=data_class == "general")
                          for s in named) if e]
    if named and not base:
        notes.append("error reports named, but the product's GlitchTip address isn't set (runtime.error_tracking.url)")
    return {"traces": out, "errors": errors, "notes": notes}


def _glitchtip(runtime: dict) -> str:
    et = runtime.get("error_tracking") or {}
    return str(et.get("url") or "") if et.get("provider") == "glitchtip" else ""


def brief(evidence: dict) -> tuple[list[str], list[str]]:
    """Lines for the triage prompt: (structure, logs). Logs are separate so they can be left out of
    the eval case for products whose data class isn't general."""
    lines: list[str] = []
    logs: list[str] = []
    for t in evidence.get("traces") or []:
        head = f"Trace {t['trace_id']}"
        req = t.get("request")
        lines.append(head + (f": {req['name']}, {req['duration_ms']} ms, {req['status']}, "
                             f"{t.get('spans', 0)} spans, {t.get('errors', 0)} with errors" if req else ": no spans"))
        if t.get("failed_at"):
            f = t["failed_at"]
            lines.append(f"  failed at: {f['name']}" + (f" in {f['service']}" if f.get("service") else "")
                         + f" ({f['duration_ms']} ms)" + (f": {f['message']}" if f.get("message") else "")
                         + (f" {f['attributes']}" if f.get("attributes") else ""))
        if t.get("slowest"):
            s = t["slowest"]
            lines.append(f"  slowest hop: {s['name']}" + (f" in {s['service']}" if s.get("service") else "")
                         + f" ({s['duration_ms']} ms, {s['status']})")
        for step in t.get("agent_steps") or []:
            lines.append(f"  agent step: {step}")
        if t.get("running"):
            lines.append(f"  running: {', '.join(t['running'])}")
        for c in t.get("changes") or []:
            lines.append(f"  that image came from {c['feature_id']} {c['title']} (release {c['release'] or '?'}, "
                         f"commits {', '.join(c['commits']) or '?'})")
        logs += [f"[{t['trace_id'][:8]}] {line}" for line in t.get("logs") or []]
    for e in evidence.get("errors") or []:
        lines.append(f"Error issue {e['issue']}: {e['type'] or 'exception'}"
                     + (f": {e['message']}" if e.get("message") else ""))
        lines += [f"  at {frame}" for frame in e.get("frames") or []]
    lines += [f"(not read: {n})" for n in evidence.get("notes") or []]
    return lines, logs
