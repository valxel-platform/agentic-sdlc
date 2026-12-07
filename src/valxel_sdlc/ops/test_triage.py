"""Why a test failed before production, and who fixes it: the non-production triage.

A failure in the change set's environment, dev or staging used to go straight back to the coders
as a code defect. Now it is triaged first, and the coders get it only when the evidence points at
the feature's code. The default is that the failure is ours: the environment is blamed only on
positive evidence, so a real bug can't hide behind "the environment".

Causes, in the order the rules look for them:

- environment: the environment was unhealthy while the stage ran (its health record, below), or
  every failure is an infrastructure error (connection refused, DNS, TLS, timeouts, 502/503/504,
  quotas, pods that won't start) with no assertion failing.
- plan: a criterion failed that no task covers: nobody was asked to build it.
- design: each repo's own unit and contract tests pass, but a criterion spanning two or more
  repos fails where they meet; or only performance failed, with every functional suite green.
- code: the failure points at repos the feature changes (the coders fix it, as before).
- unknown: nothing the feature changed is to blame and the environment looks healthy.

When the rules point anywhere but the feature's code (environment, design, unknown), OpenChoreo's
root-cause analysis is asked about the environment the stage ran in, where the product's policy lets
its telemetry go to the analysis provider (remediation.yaml analysis.rca). Its report reads the
components' logs, traces and metrics, so it can say where the failure started: a component the
feature changed (code; two that disagree: design), or one it didn't, a managed service or the
platform (environment). When the report and the rules disagree, people decide with both readings;
a report that times out, fails or isn't allowed leaves the rules' answer, saying so.

Only code goes back to agents on its own. The rest go to people with the evidence: release
managers decide, and may send the feature back to the architecture (G4 again) or the plan, or to
the coders anyway. A design or spec route reopens an approved gate, so it is never automatic.

The environment health record: signals from non-production environments (Alertmanager, Sentry,
GlitchTip with env dev, staging, a change set's environment) don't open incidents or page
on-call. They are kept here per product and environment, as the evidence above, and staging
errors from the new build hold its promotion even when the tests passed (silent_failures).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime

# Only environments known not to be production skip incidents: an unknown or misspelt label pages
# on-call as production, so a mislabelled production alert can't go quiet.
NONPROD = ("dev", "development", "staging", "stage", "test", "qa", "preview")
KEEP = 100  # signals kept per product and environment
INFRA = re.compile(
    r"connection (?:refused|reset)|ECONNREFUSED|ECONNRESET|ENOTFOUND|EAI_AGAIN|getaddrinfo|name resolution|"
    r"\bDNS\b|\bTLS\b|certificate|timed? ?out|ETIMEDOUT|deadline exceeded|\b50[234]\b|service unavailable|"
    r"bad gateway|gateway timeout|quota|rate limit|\b429\b|ImagePullBackOff|ErrImagePull|CrashLoopBackOff|"
    r"OOMKilled|insufficient (?:cpu|memory)|no nodes available|Evicted", re.I)
CODE_ROUTE, PEOPLE_ROUTE = "coders", "people"


def is_production(env: str | None) -> bool:
    e = str(env or "").strip().lower()
    return not (e in NONPROD or e.startswith("cs-"))  # cs-<feature>: a change set's environment


def _key(product_id: str, env: str) -> str:
    return f"env-health:{product_id}:{env.strip().lower()}"


def record(cluster, sig: dict) -> None:
    """Keep a non-production signal in its environment's health record (newest last)."""
    if cluster is None or is_production(sig.get("env")) or not sig.get("product_id"):
        return
    key = _key(sig["product_id"], sig["env"])
    labels = sig.get("labels") or {}
    keep = {"fingerprint": sig.get("fingerprint", ""), "status": sig.get("status", "firing"),
            "source": sig.get("source", ""), "category": sig.get("category", ""), "title": sig.get("title", ""),
            "component": sig.get("component", ""), "severity": sig.get("severity", ""),
            "at": sig.get("at") or _now(), "url": sig.get("url", ""),
            "release": str(labels.get("release") or labels.get("sha") or labels.get("commit") or "")}
    cluster.put(key, [*(cluster.get(key) or []), keep][-KEEP:])


def signals(cluster, product_id: str, env: str) -> list[dict]:
    return list((cluster.get(_key(product_id, env)) if cluster is not None else None) or [])


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _after(at: str, since: str) -> bool:
    return not since or str(at or "") >= since


def _still_firing(rows: list[dict]) -> list[dict]:
    """The latest of each fingerprint, where that is firing."""
    last: dict[str, dict] = {}
    for r in rows:
        last[r["fingerprint"]] = r
    return [r for r in last.values() if r["status"] == "firing"]


def unhealthy(cluster, product_id: str, env: str, since: str = "") -> list[dict]:
    """Environment-level trouble while the stage ran: platform and dependency alerts (not errors a
    build's own code raised, which are its tests' business) still firing, or that fired since `since`."""
    rows = [r for r in signals(cluster, product_id, env) if r["source"] not in ("sentry", "glitchtip")]
    out = {r["fingerprint"]: r for r in rows if r["status"] == "firing" and _after(r["at"], since)}
    out |= {r["fingerprint"]: r for r in _still_firing(rows)}
    return list(out.values())


def silent_failures(cluster, product_id: str, env: str, since: str, releases: set[str]) -> list[dict]:
    """Errors the new build raised in `env` since its deploy, though its tests passed: error
    tracker issues (Sentry, GlitchTip) tagged with one of the deployed releases, still firing."""
    rows = [r for r in signals(cluster, product_id, env) if r["source"] in ("sentry", "glitchtip")
            and _after(r["at"], since)]
    return [r for r in _still_firing(rows) if r["release"] and any(
        r["release"].startswith(x) or x.startswith(r["release"]) for x in releases if x)]


def _failed_criteria(res: dict) -> list[str]:
    out = []
    for s in (res.get("quality") or {}).get("suites") or []:
        out += [ac for ac, st in ((s.get("details") or {}).get("criteria") or {}).items() if st == "failed"]
    return list(dict.fromkeys(out))


def _suites(res: dict) -> list[dict]:
    return list((res.get("quality") or {}).get("suites") or [])


def _kind(s: dict) -> str:
    return str(s.get("kind") or s.get("suite") or s.get("name") or "").lower()


def _result(cause: str, confidence: str, evidence: list[str], failing: list[str]) -> dict:
    return {"cause": cause, "confidence": confidence, "evidence": evidence[:12], "repos": failing,
            "route": CODE_ROUTE if cause == "code" else PEOPLE_ROUTE}


def _environment(res: dict, lines: list[str], health: list[dict]) -> tuple[str, list[str]] | None:
    if health:
        return "high", [f"{h['title']} ({h['source']}, {h['at']})" for h in health]
    red = [s for s in _suites(res) if s.get("state") == "failed"]
    if lines and not _failed_criteria(res) and not red and all(INFRA.search(x) for x in lines):
        return "medium", ["Every failure is an infrastructure error:", *lines]
    return None


def _design(state: dict, res: dict, lines: list[str]) -> tuple[str, list[str]] | None:
    tasks = state.get("tasks") or []
    suites = _suites(res)
    red = [s for s in suites if s.get("state") == "failed"]
    if red and all("perf" in _kind(s) or "load" in _kind(s) for s in red) and \
            any(s.get("state") == "passed" for s in suites):
        return "low", ["Only performance failed; every functional suite passed. The design's capacity or "
                       "a slow path in the code: a person decides.", *lines]
    own = ("unit", "contract")
    own_green = [s for s in suites if any(k in _kind(s) for k in own) and s.get("state") == "passed"]
    spans = {ac: {t["repo"] for t in tasks if ac in (t.get("acs") or [])} for ac in _failed_criteria(res)}
    across = [ac for ac, repos in spans.items() if len(repos) >= 2]
    if across and own_green and not [s for s in red if any(k in _kind(s) for k in own)]:
        return "medium", [f"{ac} fails where {', '.join(sorted(spans[ac]))} meet, while each repo's own unit "
                          "and contract tests pass: the components may disagree on what the design asks"
                          for ac in across]
    return None


def classify(state: dict, res: dict, lines: list[str], failing: list[str], health: list[dict]) -> dict:
    """The likely cause of a pre-production failure, with its evidence and where it goes."""
    if env := _environment(res, lines, health):
        return _result("environment", *env, failing)
    covered = {ac for t in state.get("tasks") or [] for ac in t.get("acs") or []}
    uncovered = [ac for ac in _failed_criteria(res) if ac not in covered]
    if uncovered:
        return _result("plan", "high", [f"{ac} failed and no task covers it" for ac in uncovered], failing)
    if design := _design(state, res, lines):
        return _result("design", *design, failing)
    if failing:
        return _result("code", "high", lines, failing)
    return _result("unknown", "low", ["Nothing this feature changed is named in the failure, and the "
                                      "environment's record shows nothing wrong.", *lines], failing)


RCA_FOR = ("environment", "design", "unknown")


def wants_rca(t: dict) -> bool:
    """The rules alone can't place it: ask OpenChoreo's analysis where the failure started."""
    return t["cause"] in RCA_FOR


def short(name: str) -> str:
    return str(name or "").rsplit("/", 1)[-1]


def rca_component(t: dict, res: dict, health: list[dict]) -> str:
    """The component to investigate: the first failing one the stage names, else one in the alerts."""
    for r in res.get("results") or []:
        if r.get("state") not in ("success", None) and (r.get("component") or r.get("repo")):
            return short(r.get("component") or r["repo"])
    named = [h["component"] for h in health if h.get("component")]
    return short((t.get("repos") or named or [""])[0])


def _root_causes(report: dict | None) -> list[dict]:
    body = report or {}
    body = (body.get("report") or {}) if "status" in body else body
    return list(((body.get("result") or {}).get("root_causes")) or [])


def _components_of(cause: dict) -> set[str]:
    found = {short(f.get("component")) for f in cause.get("supporting_findings") or [] if f.get("component")}
    return {c for c in found if c}


def with_rca(t: dict, analysis: dict, changed: dict[str, str]) -> dict:
    """The rules' triage, settled by OpenChoreo's report. changed: component -> repo, for the
    components this feature changes. The report's text is evidence for people; it reaches an agent
    only inside an untrusted block."""
    status = analysis.get("status", "skipped")
    causes = [c for c in _root_causes(analysis.get("report")) if str(c.get("confidence", "")).lower() in
              ("high", "medium")] if status == "completed" else []
    if not causes:
        why = analysis.get("why") or ("no root cause it was sure of" if status == "completed" else status)
        return {**t, "rca": {"status": status, "why": why},
                "evidence": [*t["evidence"], f"OpenChoreo's analysis: {why}"][:12]}
    ours = sorted({c for cause in causes for c in _components_of(cause) if c in changed})
    said = [f"OpenChoreo's analysis ({c.get('confidence')}): {str(c.get('summary') or '')[:300]}" for c in causes[:3]]
    rca = {"status": status, "components": sorted({c for cause in causes for c in _components_of(cause)}),
           "ours": ours, "summary": said}
    if ours:
        cause, conf, repos = ("design", "medium", [changed[c] for c in ours]) if len(ours) >= 2 else \
            ("code", "high", [changed[ours[0]]])
    else:
        cause, conf, repos = "environment", "high", t["repos"]
    if t["cause"] == "environment" and t["confidence"] == "high" and cause != "environment":
        # Alerts said the environment, the analysis says our change: people weigh both.
        return {**t, "confidence": "low", "route": PEOPLE_ROUTE, "rca": rca,
                "evidence": [*said, "...but the environment's alerts point elsewhere:", *t["evidence"]][:12]}
    return {**t, "cause": cause, "confidence": conf, "repos": repos, "rca": rca,
            "evidence": [*said, *t["evidence"]][:12], "route": CODE_ROUTE if cause == "code" else PEOPLE_ROUTE}


def describe(t: dict) -> str:
    return f"Triage: {t['cause']} ({t['confidence']} confidence)"
