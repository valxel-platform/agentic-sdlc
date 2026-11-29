"""One product trace id, and everything it leads to (valxel_sdlc.trace_links).

    GET /api/traces/{trace_id}?product=PAY&env=production&version=<service.version>

The links for the id in each store that holds it (the request in the cloud's trace view, its logs,
the agent's MLflow trace, its errors), and, from `version` (the image its spans name), the
releases that put that image there: the feature, the repo and commit, and the agent sessions that
wrote it, each with its own trace. The tool doesn't read the stores; it knows where the id is.
"""

from __future__ import annotations

from types import SimpleNamespace

from fastapi import APIRouter, Depends, HTTPException

from ... import trace_links


def build(ctx: SimpleNamespace) -> APIRouter:
    api = APIRouter()
    eng, current_user, lanes_for = ctx.eng, ctx.current_user, ctx.lanes_for
    cache: dict = {}

    def templates() -> trace_links.Templates:
        """config/telemetry.yaml's trace_links, read once."""
        if "t" not in cache:
            config_dir = getattr(eng().services.settings, "config_dir", "")
            cache["t"] = trace_links.load(config_dir) if config_dir else trace_links.Templates()
        return cache["t"]

    def runtime_of(product_id: str) -> dict:
        try:
            return dict(eng().services.snapshot(product_id).product.runtime or {})
        except Exception:  # noqa: BLE001 - unreadable governance: links that need it are left out
            return {}

    @api.get("/traces/{trace_id}")
    def trace(trace_id: str, product: str, env: str = "production", version: str = "",
              user=Depends(current_user)) -> dict:
        try:
            tid = trace_links.normalize(trace_id)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if product not in eng().services.settings.registry:
            raise HTTPException(404, f"No product {product}")
        if product not in lanes_for(user):
            raise HTTPException(403, f"You can't see {product}")
        rt = runtime_of(product)
        out: dict = {"trace_id": tid, "xray_id": trace_links.to_xray(tid), "product": product, "env": env,
                     "links": trace_links.product_links(templates(), tid, product, env, rt)}
        if version:
            out["version"] = version
            out["built_by"] = trace_links.built_by(eng(), product, version)
        return out

    return api
