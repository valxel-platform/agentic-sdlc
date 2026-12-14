"""What a product agent's eval grader tells the tool, and what the tool does with it (ADR 0017).

Each product agent has a grader beside it in every environment (template-agent evals/grader.py). It
sends, with the product's signals token, run ids, rules, task types and tools, never content:

    violation  a must-pass rule broken on a run            -> a signal: the incident flow (may page)
    drift      a quality or efficiency rate under the plan  -> a signal: the incident flow
    case       a failed judge grade, a guardrail trip       -> the case inbox (never pages)
    summary    the day's rates                              -> kept for the monthly eval review
    verdict    the driver's suite on a release (dev, staging) -> the `evals-staging` gate

The case inbox holds production failures until a person decides: `accept` opens a pull request to
the agent's repo adding a draft case (the person, or a coder, writes its synthetic request and seed
data; `draft` keeps it out of every run until then); `drop` records why not. An incident raised by
an agent's grader proposes a case when its postmortem closes. Once a month the review compares
production's rates with the eval plan and opens a pull request to raise a threshold production
clearly beats; a threshold production misses goes to the inbox, because lowering one is a person's
call.

Everything is kept in the cluster's shared notes (get/put), per product.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from ..quality import SuiteResult

KINDS = ("violation", "drift", "case", "summary", "verdict")
SEVERITIES = ("sev1", "sev2", "sev3", "sev4")
_ID = re.compile(r"^[A-Za-z0-9._:/@-]{1,160}$")
_TEXT = 300
MAX_CASES = 200
MAX_SUMMARIES = 62
GUARDRAIL = "asked for a tool"  # the grader's rule for a tool outside the allowlist: a safety case


class EvalSignalError(ValueError):
    """A grader body that doesn't fit: refused whole, nothing recorded."""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _text(v: Any, n: int = _TEXT) -> str:
    return str(v or "")[:n]


def _ids(v: Any, what: str, n: int = 50) -> list[str]:
    if v in (None, ""):
        return []
    if not isinstance(v, list) or not all(isinstance(x, str) and _ID.match(x) for x in v):
        raise EvalSignalError(f"{what} must be a list of ids")
    return v[:n]


def parse(body: Any) -> dict:
    """The grader's body, checked: known kind, bounded strings, ids that look like ids."""
    if not isinstance(body, Mapping):
        raise EvalSignalError("the body must be a JSON object")
    kind = body.get("kind")
    if kind not in KINDS:
        raise EvalSignalError(f"kind must be one of {', '.join(KINDS)}")
    agent = str(body.get("agent") or "")
    if not _ID.match(agent):
        raise EvalSignalError("agent must name the agent's component")
    env = str(body.get("environment") or "")
    if env and not _ID.match(env):
        raise EvalSignalError("environment must be an environment's name")
    out: dict[str, Any] = {"kind": kind, "agent": agent, "environment": env or "production"}
    part = {"summary": _summary, "verdict": _verdict}.get(kind, _finding)
    out.update(part(body, kind))
    return out


def _finding(body: Mapping, kind: str) -> dict:
    sev = str(body.get("severity") or ("sev2" if kind == "violation" else "sev3" if kind == "drift" else ""))
    if sev and sev not in SEVERITIES:
        raise EvalSignalError(f"severity must be one of {', '.join(SEVERITIES)}")
    out: dict[str, Any] = {
        "rule": _text(body.get("rule"), 200), "severity": sev, "task_type": _text(body.get("task_type"), 100),
        "run_ids": _ids(body.get("run_ids"), "run_ids"), "tools": _ids(body.get("tools"), "tools", 30),
        "count": max(1, int(body.get("count") or 1))}
    if not out["rule"]:
        raise EvalSignalError("rule is required")
    for k in ("pass_rate", "share_over_budget"):
        if isinstance(body.get(k), int | float):
            out[k] = float(body[k])
    return out


def _summary(body: Mapping, kind: str) -> dict:
    rates = body.get("rates") or {}
    if not isinstance(rates, Mapping):
        raise EvalSignalError("rates must be an object")
    return {"rates": {_text(k, 120): {"runs": int((v or {}).get("runs") or 0),
                                      "passing": float((v or {}).get("passing") or 0)}
                      for k, v in list(rates.items())[:100] if isinstance(v, Mapping)}}


def _verdict(body: Mapping, kind: str) -> dict:
    commit = str(body.get("commit") or "")
    if commit and not re.fullmatch(r"[0-9a-f]{7,40}", commit):
        raise EvalSignalError("commit must be a commit sha")
    fails = body.get("fails") or {}
    if not isinstance(fails, Mapping):
        raise EvalSignalError("fails must be an object")
    return {"suite": _text(body.get("suite"), 120), "commit": commit, "failed": int(body.get("failed") or 0),
            "tests": int(body.get("tests") or 0), "error": _text(body.get("error")),
            "fails": {_text(k, 120): [_text(x) for x in (v or [])[:5]] for k, v in list(fails.items())[:50]}}


def signal_of(product_id: str, b: dict) -> dict:
    """A violation or drift as the incident flow takes signals (ops/signals.py)."""
    detail = f"{b['count']} run(s)" + (f", task type {b['task_type']}" if b["task_type"] else "") + (
        f", tools {', '.join(b['tools'])}" if b["tools"] else "")
    return {
        "source": "agent-evals", "status": "firing", "product_id": product_id, "component": b["agent"],
        "env": b["environment"], "severity": b["severity"] or "sev3", "category": "agent-eval",
        "title": f"{b['agent']}: {b['rule']}", "detail": detail,
        "fingerprint": f"agent-evals:{b['agent']}:{b['kind']}:{b['rule']}:{b['task_type']}"[:300],
        "url": "", "at": _now(), "seen": _now(),
        "labels": {"kind": b["kind"], "rule": b["rule"], "task_type": b["task_type"],
                   "run_ids": ",".join(b["run_ids"][:20])},
    }


# --- the case inbox

def _key(product_id: str) -> str:
    return f"agent-evals:cases:{product_id}"


def case_id(agent: str, kind: str, rule: str, task_type: str) -> str:
    return hashlib.sha256(f"{agent}|{kind}|{rule}|{task_type}".encode()).hexdigest()[:12]


def record_case(cluster, product_id: str, b: dict, *, repo: str = "", source: str = "grader") -> dict:
    """One inbox entry per agent, rule and task type: repeats add their runs and count, and a
    dropped case that comes back opens again."""
    inbox = dict(cluster.get(_key(product_id)) or {})
    cid = case_id(b["agent"], b["kind"], b["rule"], b.get("task_type", ""))
    c = dict(inbox.get(cid) or {"id": cid, "agent": b["agent"], "kind": b["kind"], "rule": b["rule"],
                                "task_type": b.get("task_type", ""), "repo": repo, "first_seen": _now(),
                                "count": 0, "run_ids": [], "status": "open", "source": source})
    c["count"] += int(b.get("count") or 1)
    c["run_ids"] = (c["run_ids"] + list(b.get("run_ids") or []))[-20:]
    c["tools"] = sorted({*c.get("tools", []), *(b.get("tools") or [])})[:30]
    c["environment"] = b.get("environment", "production")
    c["last_seen"] = _now()
    c["repo"] = c.get("repo") or repo
    if c["status"] == "dropped":
        c["status"] = "open"
    inbox[cid] = c
    if len(inbox) > MAX_CASES:  # the oldest decided ones go first
        for old in sorted((k for k, v in inbox.items() if v["status"] != "open"),
                          key=lambda k: inbox[k].get("decided_at", ""))[: len(inbox) - MAX_CASES]:
            inbox.pop(old)
    cluster.put(_key(product_id), inbox)
    return c


def cases(cluster, product_id: str, status: str | None = None) -> list[dict]:
    got = list((cluster.get(_key(product_id)) or {}).values())
    return sorted((c for c in got if status in (None, c["status"])), key=lambda c: c.get("last_seen", ""),
                  reverse=True)


def draft_case(c: dict) -> dict:
    """The case line an accepted candidate becomes: a draft until a person writes its synthetic
    request, seed data and expectations (template-agent: drafts never run)."""
    safety = c["kind"] == "violation" or c["rule"].startswith(GUARDRAIL)
    tier = "must-pass" if safety else "quality"
    out: dict[str, Any] = {
        "id": f"prod-{c['id']}", "draft": True, "tier": tier, "source": "production",
        "task": {"type": c.get("task_type") or "", "text": "TODO: a synthetic request shaped like the runs below"},
        "review": "approve", "expect": {},
        "from": {"rule": c["rule"], "kind": c["kind"], "runs": c["run_ids"][-5:], "tools": c.get("tools", [])},
    }
    if tier == "quality":
        out["task_type"] = c.get("task_type") or ""
    return out


def deciders(lane, c: dict) -> list[str]:
    """Who decides a case: the eval plan's approvers (G4) for quality; a safety case (a broken
    must-pass rule, a guardrail trip) goes to the product's security approvers, as the red-team set."""
    from ..gate_decisions import lane_approvers

    if c["kind"] == "violation" or c["rule"].startswith(GUARDRAIL):
        return list(lane.approvers.get("security") or lane.approvers.get("g5") or [])
    return lane_approvers(lane, "g4")


def decide(services, cluster, product_id: str, cid: str, decision: str, person: str, reason: str = "") -> dict:
    """A person accepts a candidate (a pull request with its draft case) or drops it."""
    inbox = dict(cluster.get(_key(product_id)) or {})
    c = inbox.get(cid)
    if c is None:
        raise KeyError(cid)
    if decision not in ("accept", "drop"):
        raise EvalSignalError("decide accept or drop")
    if c["status"] != "open":
        raise EvalSignalError(f"this case is already {c['status']}")
    if not person:
        raise EvalSignalError("a person decides")
    c = {**c, "decided_by": person, "decided_at": _now(), "reason": _text(reason)}
    if decision == "drop":
        c["status"] = "dropped"
    else:
        if not c.get("repo"):
            raise EvalSignalError("this case's agent repo is unknown")
        from .observability import open_pr

        path = "evals/cases.jsonl"
        try:
            current = services.github.get_file(repo=c["repo"], path=path, ref="") or ""
        except Exception:  # noqa: BLE001 - a repo without cases yet gets its first
            current = ""
        line = json.dumps(draft_case(c), sort_keys=True)
        text = current + ("" if not current or current.endswith("\n") else "\n") + line + "\n"
        pr = open_pr(services, c["repo"], {path: text}, branch=f"valxel/eval-case-{cid}",
                     title=f"Eval case from production: {c['rule'][:60]}", labels=["valxel", "evals"],
                     body=(f"Accepted by {person} from the eval case inbox: {c['kind']} `{c['rule']}` on "
                           f"{c['agent']}, {c['count']} run(s) in {c['environment']}"
                           f"{', task type ' + c['task_type'] if c['task_type'] else ''}.\n\n"
                           "The case is a draft and runs nowhere yet. Write a synthetic request shaped like the "
                           "runs (open their traces from the product's Support page, never copy their data), "
                           "the case's `world` for the test tenant and its expectations; remove `draft`; then "
                           "record it (`python -m evals.run --live --record --case <id>`).\n\n"
                           f"Runs: {', '.join(c['run_ids'][-5:]) or 'none kept'}"))
        c = {**c, "status": "accepted", "pr": pr["url"]}
    inbox[cid] = c
    cluster.put(_key(product_id), inbox)
    return c


def propose_from_incident(cluster, product_id: str, incident_id: str, signals: list[dict],
                          repo_of) -> list[dict]:
    """A closed incident that an agent's grader raised proposes its rule as a case. `repo_of(agent)`:
    the agent's repo (the caller resolves it, ops/signals.py)."""
    out = []
    for s in signals or []:
        if s.get("source") != "agent-evals":
            continue
        labels = s.get("labels") or {}
        agent = str(s.get("component", "")).rsplit("/", 1)[-1]
        b = {"kind": labels.get("kind") or "violation", "agent": agent,
             "rule": labels.get("rule") or s.get("title", ""), "task_type": labels.get("task_type", ""),
             "run_ids": [r for r in str(labels.get("run_ids") or "").split(",") if r],
             "environment": s.get("env", "production"), "count": 1}
        out.append(record_case(cluster, product_id, b, repo=repo_of(agent), source=f"postmortem {incident_id}"))
    return out


# --- verdicts and summaries

def _verdict_key(repo: str, env: str, commit: str) -> str:
    return f"agent-evals:verdict:{repo}:{env}:{commit}"


def record_verdict(cluster, product_id: str, b: dict, repo: str) -> None:
    if b["commit"] and repo:
        cluster.put(_verdict_key(repo, b["environment"], b["commit"]), {**b, "product_id": product_id, "at": _now()})


def record_summary(cluster, product_id: str, b: dict, repo: str = "") -> None:
    if repo:  # which repo each agent is, for the monthly review
        agents = dict(cluster.get(f"agent-evals:agents:{product_id}") or {})
        if agents.get(b["agent"]) != repo:
            cluster.put(f"agent-evals:agents:{product_id}", {**agents, b["agent"]: repo})
    key = f"agent-evals:summaries:{product_id}:{b['agent']}:{b['environment']}"
    got = list(cluster.get(key) or [])
    cluster.put(key, [*got, {"at": _now(), "rates": b["rates"]}][-MAX_SUMMARIES:])


def summaries(cluster, product_id: str, agent: str, env: str = "production") -> list[dict]:
    return list(cluster.get(f"agent-evals:summaries:{product_id}:{agent}:{env}") or [])


class AgentEvalVerdicts:
    """The driver's verdict on the deployed release, as the agent's grader sent it (`verdict`):
    `evals-staging` before G6. Missing until the grader has run the suite on this commit."""

    def __init__(self, services) -> None:
        self.services = services

    def collect(self, suite, spec, targets, stage):
        cluster = getattr(self.services, "cluster", None)
        out = []
        for t in targets:
            got = cluster.get(_verdict_key(t["repo"], t.get("env") or stage, t.get("sha") or "")) if cluster else None
            if not got:
                out.append(SuiteResult(suite=suite, kind=spec["kind"], stage=stage, state="pending", repo=t["repo"],
                                       message="waiting for the eval grader's verdict on this release"))
                continue
            bad = got["failed"] != 0 or bool(got.get("error"))
            msg = got.get("error") or "; ".join(f"{k}: {v[0]}" for k, v in (got.get("fails") or {}).items() if v)
            out.append(SuiteResult(suite=suite, kind=spec["kind"], stage=stage, repo=t["repo"],
                                   state="failed" if bad else "passed",
                                   message=(msg or f"{got['tests']} passed")[:500],
                                   details={"suite": got.get("suite", ""), "tests": got.get("tests", 0),
                                            "failed": got.get("failed", 0)}))
        return out


# --- the heartbeat: a grader the tool has heard from that goes quiet

SILENT_HOURS = 36  # it sends a summary at least daily


def touch(cluster, product_id: str, agent: str, env: str, *, at: datetime | None = None) -> dict | None:
    """The grader spoke. If it had been reported silent, the signal that clears it."""
    key = f"agent-evals:seen:{product_id}"
    seen = dict(cluster.get(key) or {})
    k = f"{agent}|{env}"
    was = seen.get(k) or {}
    seen[k] = {"at": (at or datetime.now(UTC)).isoformat()}
    cluster.put(key, seen)
    return _silent_signal(product_id, agent, env, "resolved") if was.get("silent") else None


def silent(cluster, product_id: str, *, at: datetime | None = None) -> list[dict]:
    """Graders heard from before that have sent nothing for SILENT_HOURS: one signal each, while
    they stay quiet (the incident flow joins repeats; outside production, the health record)."""
    at = at or datetime.now(UTC)
    key = f"agent-evals:seen:{product_id}"
    seen = dict(cluster.get(key) or {})
    out = []
    for k, v in seen.items():
        if (at - datetime.fromisoformat(v["at"])).total_seconds() > SILENT_HOURS * 3600:
            agent, env = k.split("|", 1)
            out.append(_silent_signal(product_id, agent, env, "firing"))
            seen[k] = {**v, "silent": True}
    if out:
        cluster.put(key, seen)
    return out


def _silent_signal(product_id: str, agent: str, env: str, status: str) -> dict:
    return {"source": "agent-evals", "status": status, "product_id": product_id, "component": agent, "env": env,
            "severity": "sev3", "category": "agent-eval", "title": f"{agent}: the eval grader has gone quiet",
            "detail": f"No summary, verdict or finding from {agent}'s grader in {env} for {SILENT_HOURS} hours: its "
                      "runs aren't being checked. Look at the grader's pod and its alerts.",
            "fingerprint": f"agent-evals:{agent}:silent:{env}", "url": "", "at": _now(), "seen": _now(),
            "labels": {"kind": "silent"}}


# --- the monthly review

def review(plan: dict, history: list[dict], *, margin: float = 0.05, min_runs: int = 100) -> dict:
    """Production's month against an agent's eval plan: thresholds it clearly beats (raise them)
    and those it misses (a person's call). Rates come from the grader's daily summaries."""
    raise_, miss = {}, []
    for t in plan.get("task_types") or []:
        keys = [f"quality {r}" for r in t.get("runs") or []]  # the run types it covers
        rows = [d["rates"].get(k, {}) for d in history for k in keys]
        runs = sum(int(r.get("runs", 0)) for r in rows)
        passed = sum(int(r.get("runs", 0)) * float(r.get("passing", 0)) for r in rows)
        if runs < min_runs:
            continue
        p, z = passed / runs, 1.96
        lower = (p + z * z / (2 * runs) - z * math.sqrt(p * (1 - p) / runs + z * z / (4 * runs * runs))) / (
            1 + z * z / runs)
        if lower >= float(t["threshold"]) + margin:
            raise_[t["id"]] = math.floor(lower * 100) / 100
        elif p < float(t["threshold"]):
            miss.append({"task_type": t["id"], "rate": round(p, 3), "threshold": t["threshold"], "runs": runs})
    return {"raise": raise_, "miss": miss}


def monthly(services, cluster, errors, *, at: datetime | None = None) -> list[dict]:
    """Once a month per product: each agent's production month against its eval plan. Thresholds it
    clearly beats are raised in one pull request to runtime/evals.yaml; misses go to the inbox."""
    from ..governance.prs import governance_pr
    from .evals import dump_product

    at = at or datetime.now(UTC)
    month, made = at.strftime("%Y-%m"), []
    for pid in list(services.settings.registry):
        key = f"agent-evals:review:{pid}"
        if (cluster.get(key) or {}).get("month") == month:
            continue
        try:
            product = (getattr(services.snapshot(pid), "evals", None) or {})
            agents = product.get("agents") or {}
            raised, missed, lines = {}, [], []
            for agent, repo in (cluster.get(f"agent-evals:agents:{pid}") or {}).items():
                plan = agents.get(repo)
                if not plan:
                    continue
                history = [d for d in summaries(cluster, pid, agent) if d["at"][:7] < month][-31:]
                got = review(plan, history)
                if got["raise"]:
                    raised[repo] = {**plan, "task_types": [
                        {**t, "threshold": got["raise"].get(t["id"], t["threshold"])} for t in plan["task_types"]]}
                    lines += [f"- {repo} {tid}: {old} -> {got['raise'][tid]}" for tid, old in
                              ((t["id"], t["threshold"]) for t in plan["task_types"]) if tid in got["raise"]]
                for m in got["miss"]:
                    missed.append(record_case(cluster, pid, {
                        "kind": "drift", "agent": agent, "task_type": m["task_type"], "environment": "production",
                        "rule": f"quality {m['task_type']} at {m['rate']:.2f} under its threshold {m['threshold']}",
                        "run_ids": [], "count": m["runs"]}, repo=repo, source=f"monthly review {month}"))
            pr = ""
            if raised:
                pr = governance_pr(services, pid, branch=f"valxel/eval-thresholds-{month}",
                                   files={"runtime/evals.yaml": dump_product({"agents": {**agents, **raised}})},
                                   title=f"Eval thresholds production beats ({month})", labels=["valxel", "evals"],
                                   body=("The monthly eval review (ADR 0017): over the last month in production "
                                         "these task types' lower 95% bound beat their threshold by 0.05 or more, "
                                         "so the threshold rises to it. Merging is the eval plan approvers' call.\n\n"
                                         + "\n".join(lines)))["url"]
            cluster.put(key, {"month": month, "at": at.isoformat(), "pr": pr, "missed": len(missed)})
            made.append({"product_id": pid, "pr": pr, "raised": sorted(raised), "missed": [c["id"] for c in missed]})
        except Exception as exc:  # noqa: BLE001 - one product's review never stops the others'
            errors[f"agent-evals:{pid}"] = f"{type(exc).__name__}: {exc}"
    return made
