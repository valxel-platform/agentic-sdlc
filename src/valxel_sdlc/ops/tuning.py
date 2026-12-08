"""Tuning a product's targets and alerts from what production did (ADR 0013, the loop).

    review(signals, plan, component)    the postmortem's question: was each SLO alert that fired
                                        useful or noise, and should an alert have caught it where none fired
    check_verdicts(review, verdicts)    what on-call answered, checked against the question
    summarize(series)                   28 days of the observer's hourly HTTP metrics as numbers
    propose(plan, measured, verdicts)   the changes the rules call for, each with its evidence
    apply(plan, changes)                the product's plan with them made
    catalog_changes(catalog, plans)     template defaults the products keep overriding, as new versions

Fixed rules, no model: people approve every change, as a pull request with its evidence.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from statistics import median

from .observability import BURN_RATES, bucket_ms

SLO_ALERTS = ("fast-burn", "medium-burn", "slow-burn", "at-capacity")
FIRED_VERDICTS = ("useful", "noise")
MISSED = "missed"
# The targets a change steps between: one step at a time, never past the ends.
TARGET_STEPS = (99.0, 99.5, 99.9, 99.95, 99.99)
MIN_HOURS = 14 * 24  # two weeks of data before any target moves
MIN_REQUESTS = 1000
NOISE_LIMIT = 3  # alerts judged noise this often in the window
SLOW_HOURS_SHARE = 0.25  # over its latency budget this share of hours: the budget is wrong, or the code
DEFAULT_FOR = {b["name"]: b["for"] for b in BURN_RATES} | {"at-capacity": "15m"}


class TuningError(ValueError):
    pass


def _short(repo: str) -> str:
    return repo.split("/", 1)[-1]


# -- the postmortem's question

def fired(signals: list[dict]) -> list[dict]:
    """The SLO alerts among an incident's signals, once each: [{"component", "alert"}]."""
    out, seen = [], set()
    for s in signals or []:
        if s.get("source") != "prometheus":
            continue
        labels = s.get("labels") or {}
        name = labels.get("valxel_alert") or next(
            (a for a in SLO_ALERTS if str(labels.get("alertname", "")).endswith(f"-{a}")), "")
        comp = _short(s.get("component") or labels.get("component") or "")
        if name in SLO_ALERTS and comp and (comp, name) not in seen:
            seen.add((comp, name))
            out.append({"component": comp, "alert": name})
    return out


def review(signals: list[dict], plan: dict, component: str = "") -> dict | None:
    """What the postmortem asks about alerts: each SLO alert that fired, and each component with a
    plan that was involved but raised none (did an alert miss it?). None when there's nothing to ask."""
    planned = {_short(r) for r in (plan or {}).get("components") or {}}
    got = fired(signals)
    involved = {_short(c) for c in [component, *((s.get("component") or "") for s in signals or [])] if c}
    alerted = {f["component"] for f in got}
    unalerted = sorted(c for c in involved & planned if c not in alerted)
    if not got and not unalerted:
        return None
    return {"fired": got, "unalerted": unalerted}


def check_verdicts(rv: dict | None, verdicts: list[dict] | None) -> list[dict]:
    """On-call's answers: useful or noise for an alert that fired, missed for a component none fired
    for. Raises TuningError for anything the question didn't ask."""
    if not verdicts:
        return []
    if not rv:
        raise TuningError("This postmortem asks nothing about alerts")
    asked = {(f["component"], f["alert"]) for f in rv["fired"]}
    out, seen = [], set()
    for v in verdicts:
        comp, alert, verdict = v.get("component", ""), v.get("alert", ""), v.get("verdict", "")
        if verdict in FIRED_VERDICTS:
            if (comp, alert) not in asked:
                raise TuningError(f"{comp} {alert or 'alert'} didn't fire in this incident")
        elif verdict == MISSED:
            if comp not in rv["unalerted"]:
                raise TuningError(f"{comp} isn't a component that raised no alert here")
            alert = ""
        else:
            raise TuningError(f"A verdict is one of {', '.join((*FIRED_VERDICTS, MISSED))}, not {verdict!r}")
        if (comp, alert) in seen:
            raise TuningError(f"{comp} {alert} has two verdicts")
        seen.add((comp, alert))
        out.append({"component": comp, "alert": alert, "verdict": verdict})
    return out


# -- what production did

def _num(x) -> float:
    raw = x.get("value") if isinstance(x, dict) else x
    try:
        return float(raw) if raw is not None else math.nan
    except (TypeError, ValueError):
        return math.nan


def _pick(series: dict, *patterns: str, exclude: str = "") -> list:
    for pat in patterns:
        for name, points in series.items():
            low = name.lower()
            if re.search(pat, low) and not (exclude and re.search(exclude, low)):
                return points
    return []


def summarize(series: dict) -> dict:
    """The observer's hourly HTTP series as numbers. It reads the names OpenChoreo's observer uses
    (requestCount, unsuccessfulRequestCount, latency percentiles) and close variants; latency is in
    milliseconds unless the series name says seconds."""
    total = _pick(series, r"^request_?count$|^requests?$|total", exclude=r"unsuccess|success|error|fail")
    good = _pick(series, r"^successful_?request", exclude=r"unsuccess")
    bad = _pick(series, r"unsuccess|error|fail")
    lat_name = next((n for pat in (r"p95|95", r"p90|90", r"p99|99", r"mean|avg") for n in series
                     if re.search(pat, n.lower()) and "latenc" in n.lower()), "")
    lat = series.get(lat_name, []) if lat_name else []
    scale = 1000.0 if lat_name and re.search(r"second|_s$", lat_name.lower()) else 1.0
    hours = max(len(total), len(good), len(bad))
    req = sum(v for v in map(_num, total) if not math.isnan(v))
    err = sum(v for v in map(_num, bad) if not math.isnan(v))
    if not req and good:  # only successes and failures: the total is both
        req = sum(v for v in map(_num, good) if not math.isnan(v)) + err
    # Per calendar month, for the budget rule.
    by_month: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])
    for points, slot in ((total or good, 0), (bad, 1)):
        for x in points:
            month, v = str(x.get("timestamp", "") if isinstance(x, dict) else "")[:7], _num(x)
            if month and not math.isnan(v):
                by_month[month][slot] += v
    if not total:
        for r_e in by_month.values():
            r_e[0] += r_e[1]
    lats = [v * scale for v in map(_num, lat) if not math.isnan(v) and v > 0]
    return {
        "hours": hours, "requests": round(req), "errors": round(err),
        "availability_pct": round(100 * (1 - err / req), 4) if req else None,
        "p95_ms": round(median(lats), 1) if lats else None,
        "latencies_ms": lats,
        "monthly": {mo: round(100 * (1 - e / r), 4) for mo, (r, e) in sorted(by_month.items()) if r},
    }


# -- the rules

def step_down(target: float) -> float:
    lower = [t for t in TARGET_STEPS if t < target]
    return lower[-1] if lower else target


def step_up(target: float) -> float:
    higher = [t for t in TARGET_STEPS if t > target]
    return higher[0] if higher else target


def _double(duration: str) -> str:
    m = re.fullmatch(r"(\d+)([smhd])", duration or "")
    return f"{int(m.group(1)) * 2}{m.group(2)}" if m else duration


def _budget(ms: float) -> int:
    """A latency budget the components can measure: the next bucket boundary up."""
    return bucket_ms(ms)


def _cited(vs: list[dict]) -> list[str]:
    return sorted({v.get("incident_id", "") for v in vs} - {""})


def _change(repo: str, field: str, frm, to, why: str, evidence: list[str] | None = None) -> dict:
    return {"repo": repo, "field": field, "from": frm, "to": to, "why": why, "evidence": evidence or []}


def _noise_rule(repo: str, p: dict, m: dict, mine: list[dict], enough: bool) -> dict | None:
    """Alerts that kept being noise: a target stricter than it runs is loosened; otherwise the
    noisiest alert is confirmed for longer before it fires."""
    noisy = [v for v in mine if v["verdict"] == "noise"]
    if len(noisy) < NOISE_LIMIT:
        return None
    target, avail = float(p.get("availability_pct") or 0), m.get("availability_pct")
    if enough and avail is not None and avail < target and step_down(target) < target:
        return _change(repo, "availability_pct", target, step_down(target),
                       f"Its alerts were judged noise {len(noisy)} times, and it ran at {avail:g}% against a "
                       f"{target:g}% target: the target is stricter than it runs.", _cited(noisy))
    alert, n = Counter(v["alert"] for v in noisy).most_common(1)[0]
    now = (p.get("alert_for") or {}).get(alert, DEFAULT_FOR.get(alert, "5m"))
    return _change(repo, f"alert_for.{alert}", now, _double(now),
                   f"{alert} was judged noise {n} times while the target held: confirm it for longer before it "
                   "fires.", _cited(noisy))


def _budget_rule(repo: str, p: dict, m: dict, months: list[str] | None) -> dict | None:
    """The error budget spent two months running."""
    target, monthly = float(p.get("availability_pct") or 0), m.get("monthly") or {}
    if not months or step_down(target) >= target:
        return None
    if not all(monthly.get(mo) is not None and monthly[mo] < target for mo in months):
        return None
    runs = ", ".join(f"{mo}: {monthly[mo]:g}%" for mo in months)
    return _change(repo, "availability_pct", target, step_down(target),
                   f"Its error budget ran out two months running ({runs}). Relax the target, or keep it and "
                   "plan reliability work: say which in the review.")


def _missed_rule(repo: str, p: dict, m: dict, missed: list[dict], enough: bool) -> dict | None:
    """An incident no alert caught: a tighter target where it runs better, else a tighter latency budget."""
    if not missed:
        return None
    target, avail = float(p.get("availability_pct") or 0), m.get("availability_pct")
    if enough and avail is not None and avail >= step_up(target) > target:
        return _change(repo, "availability_pct", target, step_up(target),
                       f"{len(missed)} incident(s) reached people with no alert from it, and it runs at {avail:g}%: "
                       "a tighter target would have alerted.", _cited(missed))
    p95, budget = m.get("p95_ms"), p.get("latency_ms") or 0
    if p95 and budget and _budget(p95 * 1.5) < budget:
        return _change(repo, "latency_ms", budget, _budget(p95 * 1.5),
                       f"{len(missed)} incident(s) reached people with no alert from it. Its availability is "
                       f"already close to target, so tighten the latency budget to 1.5 times its usual 95th "
                       f"percentile ({p95:g} ms).", _cited(missed))
    return None


def _better_rule(repo: str, p: dict, m: dict) -> dict | None:
    """Far better than its target: people come to rely on what it really does."""
    target, avail = float(p.get("availability_pct") or 0), m.get("availability_pct")
    one, two = step_up(target), step_up(step_up(target))
    if avail is None or not (two > one > target) or avail < two:
        return None
    return _change(repo, "availability_pct", target, one,
                   f"It ran at {avail:g}% against a {target:g}% target over the window: people rely on what it "
                   "does, so tighten the target one step.")


def _latency_rule(repo: str, p: dict, m: dict) -> dict | None:
    """The latency budget against what it really does."""
    lats, budget, p95 = m.get("latencies_ms") or [], p.get("latency_ms") or 0, m.get("p95_ms")
    if not lats or not budget or not p95:
        return None
    slow = sum(1 for v in lats if v > budget) / len(lats)
    if slow > SLOW_HOURS_SHARE and _budget(p95 * 1.2) > budget:
        return _change(repo, "latency_ms", budget, _budget(p95 * 1.2),
                       f"Over its {budget} ms budget in {slow:.0%} of hours (usual 95th percentile {p95:g} ms): "
                       "raise the budget, or make it faster and keep it.")
    if p95 < 0.4 * budget and _budget(p95 * 2) < budget:
        return _change(repo, "latency_ms", budget, _budget(p95 * 2),
                       f"Its usual 95th percentile is {p95:g} ms against a {budget} ms budget: a slowdown would "
                       "go unnoticed. Tighten it to twice what it does.")
    return None


def propose(plan: dict, measured: dict[str, dict], verdicts: list[dict], *,
            months: list[str] | None = None) -> list[dict]:
    """The changes the rules call for: [{"repo", "field", "from", "to", "why", "evidence"}].
    `measured`: repo -> summarize(); `verdicts`: postmortem answers in the window, each with
    "incident_id"; `months`: the last two complete months, oldest first, for the budget rule.
    At most one target change and one latency change per component, in the rules' order."""
    out: list[dict] = []
    for repo, p in sorted(((plan or {}).get("components") or {}).items()):
        m = measured.get(repo) or {}
        enough = m.get("hours", 0) >= MIN_HOURS and m.get("requests", 0) >= MIN_REQUESTS
        mine = [v for v in verdicts if v.get("component") == _short(repo)]
        missed = [v for v in mine if v["verdict"] == MISSED]
        candidates = [_noise_rule(repo, p, m, mine, enough), _budget_rule(repo, p, m, months),
                      _missed_rule(repo, p, m, missed, enough)]
        if enough and all(v["verdict"] == "useful" for v in mine):
            candidates.append(_better_rule(repo, p, m))
        if enough:
            candidates.append(_latency_rule(repo, p, m))
        fields: set[str] = set()
        for c in candidates:
            kind = "target" if c and c["field"] == "availability_pct" else c["field"] if c else ""
            if c and kind not in fields:
                fields.add(kind)
                out.append(c)
    return out


def apply(plan: dict, changes: list[dict], *, approver: str = "tuning review") -> dict:
    """The product's plan with the changes made (approval comes from merging the pull request)."""
    import copy

    out = copy.deepcopy(plan or {"components": {}})
    for c in changes:
        p = out["components"][c["repo"]]
        if c["field"].startswith("alert_for."):
            p.setdefault("alert_for", {})[c["field"].split(".", 1)[1]] = c["to"]
        else:
            p[c["field"]] = c["to"]
        p["tuned_by"] = approver
    return out


# -- the catalog

def _moved_defaults(tid: str, t: dict, rows: list[tuple[str, dict]], min_components: int,
                    min_products: int) -> list[dict]:
    default = int(t.get("latency_ms") or 0)
    if not default:
        return []
    moved = [(pid, int(p.get("latency_ms") or 0)) for pid, p in rows if p.get("latency_ms")]
    out = []
    for direction, same in (("lower", [(pid, v) for pid, v in moved if v < default]),
                            ("higher", [(pid, v) for pid, v in moved if v > default])):
        products = sorted({pid for pid, _ in same})
        to = _budget(median(v for _, v in same)) if same else default
        if len(same) >= min_components and len(products) >= min_products and to != default:
            out.append({"template": tid, "field": "latency_ms", "from": default, "to": to,
                        "version": int(t.get("version", 1)) + 1, "products": products,
                        "why": f"{len(same)} components in {len(products)} products set a {direction} latency "
                               f"budget than the default {default} ms (median {to} ms)."})
    return out


def catalog_changes(catalog: dict, plans: dict[str, dict], *, live: set[str] | None = None,
                    min_components: int = 3, min_products: int = 2) -> list[dict]:
    """Template defaults the products keep moving the same way, and drafts in use: what the
    platform's catalog should change. `plans`: product id -> its runtime/observability.yaml;
    `live`: repos with production traffic (a draft is proposed once a release has used it).
    [{"template", "field", "from", "to", "version", "why", "products"}]"""
    templates = (catalog or {}).get("templates") or {}
    by_tpl: dict[str, list[tuple[str, dict]]] = defaultdict(list)
    drafts: dict[str, list[tuple[str, str, dict]]] = defaultdict(list)
    for pid, plan in sorted(plans.items()):
        for repo, p in ((plan or {}).get("components") or {}).items():
            if p.get("draft_template") and (live is None or repo in live):
                drafts[p["template"]].append((pid, repo, p["draft_template"]))
            elif not p.get("draft_template") and p.get("template") in templates:
                by_tpl[p["template"]].append((pid, p))
    out = []
    for tid, rows in sorted(by_tpl.items()):
        out += _moved_defaults(tid, templates[tid], rows, min_components, min_products)
    for tid, used in sorted(drafts.items()):
        name = re.sub(r"-draft$", "", tid)
        if name in templates:
            continue
        t = {k: v for k, v in used[0][2].items() if k != "draft"}
        t["title"] = str(t.get("title", name)).replace(" (draft)", "")
        out.append({"template": name, "field": "new", "from": None, "to": t, "version": 1,
                    "why": f"A draft approved at G4 for {', '.join(sorted({r for _, r, _ in used}))}, now in "
                           "production: add it to the catalog so the next one reuses it.",
                    "products": sorted({pid for pid, _, _ in used})})
    return out


def catalog_text(original: str, catalog: dict, changes: list[dict]) -> str:
    """The platform's catalog file with the changes made: each changed template one version up, new
    templates added, the file's header comments kept."""
    import copy

    import yaml

    doc = copy.deepcopy(catalog)
    templates = doc.setdefault("templates", {})
    for c in changes:
        if c["field"] == "new":
            templates[c["template"]] = {k: v for k, v in c["to"].items() if k != "draft"} | {"version": 1}
        else:
            templates[c["template"]] = {**templates[c["template"]], c["field"]: c["to"], "version": c["version"]}
    header = []
    for line in (original or "").splitlines():
        if line.startswith("#") or not line.strip():
            header.append(line)
        else:
            break
    body = yaml.safe_dump({"version": doc.get("version", 1), "templates": templates}, sort_keys=False)
    return ("\n".join(header).rstrip() + "\n" if any(h.strip() for h in header) else "") + body
