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

from ..state import FeatureState

# Roles whose repos run nothing the tool can watch: no plan for them.
NO_RUNTIME = ("library", "mobile", "acceptance")

# Multi-window burn rates (Google SRE workbook), against a 30-day error budget.
BURN_RATES: tuple[dict[str, Any], ...] = (
    {"name": "fast-burn", "rate": 14.4, "long": "1h", "short": "5m", "for": "2m", "severity": "critical",
     "says": "2% of the month's error budget in an hour"},
    {"name": "medium-burn", "rate": 6.0, "long": "6h", "short": "30m", "for": "15m", "severity": "high",
     "says": "5% of the month's error budget in 6 hours"},
    {"name": "slow-burn", "rate": 1.0, "long": "3d", "short": "6h", "for": "1h", "severity": "warning",
     "says": "10% of the month's error budget in 3 days"},
)
TIER_AVAILABILITY = {1: 99.95, 2: 99.9, 3: 99.5}
# What a person may set at G4: anything tighter can't be measured in a month, anything looser
# isn't a target.
AVAILABILITY_RANGE = (90.0, 99.99)
LATENCY_RANGE_MS = (10, 600_000)

_HTTP = {
    "total": 'sum(rate(http_server_request_duration_seconds_count{{job="{component}"}}[{window}]))',
    "bad": 'sum(rate(http_server_request_duration_seconds_count{{job="{component}",'
           'http_response_status_code=~"5.."}}[{window}]))',
    "fast": 'sum(rate(http_server_request_duration_seconds_bucket{{job="{component}",le="{le}"}}[{window}]))',
}
_MESSAGING = {
    "total": 'sum(rate(messaging_process_duration_seconds_count{{job="{component}"}}[{window}]))',
    "bad": 'sum(rate(messaging_process_duration_seconds_count{{job="{component}",error_type!=""}}[{window}]))',
    "fast": 'sum(rate(messaging_process_duration_seconds_bucket{{job="{component}",le="{le}"}}[{window}]))',
}

DEFAULT_CATALOG: dict = {
    "version": 1,
    "templates": {
        "http-service": {
            "version": 1, "title": "HTTP service",
            "roles": ["provider", "bff", "consumer", "mcp-server", "knowledge", "document-intake"],
            "latency_ms": 500, "sli": "http",
            "panels": ["requests", "errors", "latency", "error-budget", "replicas"],
        },
        "event-worker": {
            "version": 1, "title": "Event worker",
            "roles": ["event-worker", "reporting"],
            "latency_ms": 5000, "sli": "messaging",
            "panels": ["throughput", "failures", "latency", "error-budget", "replicas"],
        },
        "third-party-edge": {
            "version": 1, "title": "Third-party edge (webhooks in, calls out)",
            "roles": ["connector", "channel"],
            "latency_ms": 1000, "sli": "http",
            "panels": ["requests", "errors", "latency", "error-budget", "replicas"],
        },
        "agent-service": {
            "version": 1, "title": "Agent",
            "roles": ["agent"],
            "latency_ms": 60000, "sli": "http",
            "panels": ["requests", "errors", "latency", "error-budget", "replicas"],
        },
        "scheduled-job": {
            "version": 1, "title": "Scheduled job",
            "roles": ["job", "transform"],
            # A job's runs are watched by the platform's log rules (job-failed, job-missed), not by
            # a request ratio: no burn-rate alerts, a dashboard of its runs.
            "latency_ms": 0, "sli": "",
            "panels": ["replicas"],
        },
    },
}

PANELS = {
    "requests": ("Requests per second", "{total}"),
    "throughput": ("Events per second", "{total}"),
    "errors": ("Errors (share of requests)", "({bad}) / ({total})"),
    "failures": ("Failed events (share)", "({bad}) / ({total})"),
    "latency": ("Within the latency budget (share)", "({fast}) / ({total})"),
    "error-budget": ("Error budget left this month", "1 - (({bad30}) / ({total30})) / {budget}"),
    "replicas": ("Replicas", 'sum(kube_deployment_status_replicas{{deployment="{component}"}})'),
}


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
        raise ObservabilityError("observability.yaml needs templates")
    for tid, t in templates.items():
        if not re.fullmatch(r"[a-z][a-z0-9-]{1,40}", str(tid)):
            raise ObservabilityError(f"template {tid!r}: ids are lower case letters, digits and dashes")
        if not isinstance(t.get("version"), int) or t["version"] < 1:
            raise ObservabilityError(f"template {tid}: version must be a whole number from 1")
        if not t.get("roles"):
            raise ObservabilityError(f"template {tid}: name the repo roles it fits")
        if t.get("sli", "") not in ("", "http", "messaging"):
            raise ObservabilityError(f"template {tid}: sli must be http, messaging or empty")
        unknown = set(t.get("panels") or []) - set(PANELS)
        if unknown:
            raise ObservabilityError(f"template {tid}: unknown panels {sorted(unknown)}")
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
    return ("# Each component's targets, alert template and dashboard, approved at G4 (ADR 0013).\n"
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
                   "latency_ms": int(before.get("latency_ms") if before.get("latency_ms") is not None
                                     else t.get("latency_ms", 0)),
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
                   "why": f"No template in the catalog fits {role} components: a draft from the HTTP service "
                          "template, for this component until the platform adds it to the catalog."}
        tpl = rec.get("draft_template") or catalog["templates"].get(rec["template"]) or _draft(role)
        # What each offered template means, so a choice can be checked and shown without the catalog.
        offered = {tid: _brief(catalog["templates"][tid]) for tid in options if tid in catalog["templates"]}
        offered[rec["template"]] = _brief(tpl)
        out.append({"repo": repo, "role": role, "title": tpl.get("title", rec["template"]),
                    "options": options, "templates": offered, "tier": tier, **rec,
                    "alerts": alerts(rec["availability_pct"], tpl.get("sli", ""), _max_replicas(capacity, repo))})
    return out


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
        if tpl.get("sli") and not LATENCY_RANGE_MS[0] <= lat <= LATENCY_RANGE_MS[1]:
            raise ObservabilityError(f"{repo}: the latency budget must be between {LATENCY_RANGE_MS[0]} ms and "
                                     f"{LATENCY_RANGE_MS[1]} ms")
        changed = bool(c) and (tid != rec["template"] or avail != rec["availability_pct"] or lat != rec["latency_ms"])
        out[repo] = {"role": rec["role"], "template": tid,
                     "version": int(draft["version"] if draft else tpl.get("version", 1)),
                     "availability_pct": avail, "latency_ms": lat if tpl.get("sli") else 0,
                     "choice": ("changed" if changed else rec["choice"]),
                     **({"draft_template": draft} if draft else {}),
                     **({"approved_by": approver} if approver else {})}
    return {"components": out}


def merged(product: dict, plan: dict) -> dict:
    """The product's file with this feature's plan applied."""
    comps = dict((product or {}).get("components") or {})
    for repo, p in (plan.get("components") or {}).items():
        comps[repo] = {k: v for k, v in p.items() if k != "choice"}
    return {"components": comps}


# -- rendering

def _queries(template: dict, component: str) -> dict:
    sli = template.get("sli", "")
    q = _HTTP if sli == "http" else _MESSAGING if sli == "messaging" else {}
    return {k: v for k, v in (template.get("queries") or q).items()}


def _template(catalog: dict, p: dict) -> dict:
    return p.get("draft_template") or (catalog.get("templates") or {}).get(p["template"]) or {}


def dashboard(product_id: str, plan: dict, catalog: dict) -> dict:
    """One Grafana dashboard for the product, a row per component."""
    panels, y, pid = [], 0, 1
    for repo in sorted(plan.get("components") or {}):
        p = plan["components"][repo]
        comp = repo.split("/", 1)[-1]
        t = _template(catalog, p)
        q = _queries(t, comp)
        panels.append({"type": "row", "title": f"{comp} ({p['template']} v{p['version']})", "id": pid,
                       "gridPos": {"h": 1, "w": 24, "x": 0, "y": y}, "collapsed": False})
        pid, y = pid + 1, y + 1
        fill = {"component": comp, "budget": f"{1 - p['availability_pct'] / 100:.6g}"}
        if q:
            fill |= {"total": q["total"].format(component=comp, window="5m"),
                     "bad": q["bad"].format(component=comp, window="5m"),
                     "fast": q["fast"].format(component=comp, window="5m", le=f"{p['latency_ms'] / 1000:g}"),
                     "total30": q["total"].format(component=comp, window="30d"),
                     "bad30": q["bad"].format(component=comp, window="30d")}
        x = 0
        for name in t.get("panels") or []:
            title, expr = PANELS[name]
            if "{total}" in expr and not q:
                continue
            panels.append({"type": "timeseries", "title": title, "id": pid,
                           "gridPos": {"h": 8, "w": 6, "x": x, "y": y},
                           "targets": [{"refId": "A", "expr": expr.format(**fill)}]})
            pid, x = pid + 1, (x + 6) % 24
            if x == 0:
                y += 8
        y += 8 if x else 0
    return {"title": f"{product_id}: components", "uid": f"valxel-{product_id.lower()}-components"[:40],
            "tags": ["valxel", product_id], "schemaVersion": 39, "time": {"from": "now-24h", "to": "now"},
            "panels": panels}


def alert_rules(product_id: str, plan: dict, catalog: dict, capacity: dict | None = None) -> dict:
    """Prometheus rules: each component's burn-rate alerts and its at-capacity alert, labelled so
    Alertmanager's webhook to /api/signals/alertmanager opens or joins the right incident."""
    rules = []
    for repo in sorted(plan.get("components") or {}):
        p = plan["components"][repo]
        comp = repo.split("/", 1)[-1]
        t = _template(catalog, p)
        q = _queries(t, comp)
        labels = {"valxel_product": product_id, "component": comp}
        for a in alerts(p["availability_pct"], t.get("sli", ""), _max_replicas(capacity, repo)):
            if a["name"] == "at-capacity":
                expr = (f'sum(kube_deployment_status_replicas{{deployment="{comp}"}}) >= {a["replicas_at"]}')
                rules.append({"alert": f"{comp}-at-capacity", "expr": expr,
                              "for": (p.get("alert_for") or {}).get("at-capacity", "15m"),
                              "labels": {**labels, "severity": "warning", "valxel_alert": "at-capacity"},
                              "annotations": {"summary": f"{comp}: {a['says']}"}})
                continue
            b = next(x for x in BURN_RATES if x["name"] == a["name"])
            ratio = "(({bad}) / ({total}))"
            long_r = ratio.format(bad=q["bad"].format(component=comp, window=b["long"]),
                                  total=q["total"].format(component=comp, window=b["long"]))
            short_r = ratio.format(bad=q["bad"].format(component=comp, window=b["short"]),
                                   total=q["total"].format(component=comp, window=b["short"]))
            rules.append({"alert": f"{comp}-{a['name']}",
                          "expr": f"{long_r} > {a['error_share_over']:.6g} and {short_r} > {a['error_share_over']:.6g}",
                          # A tuned confirmation time (ops/tuning.py) replaces the default.
                          "for": (p.get("alert_for") or {}).get(a["name"], b["for"]),
                          "labels": {**labels, "severity": a["severity"], "valxel_alert": a["name"]},
                          "annotations": {"summary": f"{comp}: {a['says']}",
                                          "target": f"{p['availability_pct']:g}% available"}})
    return {"groups": [{"name": f"valxel-{product_id.lower()}-slo", "rules": rules}]}


# -- the pull request

FILES = ("runtime/observability.yaml", "runtime/observability/dashboard.json", "runtime/observability/alerts.yaml")


def files(product_id: str, product: dict, plan: dict, catalog: dict, capacity: dict | None = None) -> dict[str, str]:
    full = merged(product, plan)
    return {FILES[0]: dump_product(full),
            FILES[1]: json.dumps(dashboard(product_id, full, catalog), indent=2) + "\n",
            FILES[2]: yaml.safe_dump(alert_rules(product_id, full, catalog, capacity), sort_keys=False)}


def propose(services, state: FeatureState, plan: dict) -> dict | None:
    """One pull request to the product's governance repo with the plan, the dashboard and the alert
    rules. The product owners and architects review it (CODEOWNERS), as they do capacity."""
    if not (plan.get("components") or {}):
        return None
    pid = state["product_id"]
    snap = services.feature_snapshot(state)
    gov = services.settings.entry(pid).governance
    out = files(pid, getattr(snap, "observability", None) or {}, plan,
                getattr(snap, "observability_catalog", None) or DEFAULT_CATALOG, getattr(snap, "capacity", None))
    branch, title = f"valxel/{state['feature_id']}-observability", f"{state['feature_id']}: observability"
    lines = [f"- {repo}: {p['template']} v{p['version']}, {p['availability_pct']:g}% available"
             + (f", latency budget {p['latency_ms']} ms" if p.get("latency_ms") else "")
             + (" (a new template: a draft until the platform adds it to its catalog)"
                if p.get("draft_template") else "")
             for repo, p in sorted(plan["components"].items())]
    body = (f"Approved at G4 for {state['feature_id']} ({state.get('title', '')}).\n\n" + "\n".join(lines)
            + "\n\nMerge to apply: the platform's sync loads the dashboard into Grafana and the rules into "
              "Prometheus, whose Alertmanager posts to the tool's incident flow.")
    return open_pr(services, gov.full_name, out, branch=branch, title=title, body=body)


def open_pr(services, repo: str, out: dict[str, str], *, branch: str, title: str, body: str) -> dict:
    """The files on a branch and one pull request for them, labelled for the governance repo's reviewers."""
    gh = services.github
    for path, content in out.items():
        gh.put_file(repo=repo, branch=branch, path=path, content=content, message=title)
    pr = gh.open_pr(repo=repo, branch=branch, title=title, files=list(out), labels=["valxel", "observability"],
                    body=body)
    return {"url": pr["url"], "files": list(out)}


# -- G6

def evidence(services, state: FeatureState, lane=None) -> dict | None:
    """G6: each component's approved plan, and whether staging recorded HTTP traffic for it through
    the OpenChoreo observer. None when the feature has no plan and changes nothing that runs code."""
    plan = (state.get("observability_plan") or {}).get("components") or {}
    if not plan:
        return None
    rows = []
    for repo, p in sorted(plan.items()):
        row = {"repo": repo, "template": p["template"], "version": p["version"],
               "availability_pct": p["availability_pct"], "latency_ms": p.get("latency_ms", 0),
               "draft": bool(p.get("draft_template")), "staging": "unknown"}
        if p.get("latency_ms"):  # a component with a request SLI: its dashboard needs HTTP traffic
            try:
                rt = (getattr(lane, "runtime", None) or {}) if lane is not None else {}
                short = repo.split("/", 1)[-1]
                comps = rt.get("components") or {}
                got = services.openchoreo.observe(component=comps.get(repo) or comps.get(short) or short,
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
