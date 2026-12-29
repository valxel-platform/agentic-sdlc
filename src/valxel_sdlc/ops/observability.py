"""Each component's targets, alerts and dashboard, proposed at G4 and approved there (ADR 0013).

    catalog     the platform's templates by kind of component (sdlc-governance
                platform/observability.yaml; DEFAULT_CATALOG when it has none)
    product     what was approved for each component before (the product's runtime/observability.yaml)

    recommend(...)  -> one proposal per component the design touches that runs code:
                       keep (already approved), reuse (a template fits its role) or new (a draft)
    choose(...)     -> the plan the architect approved, checked against the proposals
    dashboard(...), alert_rules(...)  -> Grafana JSON and Prometheus rules from an approved plan
    propose(...)    -> one pull request to the product's governance repo with all three files
    evidence(...)   -> G6: each changed component's plan, and whether staging saw traffic for it

Code does the arithmetic, as for capacity: targets come from the product's tier and the
component's kind, and alert thresholds from the targets, never from a model's guess.
"""

from __future__ import annotations

import copy
import json
import re
from typing import Any

import yaml

from ..repo_policy import metric_prefix
from ..state import FeatureState

# Roles whose repos run nothing the tool can watch: no plan for them.
NO_RUNTIME = ("library", "mobile", "acceptance")

# Multi-window burn rates (Google SRE workbook), against a 30-day error budget.
BURN_RATES: tuple[dict[str, Any], ...] = (
    # `every`: how often Grafana runs it. Each run is charged by the samples it scans on AWS, and a
    # budget spent over 3 days needn't be looked at every minute.
    {"name": "fast-burn", "rate": 14.4, "long": "1h", "short": "5m", "for": "2m", "every": "1m", "severity": "critical",
     "says": "2% of the month's error budget in an hour"},
    {"name": "medium-burn", "rate": 6.0, "long": "6h", "short": "30m", "for": "15m", "every": "5m", "severity": "high",
     "says": "5% of the month's error budget in 6 hours"},
    {"name": "slow-burn", "rate": 1.0, "long": "3d", "short": "6h", "for": "1h", "every": "30m", "severity": "warning",
     "says": "10% of the month's error budget in 3 days"},
)
TIER_AVAILABILITY = {1: 99.95, 2: 99.9, 3: 99.5}
# What a person may set at G4: anything tighter can't be measured in a month, anything looser
# isn't a target.
AVAILABILITY_RANGE = (90.0, 99.99)
# A latency budget is one of the bucket boundaries every component template publishes its request and event
# latency in (template-*/http_metrics.py, Spring's distribution.slo): a share within the budget is
# read from a bucket, so a budget between two boundaries has nothing to read.
BUCKETS_MS = (5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000)
LATENCY_RANGE_MS = (BUCKETS_MS[0], BUCKETS_MS[-1])


def bucket_ms(ms: float) -> int:
    """The smallest bucket boundary at or above `ms` (the largest past the last one)."""
    return next((b for b in BUCKETS_MS if b >= ms), BUCKETS_MS[-1])


def le(ms: int) -> str:
    """A boundary as the templates' clients write the `le` label: 0.5, 1.0, 10.0."""
    return str(ms / 1000)


# The metrics every component template (template-*) publishes, with the labels the plane's collector adds to each series
# (project, environment, component, role, namespace, pod). {sel} picks one component: on a
# dashboard in the environment chosen at the top, in an alert rule on the plane its data source
# reads. On AWS CloudWatch keeps histograms as native ones (no _bucket series), so the share within
# the budget is histogram_fraction's (`fast_native`).
_HTTP = {
    "total": "sum(rate(http_server_requests_seconds_count{{{sel}}}[{window}]))",
    "bad": 'sum(rate(http_server_requests_seconds_count{{{sel}, outcome="SERVER_ERROR"}}[{window}]))',
    "fast": 'sum(rate(http_server_requests_seconds_bucket{{{sel}, le="{le}"}}[{window}]))',
    "fast_native": ("histogram_fraction(0, {le}, sum(rate(http_server_requests_seconds{{{sel}}}[{window}])))"
                    " * sum(rate(http_server_requests_seconds_count{{{sel}}}[{window}]))"),
}
# Event workers: each event's handling, the Kafka listener's observation (error="none" unless it raised).
_MESSAGING = {
    "total": "sum(rate(spring_kafka_listener_seconds_count{{{sel}}}[{window}]))",
    "bad": 'sum(rate(spring_kafka_listener_seconds_count{{{sel}, error!="none"}}[{window}]))',
    "fast": 'sum(rate(spring_kafka_listener_seconds_bucket{{{sel}, le="{le}"}}[{window}]))',
    "fast_native": ("histogram_fraction(0, {le}, sum(rate(spring_kafka_listener_seconds{{{sel}}}[{window}])))"
                    " * sum(rate(spring_kafka_listener_seconds_count{{{sel}}}[{window}]))"),
}

DEFAULT_CATALOG: dict = {
    "version": 2,
    "templates": {
        "http-service": {
            "version": 2, "title": "HTTP service",
            "roles": ["provider", "bff", "consumer", "mcp-server", "knowledge", "document-intake"],
            "latency_ms": 500, "sli": "http",
            "panels": ["requests", "errors", "latency", "error-budget", "pods", "product-events"],
        },
        "event-worker": {
            "version": 2, "title": "Event worker",
            "roles": ["event-worker"],
            "latency_ms": 5000, "sli": "messaging",
            "panels": ["throughput", "failures", "latency", "error-budget", "pods", "worker-events",
                       "dead-letters", "product-events"],
        },
        "reporting": {
            "version": 1, "title": "Reporting",
            "roles": ["reporting"],
            # It reads events into the reporting store: no request ratio, its datasets' events.
            "latency_ms": 0, "sli": "",
            "panels": ["dataset-events"],
        },
        "third-party-edge": {
            "version": 2, "title": "Third-party edge (webhooks in, calls out)",
            "roles": ["connector", "channel"],
            "latency_ms": 1000, "sli": "http",
            "panels": ["requests", "errors", "latency", "error-budget", "pods", "product-events"],
        },
        "agent-service": {
            "version": 2, "title": "Agent",
            "roles": ["agent"],
            # The API's requests, not a whole run; the largest budget the buckets can measure.
            "latency_ms": 10000, "sli": "http",
            "panels": ["requests", "errors", "latency", "error-budget", "pods", "agent-runs", "agent-errors",
                       "agent-decisions", "product-events"],
        },
        "scheduled-job": {
            "version": 2, "title": "Scheduled job",
            "roles": ["job", "transform"],
            # A run ends before it can be scraped, so a job publishes no metrics: its runs are
            # watched by the platform's log rules (job-failed, job-missed) and shown on the
            # product's Support page. No burn-rate alerts, no panels.
            "latency_ms": 0, "sli": "",
            "panels": [],
        },
    },
}

# Title, PromQL and unit. {total}, {bad}, {fast} are the SLI's; {sel} picks the component.
PANELS = {
    "requests": ("Requests per second", "{total}", "reqps"),
    "throughput": ("Events per second", "{total}", "ops"),
    "errors": ("Server errors (share of requests)", "({bad}) / ({total})", "percentunit"),
    "failures": ("Failed events (share)", "({bad}) / ({total})", "percentunit"),
    "latency": ("Within the latency budget (share)", "({fast}) / ({total})", "percentunit"),
    "error-budget": ("Error budget left this month", "1 - (({bad30}) / ({total30})) / {budget}", "percentunit"),
    "pods": ("Pods reporting", "count(count by (pod) ({count_metric}{{{sel}}}))", "short"),
    "replicas": ("Pods reporting", "count(count by (pod) ({count_metric}{{{sel}}}))", "short"),  # earlier name
    "agent-runs": ("Agent runs per second, by how they ended",
                   "sum by (status) (rate(agent_runs_finished_total{{{sel}}}[5m]))", "ops"),
    "agent-errors": ("Agent runs that raised, per second", "sum(rate(agent_run_errors_total{{{sel}}}[5m]))", "ops"),
    "agent-decisions": ("Review decisions, by decision",
                        "sum by (decision) (increase(agent_decisions_total{{{sel}}}[1h]))", "short"),
    "worker-events": ("Events applied, by outcome",
                      "sum by (outcome) (rate(worker_events_total{{{sel}}}[5m]))", "ops"),
    "dead-letters": ("Events parked on the dead-letter topic",
                     "sum by (topic) (increase(worker_dead_lettered_total{{{sel}}}[1h]))", "short"),
    # ADR 0013: a component's own names, and the legacy ones for a component not yet upgraded.
    "dataset-events": ("Events read, by dataset and outcome",
                       "sum by (dataset, outcome) (rate({{__name__=~\"{prefix}_dataset_events_total|"
                       "reporting_dataset_events_total|valxel_dataset_events_total\", {sel}}}[5m]))", "ops"),
    "product-events": ("Product events (the goals' counts)",
                       "sum by (event) (increase({{__name__=~\"{prefix}_events_total|valxel_events_total\", "
                       "{sel}}}[1h]))", "short"),
}
_COUNT_METRIC = {"http": "http_server_requests_seconds_count", "messaging": "spring_kafka_listener_seconds_count"}

# What the alert rules read: per-pod summaries the plane's collector makes from the series above,
# by outcome only (platform-foundation product-telemetry metricstransform/sli), a few series per
# component instead of one per route, method and status. Dashboards keep the detailed series.
_ALERT_SLI = {
    "http": {"total": "sum(rate(valxel_sli_http_requests_seconds_count{{{sel}}}[{window}]))",
             "bad": 'sum(rate(valxel_sli_http_requests_seconds_count{{{sel}, outcome="SERVER_ERROR"}}[{window}]))'},
    "messaging": {"total": "sum(rate(valxel_sli_events_seconds_count{{{sel}}}[{window}]))",
                  "bad": 'sum(rate(valxel_sli_events_seconds_count{{{sel}, error!="none"}}[{window}]))'},
}
_ALERT_COUNT_METRIC = {"http": "valxel_sli_http_requests_seconds_count", "messaging": "valxel_sli_events_seconds_count"}


def _seconds(duration: str) -> int:
    return int(duration[:-1]) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[duration[-1]]


def _pending(duration: str, every: str) -> str:
    """How long a rule must hold, as a whole number of its interval (Grafana's rule)."""
    step = _seconds(every)
    whole = max(1, -(-_seconds(duration) // step)) * step
    return f"{whole // 3600}h" if whole % 3600 == 0 else f"{whole // 60}m"


class ObservabilityError(ValueError):
    pass


# -- the catalog and the product's approved plan

def load_catalog(text: str) -> dict:
    """The platform's catalog, checked; empty text means the built-in defaults."""
    if not (text or "").strip():
        return copy.deepcopy(DEFAULT_CATALOG)
    doc = yaml.safe_load(text) or {}
    templates = doc.get("templates")
    if not isinstance(templates, dict) or not templates:
        raise ObservabilityError("observability.yaml needs dashboard templates")
    for tid, t in templates.items():
        if not re.fullmatch(r"[a-z][a-z0-9-]{1,40}", str(tid)):
            raise ObservabilityError(f"dashboard template {tid!r}: ids are lower case letters, digits and dashes")
        if not isinstance(t.get("version"), int) or t["version"] < 1:
            raise ObservabilityError(f"dashboard template {tid}: version must be a whole number from 1")
        if not t.get("roles"):
            raise ObservabilityError(f"dashboard template {tid}: name the repo roles it fits")
        if t.get("sli", "") not in ("", "http", "messaging"):
            raise ObservabilityError(f"dashboard template {tid}: sli must be http, messaging or empty")
        unknown = set(t.get("panels") or []) - set(PANELS)
        if unknown:
            raise ObservabilityError(f"dashboard template {tid}: unknown panels {sorted(unknown)}")
    return {"version": int(doc.get("version", 1)), "templates": templates}


def load_product(text: str) -> dict:
    """The product's approved plan: {"components": {repo: {...}}}; empty when it has none."""
    if not (text or "").strip():
        return {"components": {}}
    doc = yaml.safe_load(text) or {}
    comps = doc.get("components") or {}
    if not isinstance(comps, dict):
        raise ObservabilityError("runtime/observability.yaml: components must be a map of repo to plan")
    return {"components": comps}


def dump_product(plan: dict) -> str:
    return ("# Each component's dashboard template and targets, approved at G4 (ADR 0013).\n"
            + yaml.safe_dump({"components": plan.get("components") or {}}, sort_keys=True))


# -- recommending

def _tier(capacity: dict | None, data_class: str) -> int:
    try:
        t = int((capacity or {}).get("tier") or 0)
    except (TypeError, ValueError):
        t = 0
    if not t:
        # No capacity plan yet: PHI and payments start at tier 2, as capacity.plan requires.
        t = 2 if data_class in ("phi", "payments") else 3
    return t if t in TIER_AVAILABILITY else 3


def fitting(catalog: dict, role: str) -> list[str]:
    """The templates that fit a role, in the catalog's order."""
    return [tid for tid, t in (catalog.get("templates") or {}).items() if role in (t.get("roles") or [])]


def _draft(role: str) -> dict:
    """A new template for a role no template fits, from the nearest kind: an HTTP service."""
    base = DEFAULT_CATALOG["templates"]["http-service"]
    return {"version": 1, "title": f"{role} (draft)", "roles": [role], "latency_ms": base["latency_ms"],
            "sli": "http", "panels": list(base["panels"]), "draft": True}


def recommend(catalog: dict, product: dict, components: list[dict], *, capacity: dict | None = None,
              data_class: str = "general") -> list[dict]:
    """One proposal per component that runs code: [{repo, role, choice, template, version, title,
    options, availability_pct, latency_ms, alerts, why}]. `components` are the design's affected and
    new repos ({name, role})."""
    tier = _tier(capacity, data_class)
    approved = (product or {}).get("components") or {}
    out, seen = [], set()
    for c in components:
        repo, role = c.get("name", ""), c.get("role", "")
        if not repo or repo in seen or role in NO_RUNTIME:
            continue
        seen.add(repo)
        options = fitting(catalog, role)
        before = approved.get(repo)
        if before and before.get("template"):
            tid = before["template"]
            t = (catalog["templates"].get(tid) or before.get("draft_template") or _draft(role))
            rec = {"choice": "keep", "template": tid, "version": int(before.get("version") or t.get("version", 1)),
                   "availability_pct": float(before.get("availability_pct") or TIER_AVAILABILITY[tier]),
                   "latency_ms": _on_bucket(int(before.get("latency_ms") if before.get("latency_ms") is not None
                                                else t.get("latency_ms", 0))),
                   "why": "Approved for this component before; it carries over.",
                   **({"draft_template": before["draft_template"]} if before.get("draft_template") else {})}
            if tid not in options:
                options = [tid, *options]
        elif options:
            tid = options[0]
            t = catalog["templates"][tid]
            rec = {"choice": "reuse", "template": tid, "version": int(t["version"]),
                   "availability_pct": TIER_AVAILABILITY[tier], "latency_ms": int(t.get("latency_ms", 0)),
                   "why": f"{t.get('title', tid)} fits {role} components; availability from the product's tier {tier}."}
        else:
            tid = f"{role}-draft"
            t = _draft(role)
            rec = {"choice": "new", "template": tid, "version": 1, "availability_pct": TIER_AVAILABILITY[tier],
                   "latency_ms": int(t["latency_ms"]), "draft_template": t,
                   "why": f"No dashboard template in the catalog fits {role} components: a draft from the HTTP "
                          "service one, for this component until the platform adds it to the catalog."}
        tpl = rec.get("draft_template") or catalog["templates"].get(rec["template"]) or _draft(role)
        # What each offered template means, so a choice can be checked and shown without the catalog.
        offered = {tid: _brief(catalog["templates"][tid]) for tid in options if tid in catalog["templates"]}
        offered[rec["template"]] = _brief(tpl)
        out.append({"repo": repo, "role": role, "title": tpl.get("title", rec["template"]),
                    "options": options, "templates": offered, "tier": tier, **rec,
                    "alerts": alerts(rec["availability_pct"], tpl.get("sli", ""), _max_replicas(capacity, repo))})
    return out


def _on_bucket(ms: int) -> int:
    """A budget approved before budgets were bucket boundaries, moved up to the next one."""
    return bucket_ms(ms) if ms else 0


def _brief(t: dict) -> dict:
    return {"title": t.get("title", ""), "version": int(t.get("version", 1)), "latency_ms": int(t.get("latency_ms", 0)),
            "sli": t.get("sli", ""), "panels": list(t.get("panels") or [])}


def _max_replicas(capacity: dict | None, repo: str) -> int:
    comps = (capacity or {}).get("components") or {}
    name = repo.split("/", 1)[-1]
    c = comps.get(repo) or comps.get(name) or next(
        (v for k, v in comps.items() if v.get("component") == name or k.endswith(f"/{name}")), None) or {}
    return int((((c.get("production") or {}).get("growth") or {}).get("max")) or 0)


def alerts(availability_pct: float, sli: str, max_replicas: int = 0) -> list[dict]:
    """The alerts a target means, in words and numbers: each burn rate's error-share threshold."""
    budget = round(1 - float(availability_pct) / 100, 6)
    out = []
    if sli:
        for b in BURN_RATES:
            out.append({"name": b["name"], "severity": b["severity"], "windows": [b["long"], b["short"]],
                        "error_share_over": round(b["rate"] * budget, 6),
                        "says": f"{b['says']}: errors over {b['rate'] * budget * 100:.3g}% of requests"})
    if max_replicas:
        out.append({"name": "at-capacity", "severity": "warning", "windows": ["15m"],
                    "replicas_at": max_replicas,
                    "says": f"Replicas at the approved maximum ({max_replicas}) for 15 minutes"})
    return out


# -- the architect's choices

def choose(recommendations: list[dict], choices: list[dict] | None, *, approver: str = "") -> dict:
    """The plan G4 approves: each recommendation as proposed, or as the architect changed it.
    Raises ObservabilityError for a component that isn't proposed, a template that doesn't fit it,
    or a target out of range."""
    by_repo = {r["repo"]: r for r in recommendations}
    picked = {}
    for c in choices or []:
        repo = c.get("repo", "")
        if repo not in by_repo:
            raise ObservabilityError(f"{repo or 'A component'} isn't in this design's observability plan")
        if repo in picked:
            raise ObservabilityError(f"{repo} is chosen twice")
        picked[repo] = c
    out = {}
    for repo, rec in by_repo.items():
        c = picked.get(repo) or {}
        tid = c.get("template") or rec["template"]
        allowed = set(rec["options"]) | {rec["template"]}
        if tid not in allowed:
            raise ObservabilityError(f"{repo}: {tid} doesn't fit a {rec['role']} component "
                                     f"(choose from {', '.join(sorted(allowed))})")
        avail = float(c.get("availability_pct", rec["availability_pct"]))
        if not AVAILABILITY_RANGE[0] <= avail <= AVAILABILITY_RANGE[1]:
            raise ObservabilityError(f"{repo}: availability must be between {AVAILABILITY_RANGE[0]:g}% and "
                                     f"{AVAILABILITY_RANGE[1]:g}%")
        draft = rec.get("draft_template") if tid == rec["template"] else None
        tpl = draft or (rec.get("templates") or {}).get(tid) or {}
        lat = int(c.get("latency_ms", rec["latency_ms"] if tid == rec["template"] else tpl.get("latency_ms", 0)))
        if tpl.get("sli") and lat not in BUCKETS_MS:
            raise ObservabilityError(f"{repo}: the latency budget is one of {', '.join(map(str, BUCKETS_MS))} ms, "
                                     "the boundaries every component measures its latency in")
        smoke, floor = _smoke_url(repo, c.get("smoke_url")), _traffic_floor(repo, c.get("traffic_floor"), tpl)
        changed = bool(c) and (tid != rec["template"] or avail != rec["availability_pct"] or lat != rec["latency_ms"])
        out[repo] = {"role": rec["role"], "template": tid,
                     "version": int(draft["version"] if draft else tpl.get("version", 1)),
                     "availability_pct": avail, "latency_ms": lat if tpl.get("sli") else 0,
                     "sli": tpl.get("sli", ""),
                     "choice": ("changed" if changed else rec["choice"]),
                     **({"draft_template": draft} if draft else {}),
                     **({"smoke_url": smoke} if smoke else {}),
                     **({"traffic_floor": floor} if floor else {}),
                     **({"approved_by": approver} if approver else {})}
    return {"components": out}


def _smoke_url(repo: str, raw) -> str:
    """O10: the public, read-only HTTPS GET route the production check calls for a low-volume
    component. The same rules the probe applies, so G4 can't approve one it would refuse."""
    if not raw:
        return ""
    from urllib.parse import urlsplit

    u = urlsplit(str(raw)) if isinstance(raw, str) and len(raw) <= 2000 else None
    if not u or u.scheme != "https" or not u.hostname or u.username or u.password or u.query or u.fragment \
            or "#" in str(raw) or "?" in str(raw):
        raise ObservabilityError(f"{repo}: the production check's route is an https URL with no credentials, "
                                 "query or fragment")
    return str(raw)


def _traffic_floor(repo: str, raw, tpl: dict) -> float:
    """O10: warn when an HTTP component's traffic falls under this share of the same hour a week before."""
    if raw is None:
        return 0.0
    if tpl.get("sli") != "http":
        raise ObservabilityError(f"{repo}: a traffic floor needs an HTTP component's request counts")
    floor = float(raw)
    if not 0 < floor < 1:
        raise ObservabilityError(f"{repo}: the traffic floor is a share between 0 and 1 (0.1 is 10%)")
    return floor


def merged(product: dict, plan: dict) -> dict:
    """The product's file with this feature's plan applied."""
    comps = dict((product or {}).get("components") or {})
    for repo, p in (plan.get("components") or {}).items():
        comps[repo] = {k: v for k, v in p.items() if k != "choice"}
    return {"components": comps}


# -- rendering

def _queries(template: dict) -> dict:
    """The SLI's PromQL: the template's own `queries` (total, bad, fast; fast_native optional) or the
    built-in ones for its sli."""
    sli = template.get("sli", "")
    q = _HTTP if sli == "http" else _MESSAGING if sli == "messaging" else {}
    return dict(template.get("queries") or q)


def _sli(q: dict, *, sel: str, component: str, window: str, budget_ms: int, native: bool) -> dict:
    """total, bad and fast for one component over one window."""
    fast: str = q["fast_native"] if native and q.get("fast_native") else q["fast"]
    args = {"sel": sel, "component": component, "window": window, "le": le(budget_ms)}
    return {"total": q["total"].format(**args), "bad": q["bad"].format(**args), "fast": fast.format(**args)}


def _prefix(component: str) -> str:
    """The component's metric prefix; for one approved before the rule, its legacy names only."""
    try:
        return metric_prefix(component)
    except ValueError:
        return "valxel"


def _template(catalog: dict, p: dict) -> dict:
    return p.get("draft_template") or (catalog.get("templates") or {}).get(p["template"]) or {}


def dashboard(product_id: str, plan: dict, catalog: dict, *, native: bool = False) -> dict:
    """One Grafana dashboard for the product, a row per component, read from the plane and
    environment chosen at the top. `native`: the plane keeps histograms as native ones (AWS)."""
    panels, y, pid = [], 0, 1
    for repo in sorted(plan.get("components") or {}):
        p = plan["components"][repo]
        comp = repo.split("/", 1)[-1]
        t = _template(catalog, p)
        q = _queries(t)
        sel = f'component="{comp}", environment="$environment"'
        panels.append({"type": "row", "title": f"{comp} ({p['template']} v{p['version']})", "id": pid,
                       "gridPos": {"h": 1, "w": 24, "x": 0, "y": y}, "collapsed": False})
        pid, y = pid + 1, y + 1
        fill = {"component": comp, "sel": sel, "prefix": _prefix(comp),
                "budget": f"{1 - p['availability_pct'] / 100:.6g}",
                "count_metric": _COUNT_METRIC.get(t.get("sli", ""), "")}
        if q:
            budget = int(p.get("latency_ms") or t.get("latency_ms") or BUCKETS_MS[-1])
            five = _sli(q, sel=sel, component=comp, window="$__rate_interval", budget_ms=budget, native=native)
            month = _sli(q, sel=sel, component=comp, window="30d", budget_ms=budget, native=native)
            fill |= five | {"total30": month["total"], "bad30": month["bad"]}
        x = 0
        for name in t.get("panels") or []:
            title, expr, unit = PANELS[name]
            if ("{total}" in expr and not q) or ("{count_metric}" in expr and not fill["count_metric"]):
                continue
            panels.append({"type": "timeseries", "title": title, "id": pid,
                           "datasource": {"uid": "$datasource"},
                           "fieldConfig": {"defaults": {"unit": unit}, "overrides": []},
                           "gridPos": {"h": 8, "w": 6, "x": x, "y": y},
                           "targets": [{"refId": "A", "expr": expr.format(**fill),
                                        "datasource": {"uid": "$datasource"}}]})
            pid, x = pid + 1, (x + 6) % 24
            if x == 0:
                y += 8
        y += 8 if x else 0
    return {"title": f"{product_id}: components", "uid": f"valxel-{product_id.lower()}-components"[:40],
            "tags": ["valxel", product_id], "schemaVersion": 39, "time": {"from": "now-24h", "to": "now"},
            "description": "Each component's targets as approved at G4, from its dashboard template in the "
                           "platform's catalog. "
                           "Change it through the plan (G4 or the tuning review); the platform rewrites it.",
            "templating": {"list": [
                {"name": "datasource", "label": "Plane", "type": "datasource", "query": "prometheus"},
                {"name": "environment", "label": "Environment", "type": "query",
                 "datasource": {"uid": "$datasource"}, "refresh": 2,
                 "query": {"query": "label_values(environment)", "refId": "env"}},
            ]},
            "panels": panels}


def alert_rules(product_id: str, plan: dict, catalog: dict, capacity: dict | None = None, *,
                native: bool = False) -> dict:
    """Prometheus-style rules: each component's burn-rate alerts and its at-capacity alert, on the
    production plane's data source, labelled so the tool's incident flow opens or joins the right
    incident. Grafana runs them on the product's production plane once they're in the product's file
    for the platform (to_platform), notifying /api/signals/alertmanager with the product's token."""
    rules = []
    for repo in sorted(plan.get("components") or {}):
        p = plan["components"][repo]
        comp = repo.split("/", 1)[-1]
        t = _template(catalog, p)
        # A platform's own queries for a template, as they are; otherwise the summaries.
        q = dict(t["queries"]) if t.get("queries") else _ALERT_SLI.get(t.get("sli", ""), {})
        sel = f'component="{comp}"'
        labels = {"valxel_product": product_id, "component": comp}
        for a in alerts(p["availability_pct"], t.get("sli", ""), _max_replicas(capacity, repo)):
            if a["name"] == "at-capacity":
                metric = _ALERT_COUNT_METRIC.get(t.get("sli", ""))
                if not metric:
                    continue
                rules.append({"alert": f"{comp}-at-capacity",
                              "expr": f"count(count by (pod) ({metric}{{{sel}}})) >= {a['replicas_at']}",
                              "for": _pending((p.get("alert_for") or {}).get("at-capacity", "15m"), "1m"),
                              "every": "1m",
                              "labels": {**labels, "severity": "warning", "valxel_alert": "at-capacity"},
                              "annotations": {"summary": f"{comp}: {a['says']}"}})
                continue
            b = next(x for x in BURN_RATES if x["name"] == a["name"])
            budget = int(p.get("latency_ms") or t.get("latency_ms") or BUCKETS_MS[-1])
            long_q = _sli({"fast": "", **q}, sel=sel, component=comp, window=b["long"], budget_ms=budget,
                          native=native)
            short_q = _sli({"fast": "", **q}, sel=sel, component=comp, window=b["short"], budget_ms=budget,
                           native=native)
            long_r = f"(({long_q['bad']}) / ({long_q['total']}))"
            short_r = f"(({short_q['bad']}) / ({short_q['total']}))"
            rules.append({"alert": f"{comp}-{a['name']}",
                          "expr": f"{long_r} > {a['error_share_over']:.6g} and {short_r} > {a['error_share_over']:.6g}",
                          # A tuned confirmation time (ops/tuning.py) replaces the default.
                          "for": _pending((p.get("alert_for") or {}).get(a["name"], b["for"]), b["every"]),
                          "every": b["every"],
                          "labels": {**labels, "severity": a["severity"], "valxel_alert": a["name"]},
                          "annotations": {"summary": f"{comp}: {a['says']}",
                                          "target": f"{p['availability_pct']:g}% available"}})
        if p.get("traffic_floor") and t.get("sli") == "http":
            rules.append(_traffic_floor_rule(comp, sel, labels, float(p["traffic_floor"])))
    return {"groups": [{"name": f"valxel-{product_id.lower()}-slo", "rules": rules}]}


def _traffic_floor_rule(comp: str, sel: str, labels: dict, floor: float) -> dict:
    """O10 (ADR 0013): requests this hour under `floor` of the same hour a week before, for 30
    minutes. Only when the week-ago hour had at least 100 requests: below that, or with no
    baseline, the ratio says nothing and no alert fires."""
    now = f"sum(increase({_ALERT_COUNT_METRIC['http']}{{{sel}}}[1h]))"
    before = f"sum(increase({_ALERT_COUNT_METRIC['http']}{{{sel}}}[1h] offset 1w))"
    return {"alert": f"{comp}-traffic-floor",
            "expr": f"(({now}) / ({before}) < {floor:.6g}) and ({before} >= 100)",
            "for": "30m", "every": "1m",
            "labels": {**labels, "severity": "warning", "valxel_alert": "traffic-floor"},
            "annotations": {"summary": f"{comp}: traffic is under {floor:.0%} of the same hour last week"}}


# -- the pull request

FILES = ("runtime/observability.yaml", "runtime/observability/dashboard.json", "runtime/observability/alerts.yaml")


def files(product_id: str, product: dict, plan: dict, catalog: dict, capacity: dict | None = None, *,
          native: bool = False) -> dict[str, str]:
    full = merged(product, plan)
    return {FILES[0]: dump_product(full),
            FILES[1]: json.dumps(dashboard(product_id, full, catalog, native=native), indent=2) + "\n",
            FILES[2]: yaml.safe_dump(alert_rules(product_id, full, catalog, capacity, native=native), sort_keys=False)}


def native_histograms(cloud: dict | None) -> bool:
    """CloudWatch keeps the templates' histograms as native ones; the other clouds keep the buckets."""
    return ((cloud or {}).get("provider") or "") == "aws"


def _cloud(snap) -> dict:
    return ((getattr(getattr(snap, "product", None), "runtime", None) or {}).get("cloud")) or {}


def propose(services, state: FeatureState, plan: dict) -> dict | None:
    """One pull request to the product's governance repo with the plan, the dashboard and the alert
    rules. The product owners and architects review it (CODEOWNERS), as they do capacity."""
    if not (plan.get("components") or {}):
        return None
    pid = state["product_id"]
    snap = services.feature_snapshot(state)
    gov = services.settings.entry(pid).governance
    out = files(pid, getattr(snap, "observability", None) or {}, plan,
                getattr(snap, "observability_catalog", None) or DEFAULT_CATALOG, getattr(snap, "capacity", None),
                native=native_histograms(_cloud(snap)))
    branch, title = f"valxel/{state['feature_id']}-observability", f"{state['feature_id']}: observability"
    lines = [f"- {repo}: dashboard template {p['template']} v{p['version']}, {p['availability_pct']:g}% available"
             + (f", latency budget {p['latency_ms']} ms" if p.get("latency_ms") else "")
             + (" (a new dashboard template: a draft until the platform adds it to its catalog)"
                if p.get("draft_template") else "")
             for repo, p in sorted(plan["components"].items())]
    body = (f"Approved at G4 for {state['feature_id']} ({state.get('title', '')}).\n\n" + "\n".join(lines)
            + "\n\nMerge to record it. The dashboard and alert rules reach the product's Grafana through its "
              "file for the platform (a pull request the tool opens there with them): Grafana shows the "
              "dashboard and runs the rules on production, and their alerts open incidents here.")
    return open_pr(services, gov.full_name, out, branch=branch, title=title, body=body)


def to_platform(services, state: FeatureState, plan: dict) -> dict:
    """The approved dashboard and alert rules into the product's file for the platform
    (platform_products.py): the product's Grafana shows the dashboard and runs the rules on its
    production plane, notifying the tool's incident flow. One pull request to the platform repo."""
    import os

    from .. import platform_products

    pid = state["product_id"]
    snap = services.feature_snapshot(state)
    cloud = _cloud(snap)
    full = merged(getattr(snap, "observability", None) or {}, plan)
    catalog = getattr(snap, "observability_catalog", None) or DEFAULT_CATALOG
    native = native_histograms(cloud)
    board = dashboard(pid, full, catalog, native=native)
    rules = alert_rules(pid, full, catalog, getattr(snap, "capacity", None), native=native)["groups"][0]["rules"]
    return platform_products.propose(services, product_id=pid, cloud=cloud,
                                     infra_repo=os.environ.get("VALXEL_INFRA_REPO", ""),
                                     thread_id=state.get("feature_id", ""), dashboards=[board], alerts=rules)


def open_pr(services, repo: str, out: dict[str, str], *, branch: str, title: str, body: str,
            labels: list[str] | None = None) -> dict:
    """The files on a branch and one pull request for them, labelled for the governance repo's reviewers."""
    gh = services.github
    for path, content in out.items():
        gh.put_file(repo=repo, branch=branch, path=path, content=content, message=title)
    pr = gh.open_pr(repo=repo, branch=branch, title=title, files=list(out),
                    labels=labels or ["valxel", "observability"], body=body)
    return {"url": pr["url"], "files": list(out)}


# -- G6

def _plan_sli(p: dict) -> str:
    """The SLI a planned component is measured by. Plans approved before it was recorded: its
    template's, or HTTP when it had a latency budget (what G6 assumed then)."""
    if "sli" in p:
        return p["sli"] or ""
    tpl = p.get("draft_template") or DEFAULT_CATALOG["templates"].get(p.get("template", ""), {})
    return tpl.get("sli", "http" if p.get("latency_ms") else "")


MIN_HISTORY_S = 120  # four 30 s scrapes: less history after the rollout than this can't show traffic


def _since(state: FeatureState, repo: str, now_s: float) -> float | None:
    """When the component reached staging, from its deployment record; None when that time is
    missing, unreadable or in the future. Only traffic after it is evidence for this revision."""
    from datetime import datetime

    dep = (state.get("deployments") or {}).get(repo) or {}
    if dep.get("env") != "staging" or not dep.get("deployed_at"):
        return None
    try:
        at = datetime.fromisoformat(str(dep["deployed_at"]).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None
    return at if at <= now_s else None


def _listener_traffic(services, state: FeatureState, rt: dict, repo: str, component: str) -> str:
    """Whether the component's Kafka listener handled a record in staging since it was rolled out:
    data, none, or unknown when the store can't be read or answers with nothing usable (never a
    reason to say none). Dev and change sets share the plane, so the query names staging."""
    import time

    from ..environments import names
    from ..product_metrics import _label, store_for

    product_id = state.get("product_id", "")
    now_s = time.time()
    since = _since(state, repo, now_s)
    if since is None or now_s - since < MIN_HISTORY_S:
        return "unknown"  # no trustworthy rollout time, or too little history since it
    window = int(now_s - since)  # never reaches back before the rollout: the old revision isn't evidence
    try:
        ws = services.workspaces.workspace_of(product_id) if getattr(services, "workspaces", None) else ""
        store = store_for(product_id, rt, "nonprod", workspace=ws)
        project = rt.get("openchoreo_project") or names(product_id)["project"]
        sel = f'project="{_label(project)}",environment="staging",component="{_label(component)}"'
        # The counter's increase over the whole window since rollout: a single record anywhere in it counts.
        body = store.query(f"sum(increase(spring_kafka_listener_seconds_count{{{sel}}}[{window}s]))", now_s)
    except Exception:  # noqa: BLE001 - an unreadable store leaves it unknown, never blocks G6
        return "unknown"
    return _listener_verdict(body)


def _listener_verdict(body) -> str:
    """data, none or unknown from the store's answer. none only for a successful empty answer or
    valid zeros; a failed, malformed or entirely non-finite answer is unknown."""
    import math

    data = body.get("data") if isinstance(body, dict) and body.get("status") == "success" else None
    result = data.get("result") if isinstance(data, dict) else None
    if not isinstance(result, list):
        return "unknown"
    values: list[float] = []
    for series in result:
        sample = series.get("value") if isinstance(series, dict) else None
        if not isinstance(sample, list) or len(sample) < 2:
            return "unknown"
        try:
            values.append(float(sample[1]))
        except (TypeError, ValueError):
            return "unknown"
    finite = [v for v in values if math.isfinite(v)]
    if values and not finite:
        return "unknown"
    return "data" if any(v > 0 for v in finite) else "none"


def evidence(services, state: FeatureState, lane=None) -> dict | None:
    """G6: each component's approved plan, and whether staging recorded traffic on its SLI: HTTP
    through the OpenChoreo observer, a Kafka listener from the metrics store. None when the feature
    has no plan and changes nothing that runs code."""
    plan = (state.get("observability_plan") or {}).get("components") or {}
    if not plan:
        return None
    rows = []
    for repo, p in sorted(plan.items()):
        row = {"repo": repo, "template": p["template"], "version": p["version"],
               "availability_pct": p["availability_pct"], "latency_ms": p.get("latency_ms", 0),
               "draft": bool(p.get("draft_template")), "staging": "unknown"}
        sli = _plan_sli(p)
        rt = (getattr(lane, "runtime", None) or {}) if lane is not None else {}
        short = repo.split("/", 1)[-1]
        comp = (rt.get("components") or {}).get(repo) or (rt.get("components") or {}).get(short) or short
        if sli == "messaging":  # OBS-03: a Kafka worker serves no HTTP; its dashboard needs listener traffic
            row["staging"] = _listener_traffic(services, state, rt, repo, comp.rsplit("/", 1)[-1])
        elif sli == "http":  # a component with a request SLI: its dashboard needs HTTP traffic
            try:
                got = services.openchoreo.observe(component=comp,
                                                  env="staging", project=rt.get("openchoreo_project"),
                                                  namespace=rt.get("namespace"), minutes=24 * 60)
                if got.get("available"):
                    http = (got.get("metrics") or {}).get("http") or {}
                    row["staging"] = "data" if any(series for series in http.values()) else "none"
            except Exception:  # noqa: BLE001 - an observer that can't answer leaves it unknown, never blocks G6
                row["staging"] = "unknown"
        rows.append(row)
    return {"components": rows, "pr": state.get("observability_pr") or "",
            "missing_data": [r["repo"] for r in rows if r["staging"] == "none"]}


def for_feature(services, state: FeatureState, snap) -> list[dict]:
    """G4: the proposals for the components the design's HLD affects or creates. Empty when there
    is no HLD or it can't be read: G4 goes on without the section."""
    from ..agents.parse import parse_affected_repos, parse_new_repos

    ref = (state.get("artifacts") or {}).get("HLD")
    if not ref:
        return []
    try:
        hld = services.artifacts.load(ref)
        comps = parse_affected_repos(hld) + [{"name": r["name"], "role": r["role"]} for r in parse_new_repos(hld)]
        return recommend(getattr(snap, "observability_catalog", None) or DEFAULT_CATALOG,
                         getattr(snap, "observability", None) or {}, comps,
                         capacity=getattr(snap, "capacity", None), data_class=snap.product.data_class)
    except Exception:  # noqa: BLE001 - a design that can't be read gets no section; G4 still goes on
        return []


def record(services, state: FeatureState, plan: dict) -> dict:
    """propose(), never raising: {"url", "files"}, {"error"}, or {} when there is nothing to record."""
    try:
        return propose(services, state, plan) or {}
    except Exception as exc:  # noqa: BLE001 - a pull request that can't be opened never stops the feature
        return {"error": f"{type(exc).__name__}: {exc}"[:500]}
