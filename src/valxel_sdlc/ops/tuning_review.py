"""The tuning review: each product's targets and alerts against what production did (ADR 0013).

The watcher runs it daily (engine_parts/watching.py). A product is reviewed once a month, and
sooner when a postmortem judged an alert noise or missed. Its changes (ops/tuning.py) go to people
as one pull request to the product's runtime/observability.yaml, with the evidence; nothing changes
until it merges. Once a month, template defaults the products keep moving the same way, and drafts
running in production, go to the platform's catalog as a pull request too.

It acts only through what it's handed: the services (governance source, GitHub, OpenChoreo), the
cluster's shared notes for when each review last ran, and the engine's postmortem verdicts.
"""

from __future__ import annotations

from collections.abc import Callable, MutableMapping
from datetime import UTC, datetime, timedelta

from . import observability as obs
from . import tuning

WINDOW_DAYS = 28
# "Review now": at most once in this many minutes per product, so a double click opens one pull request.
COOLDOWN_MINUTES = 10


def _months(at: datetime) -> list[str]:
    """The two complete calendar months before `at`, oldest first."""
    prev = at.replace(day=1) - timedelta(days=1)
    return [(prev.replace(day=1) - timedelta(days=1)).strftime("%Y-%m"), prev.strftime("%Y-%m")]


def measure(services, snap, plan: dict) -> dict[str, dict]:
    """Each planned component's last 28 days in production, from the OpenChoreo observer."""
    rt = snap.product.runtime or {}
    comps = rt.get("components") or {}
    out = {}
    for repo in plan.get("components") or {}:
        short = repo.split("/", 1)[-1]
        h = services.openchoreo.http_history(component=comps.get(repo) or comps.get(short) or short,
                                             env="production", project=rt.get("openchoreo_project"),
                                             namespace=rt.get("namespace"), days=WINDOW_DAYS)
        if h.get("available"):
            out[repo] = tuning.summarize(h.get("series") or {})
    return out


def pr_body(pid: str, month: str, changes: list[dict], measured: dict[str, dict], by: str = "") -> str:
    lines = []
    for c in changes:
        m = measured.get(c["repo"]) or {}
        seen = []
        if m.get("availability_pct") is not None:
            seen.append(f"{m['availability_pct']:g}% available")
        if m.get("p95_ms"):
            seen.append(f"usual 95th percentile {m['p95_ms']:g} ms")
        lines.append(f"- **{c['repo'].split('/', 1)[-1]}** {c['field']}: {c['from']} -> {c['to']}. {c['why']}"
                     + (f" Last {WINDOW_DAYS} days: {', '.join(seen)}." if seen else "")
                     + (f" Incidents: {', '.join(c['evidence'])}." if c.get("evidence") else ""))
    why = f"A tuning review {by} asked for" if by else "The monthly tuning review"
    return (f"{why} for {pid} ({month}), from production's last {WINDOW_DAYS} days and the "
            "postmortems' alert verdicts (ADR 0013).\n\n" + "\n".join(lines)
            + "\n\nNothing changes until this merges. Close it to keep the targets as they are.")


def review_product(services, pid: str, snap, plan: dict, measured: dict[str, dict], verdicts: list[dict],
                   at: datetime, by: str = "") -> dict:
    """One product's review: the changes, and the pull request when there are any."""
    month = at.strftime("%Y-%m")
    changes = tuning.propose(plan, measured, verdicts, months=_months(at))
    rv: dict = {"product_id": pid, "at": at.isoformat(), "changes": changes, "by": by,
                "measured": {r: {k: v for k, v in m.items() if k != "latencies_ms"} for r, m in measured.items()}}
    if changes:
        files = obs.files(pid, tuning.apply(plan, changes), {"components": {}},
                          getattr(snap, "observability_catalog", None) or obs.DEFAULT_CATALOG,
                          getattr(snap, "capacity", None))
        gov = services.settings.entry(pid).governance
        rv["pr"] = obs.open_pr(services, gov.full_name, files, branch=f"valxel/observability-tuning-{month}",
                               title=f"{pid}: tune targets and alerts ({month})",
                               body=pr_body(pid, month, changes, rv["measured"], by))["url"]
    return rv


def review_catalog(services, plans: dict[str, dict], live: set[str], month: str) -> dict:
    """The platform's catalog against the products' approved plans."""
    settings = services.settings
    plat, path = settings.platform, settings.platform_observability_path
    src = services.governance.source
    original = src.read(plat.org, plat.repo, path, src.resolve(plat.org, plat.repo, plat.ref), optional=True) or ""
    catalog = obs.load_catalog(original)
    changes = tuning.catalog_changes(catalog, plans, live=live)
    out: dict = {"catalog": True, "month": month, "changes": changes}
    if changes:
        body = ("Template changes the products' approved plans call for (ADR 0013): a default moved the same way "
                "across products, or a draft running in production.\n\n"
                + "\n".join(f"- **{c['template']}** v{c['version']}: {c['why']} Products: {', '.join(c['products'])}."
                            for c in changes)
                + "\n\nComponents keep the version they were approved with until their next G4 or tuning review.")
        out["pr"] = obs.open_pr(services, f"{plat.org}/{plat.repo}",
                                {path: tuning.catalog_text(original, catalog, changes)},
                                branch=f"valxel/observability-catalog-{month}",
                                title=f"Observability catalog: {len(changes)} template change(s) ({month})",
                                body=body)["url"]
    return out


def run(services, notes, verdicts_for: Callable[[str, str], list[dict]], errors: MutableMapping[str, str], *,
        product_id: str | None = None, at: datetime | None = None, force: bool = False, by: str = "") -> list[dict]:
    """Review every product that's due (or `product_id`), then the catalog once a month.
    `notes`: the cluster's shared notes (get/put); `verdicts_for(product, since)`: the postmortems'
    verdicts; `errors`: where a product's failure is kept; `by`: the person who asked, for "Review
    now" (`force`). Returns the reviews made."""
    at = at or datetime.now(UTC)
    month, since = at.strftime("%Y-%m"), (at - timedelta(days=WINDOW_DAYS)).isoformat()
    plans: dict[str, dict] = {}
    live: set[str] = set()
    made = []
    for pid in [product_id] if product_id else list(services.settings.registry):
        try:
            snap = services.snapshot(pid)
            plan = getattr(snap, "observability", None) or {}
            if not plan.get("components") or snap.product.runtime is None:
                continue
            plans[pid] = plan
            measured = measure(services, snap, plan)
            live |= {r for r, m in measured.items() if m.get("requests")}
            key, verdicts = f"observability-review:{pid}", verdicts_for(pid, since)
            last = notes.get(key) or {}
            fresh = [v for v in verdicts if v.get("at", "") > last.get("at", "") and v["verdict"] != "useful"]
            if not force and last.get("month") == month and not fresh:
                continue
            rv = review_product(services, pid, snap, plan, measured, verdicts, at, by)
            notes.put(key, {"month": month, "at": at.isoformat(), "pr": rv.get("pr", ""),
                            "changes": len(rv["changes"]), "by": by})
            made.append(rv)
        except Exception as exc:  # noqa: BLE001 - one product's review never stops the others'
            errors[f"observability:{pid}"] = f"{type(exc).__name__}: {exc}"
    if product_id is None and (notes.get("observability-catalog-review") or {}).get("month") != month:
        try:
            made.append(review_catalog(services, plans, live, month))
            notes.put("observability-catalog-review", {"month": month, "pr": made[-1].get("pr", "")})
        except Exception as exc:  # noqa: BLE001 - the catalog's review is tried again tomorrow
            errors["observability:catalog"] = f"{type(exc).__name__}: {exc}"
    return made


def last(notes, product_id: str) -> dict:
    """When the product was last reviewed, by whom, and its pull request: {} if never."""
    return dict(notes.get(f"observability-review:{product_id}") or {})


def too_soon(notes, product_id: str, at: datetime | None = None) -> int:
    """Minutes left before "Review now" may run again for the product; 0 when it may."""
    at = at or datetime.now(UTC)
    prev = last(notes, product_id).get("at")
    if not prev:
        return 0
    left = COOLDOWN_MINUTES - (at - datetime.fromisoformat(prev)).total_seconds() / 60
    return max(0, int(left) + (1 if left % 1 else 0))
