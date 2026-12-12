"""Synthetic checks (T-190): each product's way in, probed from outside the product every minute.

A product is reached only through its BFF (VX-17: the only component with `fromIngress`), so the
check asks OpenChoreo for each production BFF's URL and requests it the way a user's browser would
start to: DNS, TLS, the gateway, the BFF answering. Any HTTP answer below 500 counts as up (a 401 or
404 at the root is the BFF answering); a connection, TLS or DNS error, a timeout or a 5xx is a
failure. Three in a row open an incident (source `synthetic`), as no metric does when users can't
reach the product at all; the next success resolves it.

The probe sends no credentials, follows no redirects and reads no body, and only https URLs are
probed. Its state (failures in a row, down or not) is a cluster note, so a new watcher leader carries
on where the last one stopped.
"""

from __future__ import annotations

import logging
import ssl
import urllib.error
import urllib.request
from datetime import UTC, datetime
from typing import Any

from ..repo_policy import component_name

log = logging.getLogger(__name__)

NOTE = "synthetic-checks"
FAILS = 3  # failures in a row before an incident: one bad minute is noise
TIMEOUT_S = 10.0


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):  # a 3xx is an answer: the BFF is up
        return None


def probe(url: str, opener: Any = None) -> str:
    """'' when the URL answers below 500; otherwise what went wrong, in a few words."""
    req = urllib.request.Request(url, method="GET", headers={"User-Agent": "valxel-synthetic/1"})  # noqa: S310
    try:
        # The caller passes only https URLs from OpenChoreo; no file: or custom schemes reach here.
        with (opener or urllib.request.build_opener(_NoRedirect)).open(req, timeout=TIMEOUT_S) as resp:
            status = resp.status
    except urllib.error.HTTPError as exc:
        status = exc.code
    except ssl.SSLError as exc:
        return f"TLS error ({type(exc).__name__})"
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        return f"unreachable ({type(reason).__name__})"
    return f"HTTP {status}" if status >= 500 else ""


def targets(services) -> list[dict]:
    """Every product's production BFF: {product_id, component, env, project, namespace}."""
    out = []
    for pid in services.settings.registry:
        try:
            product = services.snapshot(pid).product
        except Exception:  # noqa: BLE001 - one product's config doesn't stop the others
            log.warning("synthetic: product %s unreadable", pid)
            continue
        rt = product.runtime or {}
        env = (list(rt.get("pipeline") or []) or ["production"])[-1]
        for r in product.repos or []:
            if r.role == "bff":
                out.append({"product_id": pid, "component": component_name(product, r.name), "env": env,
                            "project": rt.get("openchoreo_project"), "namespace": rt.get("namespace")})
    return out


def _signal(t: dict, url: str, status: str, why: str, at: str) -> dict:
    down = status == "firing"
    return {"source": "synthetic", "status": status, "product_id": t["product_id"],
            "component": t["component"], "env": "production", "severity": "sev1",
            "title": f"{t['component']} is unreachable from outside" if down else f"{t['component']} answers again",
            "detail": f"{FAILS} probes in a row failed: {why}" if down else "The synthetic probe succeeded.",
            "fingerprint": f"synthetic:{t['product_id']}:{t['component']}", "url": url, "at": at,
            "labels": {"check": "synthetic", "component": t["component"]}}


def run(engine: Any, *, probe=probe, clock=None) -> dict:
    """The watcher's job: probe, count failures, open or resolve incidents."""
    t0 = (clock or (lambda: datetime.now(UTC)))().isoformat()
    note = dict(engine.cluster.get(NOTE) or {})
    signals, probed = [], 0
    for t in targets(engine.services):
        key = f"{t['product_id']}/{t['component']}"
        try:
            d = engine.services.openchoreo.deployment(component=t["component"], env=t["env"],
                                                      project=t["project"], namespace=t["namespace"])
        except Exception as exc:  # noqa: BLE001 - OpenChoreo unreachable: nothing to judge the BFF by
            log.warning("synthetic: %s: no deployment: %s", key, type(exc).__name__)
            continue
        url = str(d.get("url") or "")
        if d.get("state") != "ready" or not url.startswith("https://"):
            continue  # not live in production yet, or no public address to probe
        probed += 1
        why = probe(url)
        st = dict(note.get(key) or {})
        if why:
            st["fails"] = int(st.get("fails") or 0) + 1
            if st["fails"] >= FAILS and not st.get("down"):
                st["down"] = True
                signals.append(_signal(t, url, "firing", why, t0))
        else:
            if st.get("down"):
                signals.append(_signal(t, url, "resolved", "", t0))
            st = {}
        if st:
            note[key] = st
        else:
            note.pop(key, None)
    engine.cluster.put(NOTE, note)
    return {"probed": probed, "incidents": engine.ingest(signals, background=True) if signals else []}
