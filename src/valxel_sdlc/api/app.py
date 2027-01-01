"""HTTP API and web app.

Run with `uvicorn --factory valxel_sdlc.api.app:create_app`.

Everything under /api needs a signed-in user (GitHub sign-in, or dev sign-in for local use).
Decisions are recorded as the signed-in user and are allowed only for a gate's approvers; intents
can be submitted only to lanes whose GitHub org the person belongs to. The built web app (web/)
is served from / when present.

With DATABASE_URL set, threads, the usage ledger and the feature index persist in Postgres;
without it, everything is in memory (useful for tests and quick demos).
"""

from __future__ import annotations

import logging
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from ..config import load_settings
from ..engine import FeatureEngine, InMemoryIndex, PostgresIndex
from ..gateway import InMemoryLedger, PostgresLedger
from ..services import build_services
from ..web.auth import AuthConfig, GitHubOAuth
from ..worksync import PostgresLinkStore, WorkSync
from .context import make_context
from .routers import auth as auth_routes
from .routers import evals, events, features, findings, intake, repo_governance, reports, signals, threads, workspaces
from .routers import support as support_routes
from .routers import traces as trace_routes
from .routers.signals import record_review_effort  # noqa: F401 - importable from here as before

WEB_DIST = Path(
    os.environ.get("VALXEL_WEB_DIST")
    or Path(os.environ.get("VALXEL_ROOT") or Path(__file__).resolve().parents[3]) / "web" / "dist"
)


log = logging.getLogger(__name__)
# Not recorded: sign-in records its own, and these are the app's own plumbing, read on every page.
_UNAUDITED = ("/api/auth/", "/api/healthz", "/api/events")
_UNAUDITED_PATHS = {"/api/me", "/api/me/notifications"}


def create_engine_from_env() -> tuple[FeatureEngine, Any]:
    from ..tenancy import PLATFORM, bound

    with bound(PLATFORM):  # setting up is the platform's work (valxel_sdlc.tenancy)
        return _create_engine_from_env()


def _create_engine_from_env() -> tuple[FeatureEngine, Any]:
    settings = load_settings()
    if settings.database_url:
        from langgraph.checkpoint.postgres import PostgresSaver
        from psycopg.rows import dict_row

        from ..tenancy import make_pool

        # Each connection says whose rows it may see, from the scope it is checked out in.
        pool = make_pool(settings.database_url, max_size=10,
                         kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row})
        from ..secret_scrub import ScrubbingSerde, keep_excerpts

        saver = keep_excerpts(PostgresSaver(pool, serde=ScrubbingSerde()))  # no secret reaches a feature's history
        saver.setup()
        from ..integrations.catalog import PostgresCatalog
        from ..ops.signals import PostgresSignalStore

        services = build_services(settings, ledger=PostgresLedger(pool), catalog=PostgresCatalog(pool))
        services.db_pool = pool
        from ..evals import PostgresEvalStore

        services.evals = PostgresEvalStore(pool)
        services.signals = PostgresSignalStore(pool)
        from ..outcomes.store import PostgresReadingStore

        services.readings = PostgresReadingStore(pool)
        from ..ops.cost import PostgresCostReviews

        services.cost_reviews = PostgresCostReviews(pool)
        from ..finops.ledger import PostgresCostLedger

        services.cost_ledger = PostgresCostLedger(pool)
        from ..ops.alarms import PostgresAlarmBoard

        services.alarms = PostgresAlarmBoard(pool)
        from ..ops.changes import PostgresChangeLog

        services.changes = PostgresChangeLog(pool)
        from ..ops.servicenow import PostgresReceipts

        services.change_receipts = PostgresReceipts(pool)
        from ..ops.inventory import PostgresSnapshots

        services.inventory_snapshots = PostgresSnapshots(pool)
        from ..pilot import PostgresEffortStore

        services.effort = PostgresEffortStore(pool)
        from ..confidence import PostgresOutcomeStore

        services.gate_outcomes = PostgresOutcomeStore(pool)
        from ..knowledge.selector import PostgresSelectionStore

        services.knowledge_selections = PostgresSelectionStore(pool)
        from ..knowledge.links import PostgresRecordLinks

        services.knowledge_links = PostgresRecordLinks(pool)
        from ..lessons import PostgresLessonStore

        services.lessons = PostgresLessonStore(pool)
        from ..provision_queue import PostgresProvisionQueue

        services.provision_queue = PostgresProvisionQueue(pool)
        from ..upkeep.register import PostgresFindingRegister

        services.findings = PostgresFindingRegister(pool)
        from ..workspaces import PostgresWorkspaceStore, Workspaces

        services.workspaces = Workspaces(PostgresWorkspaceStore(pool), services.settings.registry)
        from ..audit_events import Auditor, PostgresOutbox, sink_from_env

        services.audit = Auditor(PostgresOutbox(pool), sink_from_env())
        from ..services import make_connections

        services.connections = make_connections(services)
        work = WorkSync(services, PostgresLinkStore(pool),
                        os.environ.get("VALXEL_PUBLIC_URL") or "http://localhost:8080")
        from ..cluster import PostgresCluster
        from ..events import PostgresBus
        from ..run_queue import PostgresRunQueue, mode

        # VALXEL_RUN_QUEUE=postgres: work is queued for `valxel worker` processes (run_queue.py).
        queue = PostgresRunQueue(pool) if mode() == "postgres" else None
        return FeatureEngine(services, saver, PostgresIndex(pool), work=work,
                             bus=PostgresBus(pool, settings.database_url),
                             cluster=PostgresCluster(pool, settings.database_url), queue=queue), pool
    from langgraph.checkpoint.memory import InMemorySaver

    from ..secret_scrub import ScrubbingSerde, keep_excerpts

    services = build_services(settings, ledger=InMemoryLedger())
    return FeatureEngine(services, keep_excerpts(InMemorySaver(serde=ScrubbingSerde())), InMemoryIndex()), None


def prepare(engine: FeatureEngine, pool: Any, *, auth_mode: str) -> None:
    """What a server or a worker checks and sets up before it takes any work: strict mode's checks,
    and row-level security on every table (VALXEL_TENANCY)."""
    from .. import strict, tenancy

    if strict.enabled():  # refuse to serve while anything would quietly run as a stand-in
        strict.check(engine.services, auth_mode=auth_mode)
    if pool is None:
        return
    with tenancy.bound(tenancy.PLATFORM):
        from ..intake import PostgresIntakeStore

        PostgresIntakeStore(pool)  # its table, so the policies below cover it
        from ..web.sessions import PostgresSessions

        PostgresSessions(pool)  # revoked sessions: the platform's, not a workspace's
        from ..git_broker import PostgresEndedSessions, use_ended_store

        use_ended_store(PostgresEndedSessions(pool))  # sessions whose git passes the proxy refuses (fix 6)
        # Every table exists now: turn row-level security on (VALXEL_TENANCY=rls) or off.
        tenancy.apply(pool, engine.services.settings.registry)
        if tenancy.enforced():
            with pool.connection() as conn:
                why = tenancy.bypasses(conn)
            if why:  # Postgres never holds such a login to row-level security
                msg = (f"VALXEL_TENANCY is rls, but the database login is {why}: row-level security "
                       "doesn't apply to it. Connect as a role without SUPERUSER and BYPASSRLS.")
                if strict.enabled():
                    raise strict.StrictModeError(msg)
                log.warning(msg)


def forward_spans(cfg, body: bytes, kind: str, opener=None) -> int:
    """POST the browser's OTLP spans to the trace store; the store's answer, or 502 when unreachable."""
    import urllib.error
    import urllib.request

    req = urllib.request.Request(f"{cfg.endpoint}/v1/traces", data=body, method="POST",
                                 headers={"Content-Type": kind, **(cfg.headers or {})})
    try:
        with (opener or urllib.request.urlopen)(req, timeout=10) as resp:
            return int(resp.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)
    except OSError:
        return 502


def create_app(engine: FeatureEngine | None = None, auth: AuthConfig | None = None,
               oauth: GitHubOAuth | None = None, web_dist: Path | None = WEB_DIST) -> FastAPI:
    ctx = make_context(engine, auth, oauth)
    state, stores, auth = ctx.state, ctx.stores, ctx.auth

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if state["engine"] is None:
            state["engine"], state["pool"] = create_engine_from_env()
            prepare(state["engine"], state["pool"], auth_mode=auth.mode)
            if state["pool"] is not None:
                from ..intake import PostgresIntakeStore
                from ..tenancy import PLATFORM, bound
                from ..web.assistant_grants import PostgresGrants
                from ..web.sessions import PostgresSessions

                with bound(PLATFORM):
                    stores["intakes"] = PostgresIntakeStore(state["pool"])
                    stores["sessions"] = PostgresSessions(state["pool"])
                    stores["assistant_grants"] = PostgresGrants(state["pool"])
                    from ..web.oidc_provider import PostgresCodes, PostgresRefresh

                    stores["oidc_codes"] = PostgresCodes(state["pool"])  # Grafana's and MLflow's sign-ins
                    stores["oidc_refresh"] = PostgresRefresh(state["pool"])
            # Polls CI and OpenChoreo for features waiting on them; webhooks make it immediate. With a
            # run queue, API processes leave that to the workers (valxel worker): they run no agents.
            if os.environ.get("VALXEL_PROCESS", "").lower() != "api":
                state["engine"].start_watcher(float(os.environ.get("VALXEL_WATCH_INTERVAL_S", "30")))
        from .. import authz

        authz.record_to(state["engine"].services.audit)  # shadow-mode disagreements (ADR 0015)
        if mcp_server is not None:  # the MCP sessions live as long as the app
            async with mcp_server.session_manager.run():
                yield
        else:
            yield
        state["engine"].stop_watcher()
        if state["pool"] is not None:
            state["pool"].close()

    mcp_server = None
    app = FastAPI(title="Valxel SDLC", version="0.2.0", lifespan=lifespan)

    @app.middleware("http")
    async def tenant_scope(request: Request, call_next):
        """Each request sees the rows of the signed-in person's workspaces (valxel_sdlc.tenancy).
        A request nobody signed in to (sign-in, health, a webhook that checks its signature) does the
        platform's work, as it always has."""
        from .. import registry_reload, tenancy

        if state["engine"] is not None:  # a merged registration, within a minute (ADR 0018)
            registry_reload.maybe(state["engine"].services.settings)
        with tenancy.bound(tenancy.PLATFORM):  # who it is: memberships span workspaces
            who = ctx.signed_in(request) if state["engine"] is not None else None
            scope = (tenancy.workspaces_of(state["engine"].services.settings.registry, ctx.lanes_for(who))
                     if who is not None else tenancy.PLATFORM)
        with tenancy.bound(scope, who.login if who is not None else ""):
            return await call_next(request)
    https = (auth.public_url or os.environ.get("VALXEL_PUBLIC_URL", "")).startswith("https://")

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        """On every response (review finding 15): no other site may frame the app (clickjacking), no
        plugins or base-tag tricks, no MIME sniffing, and over https, HSTS. The app's own pages
        frame mockups and previews, so the policy limits who frames it, not what it frames."""
        response = await call_next(request)
        h = response.headers
        h.setdefault("Content-Security-Policy", "frame-ancestors 'none'; base-uri 'self'; object-src 'none'")
        h.setdefault("X-Frame-Options", "DENY")
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        if https:
            h.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        return response

    @app.middleware("http")
    async def meter_requests(request: Request, call_next):
        """Each API request counted and timed by route template (valxel_sdlc.metrics)."""
        if not request.url.path.startswith("/api/"):
            return await call_next(request)
        from .. import metrics

        started = time.monotonic()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            route = getattr(request.scope.get("route"), "path", "") or "unmatched"
            metrics.request(request.method, route if route.startswith("/api/") or route == "unmatched"
                            else "/api" + route, status, time.monotonic() - started)

    @app.get("/internal/sessions/ended", include_in_schema=False)
    def ended_sessions(request: Request, since: int = 0):
        """Sessions that ended before their git passes expired, for the egress proxy (git_broker,
        fix 6). The bearer is derived from the broker key, which only the tool and the proxy hold;
        without the broker there is nothing here. Network policy lets only the proxy reach it."""
        import hmac

        from fastapi.responses import JSONResponse, Response

        from ..git_broker import ended_store, ended_token, key

        k = key()
        got = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        if not k:
            return Response(status_code=404)
        if not hmac.compare_digest(got.encode(), ended_token(k).encode()):
            return Response(status_code=401)
        rows, cursor = ended_store().since(max(0, int(since)))
        return JSONResponse({"ended": rows, "cursor": cursor})

    @app.post("/internal/estate-mapper/publisher-token", include_in_schema=False)
    def estate_publisher_token(request: Request):
        """The runtime publisher's permission to send one workspace's facts straight to Estate Mapper
        (integrations/estate_publisher.py). Its pod's own token says who it is, checked with the cluster's API;
        without publishers in the chart there is nothing here."""
        from fastapi.responses import JSONResponse, Response

        from ..integrations import estate_publisher as pub
        from ..integrations.estate_mapper import EstateMapperError
        from ..pause import why

        known = pub.publishers()
        services = state["engine"].services if state["engine"] is not None else None
        kube = getattr(getattr(getattr(services, "estate_mapper", None), "scale", None), "kube", None)
        if not known or services is None or kube is None or pub.public(request.url.hostname or ""):
            return Response(status_code=404)
        who = pub.identify(request.headers.get("authorization", ""), known, kube)
        if not who:
            return Response(status_code=401)
        ws = known[who]
        kw = {"actor": who, "actor_type": "service", "resource": ("workspace", [ws]), "workspace": ws}
        if reason := why(ws, getattr(services.workspaces, "paused", None)):
            services.audit.record("estate.publish", outcome="denied", reason=reason, **kw)
            return JSONResponse({"detail": reason}, status_code=403)
        services.audit.record("estate.publish", **kw)  # unrecorded, it isn't given
        try:
            return JSONResponse({"access_token": services.estate_mapper.publisher_token(ws, who)},
                                headers={"Cache-Control": "no-store"})
        except EstateMapperError as exc:
            log.warning("%s may not publish yet: %s", ws, exc)
            return Response(status_code=503)

    @app.get("/internal/grader/cases", include_in_schema=False)
    def grader_cases(request: Request, after: int = 0, limit: int = 200):
        """The grader's feed (valxel_sdlc.grader.feed, ADR 0018): eval cases in the order they were
        written, read-only. The bearer is derived from VALXEL_GRADER_KEY, which only the tool and the
        grader hold; without it there is nothing here. Network policy lets only the grader reach it."""
        from fastapi.responses import JSONResponse, Response

        from ..grader import feed

        k = feed.key()
        if not k:
            return Response(status_code=404)
        if not feed.allowed(request.headers.get("authorization", ""), k):
            return Response(status_code=401)
        store = getattr(state["engine"].services, "evals", None) if state["engine"] is not None else None
        if store is None or not hasattr(store, "since"):
            return Response(status_code=404)
        return JSONResponse(feed.page(store, after, limit))

    @app.post("/internal/grader/proposals", include_in_schema=False)
    async def grader_proposals(request: Request):
        """The grader flags stored cases for the tool's owners (ADR 0018, T-207): a flag, never a decision.
        Same bearer as the feed; nothing here without VALXEL_GRADER_KEY."""
        from fastapi.responses import JSONResponse, Response

        from .. import evals
        from ..grader import feed

        k = feed.key()
        if not k or state["engine"] is None:
            return Response(status_code=404)
        if not feed.allowed(request.headers.get("authorization", ""), k):
            return Response(status_code=401)
        store = state["engine"].services.evals
        body = await request.json()
        flagged = [p["case_id"] for p in (body.get("proposals") or [])[:100]
                   if store is not None and evals.propose(store, str(p.get("case_id", "")), list(p.get("why") or []),
                                                    str(p.get("cause") or ""))]
        return JSONResponse({"flagged": flagged})

    @app.post("/internal/grader/floors", include_in_schema=False)
    async def grader_floors(request: Request):
        """The grader's critic probes found these products' critics below their floor (ADR 0018). It only
        adds scrutiny: a second critic, no quick reads, a blocking second opinion on code review."""
        from fastapi.responses import JSONResponse, Response

        from ..grader import feed
        from ..safe_mode import FLOOR_NOTE

        k = feed.key()
        if not k or state["engine"] is None:
            return Response(status_code=404)
        if not feed.allowed(request.headers.get("authorization", ""), k):
            return Response(status_code=401)
        body = await request.json()
        known = state["engine"].services.settings.registry
        below = {str(key): float(v) for key, v in (body.get("below") or {}).items()
                 if str(key).split("/", 1)[0] in known and 0.0 <= float(v) <= 1.0}
        state["engine"].cluster.put(FLOOR_NOTE, below)
        return JSONResponse({"below": below})

    def _grader_only(request: Request):
        from fastapi.responses import Response

        from ..grader import feed

        k = feed.key()
        if not k or state["engine"] is None:
            return Response(status_code=404)
        if not feed.allowed(request.headers.get("authorization", ""), k):
            return Response(status_code=401)
        return None

    @app.get("/internal/grader/requests", include_in_schema=False)
    def grader_requests(request: Request):
        """What the tool asks the grader to do (grader/requests.py)."""
        from fastapi.responses import JSONResponse

        from ..grader import requests as grader_requests

        refused = _grader_only(request)
        return refused or JSONResponse({"requests": grader_requests.pending(state["engine"].cluster)})

    @app.post("/internal/grader/results", include_in_schema=False)
    async def grader_results(request: Request):
        """A request's result; the tool acts on it with its own credentials. A result for a request that
        isn't queued is ignored, so the grader can't post a status the tool didn't ask for."""
        from fastapi.responses import JSONResponse

        from .. import safe_mode
        from ..grader import requests as grader_requests

        refused = _grader_only(request)
        if refused is not None:
            return refused
        body = await request.json()
        eng_ = state["engine"]
        req = grader_requests.take(eng_.cluster, str(body.get("id") or ""))
        if req is None:
            return JSONResponse({"taken": False})
        res = body.get("result") or {}
        if req["kind"] == "safe_mode":
            safe_mode.record_check(eng_.cluster, req["product_id"], source="replay",
                                   normal=res.get("normal"), says=str(res.get("says") or "")[:500])
        else:
            ok = res.get("state") == "passed"
            eng_.services.github.set_status(repo=req["repo"], sha=req["head"], context=grader_requests.STATUS,
                                            state="success" if ok else "failure",
                                            description=str(res.get("says") or "")[:140])
        return JSONResponse({"taken": True})

    def _eval_driver(request: Request):
        """The driver's routes exist only in an eval install (eval_install.py) and answer only the
        grader's bearer: elsewhere, and to anyone else, there is nothing here."""
        from fastapi.responses import Response

        from .. import eval_install as isolation
        from ..grader import feed

        k = feed.key()
        if not k or not isolation.allowed() or state["engine"] is None:
            return Response(status_code=404)
        if not feed.allowed(request.headers.get("authorization", ""), k):
            return Response(status_code=401)
        return None

    @app.post("/internal/evals/features", include_in_schema=False)
    async def eval_seed_feature(request: Request):
        """A feature from an eval case, seeded at its phase (ADR 0018, T-203), by the driver."""
        from fastapi.responses import JSONResponse

        from .. import eval_install as isolation

        refused = _eval_driver(request)
        if refused is not None:
            return refused
        body = await request.json()
        fid = state["engine"].create(product_id=str(body["product_id"]), title=str(body.get("title") or "eval case"),
                                     description=str(body.get("description") or ""), created_by=isolation.DRIVER,
                                     not_duplicate_reason="an eval case", background=True,
                                     eval_seed=body.get("seed") or None)
        return JSONResponse({"feature_id": fid}, status_code=201)

    @app.post("/internal/evals/features/{feature_id}/drive", include_in_schema=False)
    async def eval_drive_feature(feature_id: str, request: Request):
        """Decide what's waiting as the case says people did, as the test approver (eval install only)."""
        from fastapi.responses import JSONResponse

        from .. import eval_install as isolation

        refused = _eval_driver(request)
        if refused is not None:
            return refused
        body = await request.json()
        busy = JSONResponse({"status": "running", "pending": [{"type": "running"}]})  # poll again
        if state["engine"].is_running(feature_id):
            return busy
        try:
            view = state["engine"].auto_drive(feature_id, approver=isolation.TEST_APPROVER,
                                              decisions=body.get("decisions") or {},
                                              max_steps=int(body.get("max_steps") or 5))
        except KeyError:  # created in the background: its first state isn't saved yet
            return JSONResponse({"status": "starting", "pending": [{"type": "starting"}]})
        except RuntimeError:
            if state["engine"].is_running(feature_id):  # it started between the check and the decision
                return busy
            raise
        return JSONResponse({"status": view.get("status"), "pending": state["engine"].pending(feature_id)})

    @app.get("/metrics", include_in_schema=False)
    def prometheus_metrics(request: Request):
        """Prometheus text for this replica (valxel_sdlc.metrics), with VALXEL_METRICS_TOKEN as a
        bearer token. Without the setting there is nothing here."""
        import hmac

        from fastapi.responses import PlainTextResponse, Response

        from .. import metrics

        want = os.environ.get("VALXEL_METRICS_TOKEN", "")
        got = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        if not want:
            return Response(status_code=404)
        if not hmac.compare_digest(got.encode(), want.encode()):
            return Response(status_code=401)
        eng_ = state["engine"]
        return PlainTextResponse(metrics.REGISTRY.text(metrics.gauges(eng_) if eng_ is not None else {}),
                                 media_type="text/plain; version=0.0.4")

    @app.middleware("http")
    async def audit_requests(request: Request, call_next):
        """Every request that changes something, and how it went, to the audit trail
        (valxel_sdlc.audit_events): refused attempts too. Sign-in records its own."""
        path = request.url.path
        reads = os.environ.get("VALXEL_AUDIT_READS", "all").lower() != "off"
        if (request.method in ("HEAD", "OPTIONS") or not path.startswith("/api/") or state["engine"] is None
                or path.startswith(_UNAUDITED) or path in _UNAUDITED_PATHS or (request.method == "GET" and not reads)):
            return await call_next(request)
        response = await call_next(request)
        from fastapi.concurrency import run_in_threadpool

        try:
            await run_in_threadpool(_audit_request, request, response.status_code)
        except Exception:  # done already: say it went unrecorded, loudly, rather than report a failure
            log.exception("audit record for %s %s not written", request.method, path)
        return response

    def _refused_token(via: str, why: str) -> None:
        if state["engine"] is not None:
            state["engine"].services.audit.record(f"{via}.refused", actor="anonymous", actor_type="service",
                                                  resource=(via, [via]), outcome="denied", reason=why)

    def _audit_request(request: Request, status: int) -> None:
        from .. import tenancy
        from ..web.auth import SESSION_COOKIE

        with tenancy.bound(tenancy.PLATFORM):
            who = ctx.signed_in(request)
        session = (ctx.signer.loads(request.cookies.get(SESSION_COOKIE)) or {}) if who else {}
        via = str(session.get("via") or "") if session.get("idp") == "mcp" else ""
        route = getattr(request.scope.get("route"), "path", "") or request.url.path
        route = route if route.startswith("/api/") else "/api" + route  # the API router's own paths lack it
        params = {k: str(v) for k, v in (request.scope.get("path_params") or {}).items()}
        rtype = route.removeprefix("/api/").split("/", 1)[0] or "api"
        webhook = route.startswith(("/api/signals", "/api/webhooks", "/api/github"))
        outcome = "success" if status < 400 else "denied" if status in (401, 403) else "failure"
        state["engine"].services.audit.record(
            "api.read" if request.method == "GET" else f"api.{request.method.lower()}",
            actor=who.login if who else ("webhook" if webhook else "anonymous"),
            actor_type="user" if who else "service", resource=(rtype, list(params.values()) or [route]),
            outcome=outcome, workspace=params.get("workspace", ""), product=params.get("product_id", ""),
            client=str(session.get("client") or "") if via else "",
            details={"route": route, "status": status, "via": via,
                     **({"scope": str(session.get("scope") or "")} if via else {})})

    @app.middleware("http")
    async def trace_requests(request: Request, call_next):
        """Each API request is a server span, continuing the browser's trace (its traceparent header);
        what the request queues continues it too (run_queue.py). Nothing when tracing is off."""
        tel = state["engine"].services.telemetry if state["engine"] is not None else None
        if tel is None or not tel.enabled or not request.url.path.startswith("/api/"):
            return await call_next(request)
        route = request.url.path  # ids, not names, are in paths (web/src/telemetry.ts)
        with tel.request_span(request.method, route, request.headers.get("traceparent", "")) as span:
            response = await call_next(request)
            if span is not None:
                span.set_attribute("http.response.status_code", response.status_code)
            return response

    @app.post("/otlp/v1/traces")
    async def browser_traces(request: Request):
        """The browser's spans, forwarded to the trace store (VALXEL_OTEL_ENDPOINT), so the collector
        isn't exposed to the internet and the browser needs no build-time endpoint. Signed-in people
        only; at most 1 MB."""
        from fastapi.concurrency import run_in_threadpool
        from fastapi.responses import Response

        tel = state["engine"].services.telemetry if state["engine"] is not None else None
        if tel is None or not tel.enabled or not tel.cfg.endpoint:
            return Response(status_code=404)
        if ctx.signed_in(request) is None:
            return Response(status_code=401)
        body = await request.body()
        if len(body) > 1_000_000:
            return Response(status_code=413)
        kind = request.headers.get("content-type", "application/json").split(";")[0]
        if kind not in ("application/json", "application/x-protobuf"):
            return Response(status_code=415)
        status = await run_in_threadpool(forward_spans, tel.cfg, body, kind)
        return Response(status_code=status)

    api = APIRouter(prefix="/api")
    for group in (auth_routes, signals, evals, features, findings, workspaces, reports, threads, intake, events,
                  support_routes, trace_routes, repo_governance):
        api.include_router(group.build(ctx))
    app.include_router(api)

    # --- MCP (api/mcp.py): a person's assistant, acting as them through the API above ---
    from . import mcp as mcp_api

    mcp_settings = mcp_api.settings_from_env(auth)
    if mcp_settings is not None:
        from starlette.routing import Route

        verifier = mcp_api.PersonVerifier(mcp_settings["issuer"], mcp_settings["domain"], mcp_settings["client_ids"],
                                          kind=mcp_settings["kind"], profile=mcp_settings["profile"],
                                          audience=mcp_settings["audience"])
        mcp_server = mcp_api.build(app, ctx.signer, verifier, mcp_settings["resource"],
                                   refused=lambda why: _refused_token("mcp", why),
                                   grants=lambda: ctx.stores["assistant_grants"])
        mcp_app = mcp_server.streamable_http_app(streamable_http_path="/mcp", stateless_http=True, json_response=True,
                                                 host=urlparse(auth.public_url).hostname or "127.0.0.1")
        # Its own routes (with its bearer-token middleware), ahead of the web app's catch-all.
        app.router.routes[:0] = [Route("/mcp", endpoint=mcp_app),
                                 Route("/.well-known/oauth-protected-resource/mcp", endpoint=mcp_app)]

    # --- A2A (api/a2a.py): the intake and incident agents, for other agents acting for a person ---
    a2a_settings = mcp_api.settings_from_env(auth, "VALXEL_A2A_CLIENT_IDS", "/a2a")
    if a2a_settings is not None:
        from . import a2a

        a2a_verifier = mcp_api.PersonVerifier(a2a_settings["issuer"], a2a_settings["domain"],
                                              a2a_settings["client_ids"], kind=a2a_settings["kind"],
                                              profile=a2a_settings["profile"], audience=a2a_settings["audience"])
        app.router.routes[:0] = a2a.build(app, ctx.signer, a2a_verifier, auth.public_url, app.version,
                                          refused=lambda why: _refused_token("a2a", why),
                                          grants=lambda: ctx.stores["assistant_grants"])

    # --- web app ---
    if web_dist and (web_dist / "index.html").is_file():
        app.mount("/assets", StaticFiles(directory=web_dist / "assets"), name="assets")

        root = os.path.realpath(web_dist)

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str) -> FileResponse:
            # Inside web/dist only: the containment check comes before anything touches the path.
            candidate = os.path.realpath(os.path.join(root, path))
            if path and candidate.startswith(root + os.sep) and os.path.isfile(candidate):
                return FileResponse(candidate)
            return FileResponse(os.path.join(root, "index.html"))

    return app

