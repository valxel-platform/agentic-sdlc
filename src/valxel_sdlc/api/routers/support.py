"""The Support page, and the tool as Grafana's and MLflow's sign-in (valxel_sdlc.support,
web/oidc_provider.py).

    GET  /api/support                     the products the person may support, with their links
    GET  /api/support/{product}           one product: links, and its MLflow access if they're an admin
    PUT  /api/support/{product}/settings  which groups may open its agent traces (admins)
    GET  /api/support/open                opens Grafana or MLflow for one product, in a new window
    GET  /api/support/{product}/logs      a component's log lines, through the environment's observer
    GET  /api/support/{product}/traces/{trace_id}   one request's spans, through the observer

    GET  /api/oidc/.well-known/openid-configuration, /api/oidc/jwks
    GET  /api/oidc/authorize              only after /api/support/open, for the product opened
    POST /api/oidc/token                  Grafana's and oauth2-proxy's servers
    GET  /api/oidc/userinfo
"""

from __future__ import annotations

import base64
import html
import logging
import time
import urllib.parse
from types import SimpleNamespace
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel

from ... import authz, support, trace_links
from ...ops import trace_evidence
from ...web.oidc_provider import NOTE_COOKIE, NOTE_TTL, OIDCError, claims_for, provider_from_env

log = logging.getLogger(__name__)


class SupportSettingsIn(BaseModel):
    mlflow_groups: list[str]


def _page(status: int, title: str, message: str) -> HTMLResponse:
    """A plain page in the tool, for a sign-in it won't complete."""
    body = (f"<!doctype html><meta charset=utf-8><title>{html.escape(title)}</title>"
            f"<main style='font:16px/1.6 system-ui;max-width:36rem;margin:4rem auto'><h1 style='font-size:20px'>"
            f"{html.escape(title)}</h1><p>{html.escape(message)}</p>"
            "<p><a href='/support'>Open the Support page</a></p></main>")
    return HTMLResponse(body, status_code=status)


def build(ctx: SimpleNamespace) -> APIRouter:
    api = APIRouter()
    auth, signer, eng = ctx.auth, ctx.signer, ctx.eng
    current_user, lanes_for, role_in = ctx.current_user, ctx.lanes_for, ctx.role_in
    provider = provider_from_env()

    def workspaces():
        return eng().services.workspaces

    def workspace_of(product_id: str) -> str:
        entry = eng().services.settings.registry.get(product_id)
        if entry is None:
            raise HTTPException(404, f"No product {product_id}")
        return getattr(entry, "workspace", "") or ""

    def runtime_of(product_id: str) -> dict:
        """product.yaml's runtime (where it runs: its clusters, whether it shares the workspace's)."""
        try:
            return dict(eng().services.snapshot(product_id).product.runtime or {})
        except Exception:  # unreadable governance: its own clusters by name
            log.warning("support: no runtime for %s", product_id, exc_info=True)
            return {}

    def mlflow_groups(product_id: str, runtime: dict | None = None) -> list[str]:
        ws, store = workspace_of(product_id), workspaces()
        rt = runtime_of(product_id) if runtime is None else runtime
        scope = support.mlflow_scope(product_id, ws, rt)
        return store.support(scope).get("mlflow_groups", []) if store is not None and ws else []

    def granted(user, product_id: str, runtime: dict | None = None) -> support.Access:
        groups = mlflow_groups(product_id, runtime)
        return support.access(user, product_id, workspace_of(product_id), lanes_for(user), groups)

    def opens(user, product_id: str, wants: str, today: bool, data_class: str = "") -> bool:
        """Today's answer (support.access, may_read), with the rule's beside it."""
        resource, facts = ctx.product_facts(product_id)
        return ctx.allowed(user, "support.open", resource,
                           {**facts, "wants": wants, "mlflow_groups": mlflow_groups(product_id),
                            "data_class": data_class}, today)

    def audit(user, product_id: str, action: str, detail: dict) -> None:
        store, ws = workspaces(), workspace_of(product_id)
        if store is not None and ws:
            store.store.audit(ws, user.login, action, {"product": product_id, **detail})
        log.info("support %s: %s %s %s", action, user.login, product_id, detail)

    # ------------------------------------------------------------------ the Support page

    @api.get("/support")
    def products(user=Depends(current_user)) -> dict:
        reg = eng().services.settings.registry
        out = []
        for pid in sorted(reg):
            rt = runtime_of(pid)
            a = granted(user, pid, rt)
            if a.grafana or a.mlflow:
                out.append({"product": pid, "name": getattr(reg[pid], "name", "") or pid,
                            "links": support.links(pid, a, support.clusters(pid, rt), support.shares(rt), rt)})
        return {"products": out, "configured": bool(provider)}

    # Before /support/{product_id}, which would otherwise take "open" as a product.
    @api.get("/support/open")
    def open_(request: Request, product: str, to: str, plane: str = "", user=Depends(current_user)):
        """Leaves a two-minute note of what this person is opening, then sends them on: Grafana's or
        oauth2-proxy's sign-in comes straight back to /api/oidc/authorize, which honours only the note."""
        if provider is None:
            raise HTTPException(503, "Sign-in for Grafana and MLflow isn't set up in this installation")
        if to not in ("grafana", "mlflow") or (to == "mlflow" and plane not in support.PLANES):
            raise HTTPException(400, "to is grafana, or mlflow with a plane (prod or nonprod)")
        if not opens(user, product, to, granted(user, product).allows(to)):
            raise HTTPException(403, f"You can't open {to} for {product}")
        if to == "grafana":
            target = f"{support.grafana_url()}/login/generic_oauth"
        else:
            rt = runtime_of(product)
            target = (f"{support.mlflow_url(support.clusters(product, rt)[plane], rt)}/oauth2/start?rd="
                      + urllib.parse.quote(support.MLFLOW_LANDING, safe=""))
        if not target.startswith("http"):
            raise HTTPException(503, f"{to} isn't configured for this installation")
        note = signer.dumps({"to": to, "product": product, "plane": plane if to == "mlflow" else "",
                             "login": user.login, "exp": int(time.time()) + NOTE_TTL})
        resp = RedirectResponse(target, status_code=303)
        resp.set_cookie(NOTE_COOKIE, note, max_age=NOTE_TTL, httponly=True, samesite="lax",
                        secure=auth.secure_cookies, path="/api/oidc")
        return resp

    @api.get("/support/{product_id}")
    def product(product_id: str, user=Depends(current_user)) -> dict:
        rt = runtime_of(product_id)
        a = granted(user, product_id, rt)
        if not opens(user, product_id, "page", bool(a.grafana or a.mlflow)):
            raise HTTPException(403, "You can't support this product")
        ws = workspace_of(product_id)
        sc = support.scope(product_id, rt)
        data_class = str(getattr(eng().services.settings.registry.get(product_id), "data_class", "") or "")
        out: dict = {"product": product_id, "grafana_role": a.grafana, "mlflow": a.mlflow,
                     "links": support.links(product_id, a, support.clusters(product_id, rt), support.shares(rt), rt),
                     "observe": {"components": list(sc.components), "environments": list(sc.environments),
                                 "logs": support.may_read(a, "logs", data_class),
                                 "traces": support.may_read(a, "traces", data_class)}}
        store = workspaces()
        if store is not None and ws and role_in(user, ws) in support.EDITOR_ROLES:
            scope = support.mlflow_scope(product_id, ws, rt)
            sharing = [pid for pid in sorted(eng().services.settings.registry)
                       if workspace_of(pid) == ws and support.mlflow_scope(pid, ws, runtime_of(pid)) == scope]
            out["settings"] = {**store.support(scope), "shared_by": sharing if scope == ws else [],
                               "groups": [{"slug": g["slug"], "name": g["name"]} for g in store.groups(ws)]}
        return out

    # ------------------------------------------------------------------ logs and request traces

    def reading(user, product_id: str, what: str, env: str) -> tuple[support.Scope, str]:
        """The product's scope and data class, once the person may read `what` there, else 403/404."""
        reg = eng().services.settings.registry
        if product_id not in reg:
            raise HTTPException(404, f"No product {product_id}")
        rt = runtime_of(product_id)
        sc = support.scope(product_id, rt)
        data_class = str(getattr(reg[product_id], "data_class", "") or "")
        if not opens(user, product_id, what, support.may_read(granted(user, product_id, rt), what, data_class),
                     data_class):
            raise HTTPException(403, f"You can't read {product_id}'s {what}"
                                + (": its log lines open only for groups a workspace admin allows"
                                   if what == "logs" and granted(user, product_id, rt).grafana else ""))
        if env not in sc.environments:
            raise HTTPException(400, f"{product_id} runs in {', '.join(sc.environments)}")
        return sc, data_class

    @api.get("/support/{product_id}/logs")
    def logs(product_id: str, component: str, env: str = "production", minutes: int = 60, search: str = "",
             until: str = "", user=Depends(current_user)) -> dict:
        """`until` (ISO 8601, or epoch milliseconds as Grafana's links give it) ends the window; now by
        default. A dashboard's panel links here with its own time range."""
        sc, _ = reading(user, product_id, "logs", env)
        if component not in sc.components:
            raise HTTPException(400, f"{component} isn't one of {product_id}'s components")
        minutes = max(5, min(minutes, 24 * 60))
        search = search.strip()[:200]
        end = support.window_end(until)
        try:
            got = eng().services.openchoreo.observe(component=component, env=env, project=sc.project,
                                                    namespace=sc.namespace, minutes=minutes, search=search,
                                                    until=end)
        except Exception:  # the observer's failure is said (available: false), not raised
            log.warning("support logs: %s %s %s", product_id, component, env, exc_info=True)
            got = {"available": False}
        lines = [str(x)[:support.MAX_LINE] for x in (got.get("logs") or [])][-support.MAX_LOG_LINES:]
        audit(user, product_id, "support.logs", {"component": component, "env": env, "minutes": minutes,
                                                 "until": end.isoformat() if end else "", "search": bool(search),
                                                 "lines": len(lines)})
        return {"product": product_id, "component": component, "env": env, "minutes": minutes,
                "until": end.isoformat() if end else None, "available": bool(got.get("available")),
                "lines": lines}

    @api.get("/support/{product_id}/traces/{trace_id}")
    def trace(product_id: str, trace_id: str, env: str = "production", user=Depends(current_user)) -> dict:
        sc, data_class = reading(user, product_id, "traces", env)
        try:
            tid = trace_links.normalize(trace_id)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        spans, details = trace_evidence.read_spans(eng().services.openchoreo, tid, env, sc.project, sc.namespace)
        summary = trace_evidence.summarize(spans, details) if spans else {}
        if data_class != "general":  # an error's message can quote the request's data
            summary.get("failed_at", {}).pop("message", None)
        audit(user, product_id, "support.trace", {"trace_id": tid, "env": env, "spans": len(spans)})
        return {"product": product_id, "trace_id": tid, "env": env, "available": bool(spans),
                "summary": summary,
                "spans": [{"span_id": s["span_id"], "parent": s.get("parent"), "name": s.get("name", ""),
                           "start": s.get("start"), "duration_ms": s.get("duration_ms", 0),
                           "status": s.get("status")} for s in spans[:500]]}

    @api.put("/support/{product_id}/settings")
    def set_settings(product_id: str, body: SupportSettingsIn, user=Depends(current_user)) -> dict:
        ws = workspace_of(product_id)
        store = workspaces()
        edits = store is not None and bool(ws) and role_in(user, ws) in support.EDITOR_ROLES
        if not ctx.allowed(user, "support.settings", authz.Resource("product", product_id, ws), None, edits):
            raise HTTPException(403, "Only the workspace's admins choose who may open agent traces")
        from ...workspaces import WorkspaceError

        try:
            scope = support.mlflow_scope(product_id, ws, runtime_of(product_id))
            return store.set_support(scope, mlflow_groups=body.mlflow_groups, actor=user.login)
        except WorkspaceError as exc:
            raise HTTPException(400, str(exc)) from exc

    # ------------------------------------------------------------------ OpenID Connect

    def recheck(line: dict) -> dict | None:
        """At each refresh: the tool session it came from is still good, and the person may still open
        this product (as the workspace is now). Fresh claims, so a changed role follows; else None."""
        from ... import tenancy
        from ...web.auth import user_from_payload

        if int(line.get("session_exp") or 0) <= time.time():
            return None
        if ctx.stores["sessions"].revoked({"sid": line.get("sid", ""), "login": line.get("login", ""),
                                           "signed_in_at": line.get("signed_in_at", 0)}):
            return None
        client = provider.clients.get(line["client"]) if provider else None
        if client is None:
            return None
        with tenancy.bound(tenancy.PLATFORM):
            who = user_from_payload(line.get("identity") or {"login": line["login"]})
            try:
                user = ctx.with_memberships(who) if who is not None and who.login == line["login"] else None
            except HTTPException:  # the address is another account's now
                user = None
            if user is None:
                return None
            rt = runtime_of(line["product"])
            a = granted(user, line["product"], rt)
        moved = client.kind == "mlflow" and client.cluster not in support.clusters(line["product"], rt).values()
        if moved or not a.allows(client.kind):
            audit(user, line["product"], "support.refresh", {"client": client.id, "granted": False})
            return None
        return claims_for(user, client, line["product"], a.grafana or "Viewer")

    def need_provider():
        if provider is None:
            raise HTTPException(404, "Not found")
        provider.codes = ctx.stores.get("oidc_codes") or provider.codes
        provider.refresh = ctx.stores.get("oidc_refresh") or provider.refresh
        provider.recheck = recheck
        return provider

    def oidc_error(exc: OIDCError) -> JSONResponse:
        return JSONResponse({"error": exc.error, "error_description": exc.description}, status_code=exc.status,
                            headers={"Cache-Control": "no-store"})

    @api.get("/oidc/.well-known/openid-configuration")
    def discovery() -> dict:
        return need_provider().discovery()

    @api.get("/oidc/jwks")
    def jwks() -> dict:
        return need_provider().keys.jwks()

    @api.get("/oidc/authorize")
    def authorize(request: Request):
        p = need_provider()
        q = dict(request.query_params)
        try:
            client = p.check_authorize(q)
        except OIDCError as exc:
            return _page(exc.status, "This sign-in can't continue", exc.description)
        user = ctx.signed_in(request)
        if user is None:
            return _page(401, "Sign in to the Valxel SDLC first",
                         "Grafana and MLflow open from a product's Support page, once you're signed in.")
        note = signer.loads(request.cookies.get(NOTE_COOKIE)) or {}
        rt = runtime_of(note["product"]) if note.get("product") else {}
        # An MLflow client is a cluster's: the note's product must run there, on the plane opened.
        cluster = support.clusters(note["product"], rt).get(note.get("plane", "")) if note.get("product") else None
        right = note.get("to") == client.kind and (client.kind == "grafana" or cluster == client.cluster)
        if note.get("login") != user.login or int(note.get("exp") or 0) < time.time() or not right:
            return _page(403, f"Open {client.kind.capitalize()} from the Support page",
                         f"{client.kind.capitalize()} signs you in for one product at a time, chosen on its "
                         "Support page in the Valxel SDLC.")
        product_id = note["product"]
        a = granted(user, product_id, rt)
        if not a.allows(client.kind):
            audit(user, product_id, "support.signin", {"client": client.id, "granted": False})
            return _page(403, "You don't have access", f"You can't open {client.kind} for {product_id}.")
        session = ctx.session(request) or {}
        # Who they signed in to the tool as (GitHub orgs and teams included: product access can come
        # from them), so a refresh judges the same person against the workspace as it is then.
        from ...web.auth import IDENTITY

        grant = {"product": product_id, "login": user.login, "sid": session.get("sid", ""),
                 "signed_in_at": int(session.get("signed_in_at") or 0), "session_exp": int(session.get("exp") or 0),
                 "identity": {k: session[k] for k in IDENTITY if k in session}}
        code = p.issue_code(client, q, claims_for(user, client, product_id, a.grafana or "Viewer"), grant)
        audit(user, product_id, "support.signin", {"client": client.id, "granted": True,
                                                   **({"role": a.grafana} if client.kind == "grafana" else {}),
                                                   **({"cluster": client.cluster} if client.cluster else {})})
        params = {"code": code, **({"state": q["state"]} if q.get("state") else {}), "iss": p.issuer}
        resp = RedirectResponse(f"{client.redirect_uri}?{urlencode(params)}", status_code=303)
        resp.delete_cookie(NOTE_COOKIE, path="/api/oidc")
        return resp

    @api.post("/oidc/token")
    async def token(request: Request):
        p = need_provider()
        form = {k: str(v) for k, v in (await request.form()).items()}
        basic = None
        header = request.headers.get("authorization", "")
        if header.lower().startswith("basic "):
            from urllib.parse import unquote

            try:
                cid, _, secret = base64.b64decode(header[6:]).decode().partition(":")
                basic = (unquote(cid), unquote(secret))
            except Exception:  # noqa: BLE001
                return oidc_error(OIDCError(401, "invalid_client", "Malformed client credentials"))
        try:
            return JSONResponse(p.token(form, basic), headers={"Cache-Control": "no-store", "Pragma": "no-cache"})
        except OIDCError as exc:
            return oidc_error(exc)

    @api.api_route("/oidc/userinfo", methods=["GET", "POST"])
    def userinfo(request: Request):
        p = need_provider()
        header = request.headers.get("authorization", "")
        if not header.lower().startswith("bearer "):
            return oidc_error(OIDCError(401, "invalid_token", "A bearer token is required"))
        try:
            return p.userinfo(header[7:])
        except OIDCError as exc:
            return oidc_error(exc)

    return api
