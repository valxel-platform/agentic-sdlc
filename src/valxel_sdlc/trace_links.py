"""Links from one trace id to every store that holds it (config/telemetry.yaml `trace_links`; the
observability architecture: every signal carries the same W3C trace id).

    product_links(trace_id, product_id, env, runtime)   the request in the cloud's trace view, its
                                                        logs, its agent's MLflow trace, its errors
    to_xray(id) / from_xray(id)                         X-Ray's form of the id, the only conversion

A template's values come from where the product runs (product.yaml runtime): the cloud, region and
account of the environment's plane, its cluster's MLflow (support.mlflow_url) and its GlitchTip.
A link whose values aren't known is left out rather than guessed. Some consoles can't take a query
in the address; those links carry the query to paste (`query`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

import yaml

W3C = re.compile(r"^[0-9a-f]{32}$")
ENV_PLANE = {"dev": "nonprod", "staging": "nonprod", "production": "prod"}
FIELDS = re.compile(r"\{([a-z_]+)\}")
BASES = {"mlflow", "glitchtip"}  # addresses, put in as they are; every other value is percent-encoded


def to_xray(w3c: str) -> str:
    return f"1-{w3c[:8]}-{w3c[8:]}"


def from_xray(xray: str) -> str:
    return xray.split("-", 1)[1].replace("-", "")


def normalize(trace_id: str) -> str:
    """A W3C id from either form, lower case; ValueError if it is neither."""
    t = (trace_id or "").strip().lower()
    if t.startswith("1-") and len(t) == 35:
        t = from_xray(t)
    if t.startswith("tr-"):
        t = t[3:]
    if not W3C.match(t) or t == "0" * 32:
        raise ValueError(f"{trace_id!r} isn't a trace id (32 hex characters, or X-Ray's 1-xxxxxxxx-... form)")
    return t


@dataclass(frozen=True)
class Templates:
    product: dict[str, list[dict]] = field(default_factory=dict)   # by cloud
    agent: dict = field(default_factory=dict)
    errors: dict = field(default_factory=dict)


def load(config_dir: Path | str) -> Templates:
    from .config import config_file

    path = config_file(config_dir, "telemetry.yaml")
    raw = (yaml.safe_load(path.read_text()) or {}).get("trace_links") if path.exists() else None
    product = (raw or {}).get("product") or {}
    return Templates(product={cloud: list(links or []) for cloud, links in product.items()
                              if cloud in ("aws", "gcp", "azure")},
                     agent=dict((raw or {}).get("agent") or {}), errors=dict((raw or {}).get("errors") or {}))


def values(trace_id: str, product_id: str, env: str, runtime: dict | None) -> dict[str, str]:
    """What a template may use, for the product's environment."""
    from . import support
    from .cloud import onboarding

    rt = runtime or {}
    cloud = rt.get("cloud") or {}
    plane = ENV_PLANE.get(env, "prod" if env.startswith("prod") else "nonprod")
    account = onboarding.plane_accounts(cloud).get(support.PLANE_KEYS[plane], "")
    errors = rt.get("error_tracking") or {}
    glitchtip = str(errors.get("url") or "").rstrip("/") if errors.get("provider") == "glitchtip" else ""
    out = {"trace_id": trace_id, "xray_id": to_xray(trace_id), "region": str(cloud.get("region") or ""),
           "account": account, "project": account if cloud.get("provider") == "gcp" else "",
           "mlflow": support.mlflow_url(support.clusters(product_id, rt)[plane], rt),
           "glitchtip": glitchtip, "org": str(errors.get("organization") or product_id.lower()) if glitchtip else "",
           "env": env, "product": product_id}
    return {k: v for k, v in out.items() if v}


def _fill(template: dict, vals: dict[str, str]) -> dict | None:
    needed = set(FIELDS.findall(str(template.get("url", "")) + str(template.get("query", ""))))
    if not template.get("url") or needed - set(vals):
        return None  # a value isn't known: no link rather than a wrong one

    def sub(text: str, encode: bool) -> str:
        return FIELDS.sub(lambda m: quote(vals[m.group(1)], safe="") if encode and m.group(1) not in BASES
                          else vals[m.group(1)], text)

    out = {"name": str(template.get("name", "")), "url": sub(str(template["url"]), encode=True)}
    if template.get("query"):
        out["query"] = sub(str(template["query"]), encode=False)
    if template.get("store"):
        out["store"] = str(template["store"])
    return out


def product_links(templates: Templates, trace_id: str, product_id: str, env: str, runtime: dict | None) -> list[dict]:
    rt = runtime or {}
    cloud = (rt.get("cloud") or {}).get("provider") or ""
    vals = values(trace_id, product_id, env, rt)
    chosen = [*templates.product.get(cloud, []), templates.agent, templates.errors]
    return [link for t in chosen if t for link in [_fill(t, vals)] if link]


def deployed_image(openchoreo, target: dict, rec: dict) -> str:
    """The image a promotion put in place (what its spans carry as service.version), when the
    OpenChoreo client can say; "" otherwise. Recorded with the deployment, so a trace leads back
    to its release and feature."""
    look = getattr(openchoreo, "release_image", None)
    if not callable(look) or not rec.get("release"):
        return ""
    try:
        got = look(component=target["component"], project=target.get("project"), namespace=target.get("namespace"),
                   release=rec["release"])
    except Exception:  # noqa: BLE001 - a lookup that fails only loses the link back
        return ""
    return str((got or {}).get("image") or "")


SCAN = 200  # the product's newest features searched for an image


def built_by(engine, product_id: str, version: str) -> list[dict]:
    """The deployments (newest features first) whose image is `version` (a trace's service.version):
    the feature, its release, the repo and commit, and the agent sessions that wrote it."""
    from .telemetry import sessions

    if not version:
        return []
    rows = sorted(engine._rows(product_id, "feature"), key=lambda r: r.get("seq", 0), reverse=True)[:SCAN]
    out = []
    for row in rows:
        state = engine._state(row["feature_id"]) or {}
        hits = [d for d in (state.get("deployments") or {}).values()
                if isinstance(d, dict) and d.get("image") and d["image"] == version]
        if not hits:
            continue
        release = state.get("release") or {}
        out.append({"feature_id": row["feature_id"], "title": row.get("title", ""),
                    "release": release.get("id") or release.get("version", ""),
                    "deployments": [{k: d.get(k, "") for k in ("repo", "component", "env", "release", "sha")}
                                    for d in hits],
                    "sessions": sessions(engine.services.ledger.records(row["feature_id"]), engine.trace_link)})
    return out
