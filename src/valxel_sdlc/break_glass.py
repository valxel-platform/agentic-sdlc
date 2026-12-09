"""Break-glass: merging one pull request past a rule that blocks it, with two people's say-so.

For when a merge has to happen and a required check can't pass (its runner is down, a check is
broken, an outage needs a fix in now), instead of a standing admin bypass:

    ask(engine, repo, number, requester, reason)   a person asks, for one pull request, saying why
    approve(engine, request_id, approver)          a second person approves: the product's security
                                                   approvers (or G5's), not the asker, not the author
    run(engine, github, request_id)                the provisioning side merges it

The merge is the provisioning side's (security S4): it reads the request back, checks it again
(two different people, approved within the hour, the repo still managed, the pull request still on
the commit they saw), adds the tool's own GitHub App to the repo's ruleset as a pull-request bypass
only if it isn't one already, merges that commit, and puts the ruleset back as the standards say
it should be, whatever happened. Nobody's account gains a bypass and nothing stays changed.

Every step is an audit record (`break_glass.asked`, `.approved`, `.merged` or `.refused`), the
merge is written before it happens (CLAUDE.md rule 7), and the product's people get a sev2
security signal naming both people and the reason. Requests live in the shared notes, so the API
and the provisioning worker read the same one.

This covers repos that belong to a registered product (lane, governance and security repos). The
tool's own repos keep GitHub's own fallback, a named break-glass team on the ruleset, until there
are two maintainers to approve each other.
"""

from __future__ import annotations

import logging
import os
import uuid
from datetime import UTC, datetime, timedelta

log = logging.getLogger(__name__)

AGENT = "valxel-break-glass"
APPROVAL_TTL = timedelta(hours=1)  # an approval is for now, not for later
ASK_TTL = timedelta(hours=24)  # an unanswered request lapses
INDEX = "break_glass:index"


class BreakGlassError(ValueError):
    pass


def _now() -> datetime:
    return datetime.now(UTC)


def _key(request_id: str) -> str:
    return f"break_glass:{request_id}"


def _cluster(engine):
    cluster = getattr(engine, "cluster", None) or getattr(engine.services, "cluster", None)
    if cluster is None:
        raise BreakGlassError("break-glass needs the shared notes (a cluster store)")
    return cluster


def get(engine, request_id: str) -> dict | None:
    return _cluster(engine).get(_key(request_id))


def _save(engine, rec: dict) -> dict:
    cluster = _cluster(engine)
    cluster.put(_key(rec["id"]), rec)
    ids = list(cluster.get(INDEX) or [])
    if rec["id"] not in ids:
        cluster.put(INDEX, [*ids, rec["id"]][-500:])
    return rec


def listing(engine, product_id: str) -> list[dict]:
    out = [get(engine, i) for i in reversed(list(_cluster(engine).get(INDEX) or []))]
    return [r for r in out if r and r["product_id"] == product_id]


def _target(engine, repo: str):
    from .standards_upkeep import target_for

    t = target_for(engine.services, repo)
    if t is None or t.product not in engine.services.settings.registry:
        raise BreakGlassError(f"{repo} isn't a managed repo of a registered product")
    return t


def approvers(engine, product_id: str) -> list[str]:
    lane = engine.services.snapshot(product_id).product
    return list(lane.approvers.get("security") or lane.approvers.get("g5") or [])


def _audit(engine, action: str, rec: dict, actor: str, *, outcome: str = "success", reason: str = "") -> None:
    engine.services.audit.record(
        f"break_glass.{action}", actor=actor, actor_type="service" if actor == AGENT else "user",
        resource=("pull_request", [f"{rec['repo']}#{rec['number']}", rec["id"]]), outcome=outcome,
        product=rec["product_id"], reason=(reason or rec["reason"])[:300],
        details={"sha": rec["sha"], "requested_by": rec["requested_by"], "approved_by": rec.get("approved_by")})


def ask(engine, repo: str, number: int, *, requester: str, reason: str) -> dict:
    t = _target(engine, repo)
    if len(reason.strip()) < 10:
        raise BreakGlassError("Say why this pull request has to merge past its rules")
    pr = engine.services.github.pull_request(repo=repo, number=int(number))
    if not pr or pr.get("state") != "open" or pr.get("merged"):
        raise BreakGlassError(f"{repo}#{number} isn't an open pull request")
    if pr.get("fork"):
        raise BreakGlassError("A pull request from a fork can't break glass")
    rec = {"id": uuid.uuid4().hex[:12], "repo": repo, "number": int(number), "product_id": t.product,
           "sha": pr["head_sha"], "author": pr.get("author", ""), "title": pr.get("title", "")[:200],
           "reason": reason.strip()[:1000], "requested_by": requester, "requested_at": _now().isoformat(),
           "status": "asked", "approved_by": None, "approved_at": None, "result": None}
    _audit(engine, "asked", rec, requester)
    return _save(engine, rec)


def approve(engine, request_id: str, *, approver: str) -> dict:
    """The second person (checked as an approver by the API). Separation of duties: not the asker,
    not the pull request's author."""
    rec = get(engine, request_id)
    if rec is None:
        raise KeyError(request_id)
    if rec["status"] != "asked":
        raise BreakGlassError(f"This request is {rec['status']}")
    if _now() - datetime.fromisoformat(rec["requested_at"]) > ASK_TTL:
        rec["status"] = "lapsed"
        _save(engine, rec)
        raise BreakGlassError("This request is over a day old; ask again")
    if approver.lower() in (rec["requested_by"].lower(), (rec["author"] or "").lower()):
        raise BreakGlassError("Someone other than the asker and the pull request's author approves it")
    rec.update(status="approved", approved_by=approver, approved_at=_now().isoformat())
    _audit(engine, "approved", rec, approver)
    _save(engine, rec)
    from . import provision_queue as pq

    if pq.split():
        engine.services.provision_queue.submit(kind="break_glass", key=f"break_glass:{rec['id']}",
                                               payload={"repo": rec["repo"], "request_id": rec["id"]})
        return rec
    return run(engine, engine.services.github, rec["id"])


def _why_not(engine, github, rec: dict | None) -> str:
    if rec is None:
        return "no such request"
    approved = rec["status"] == "approved" and rec.get("approved_by")
    problems = [
        "" if approved else f"the request is {rec['status']}, not approved",
        "one person asked and approved"
        if approved and rec["approved_by"].lower() == rec["requested_by"].lower() else "",
        "the approval is over an hour old; approve again"
        if approved and _now() - datetime.fromisoformat(rec["approved_at"]) > APPROVAL_TTL else "",
    ]
    if any(problems):
        return next(p for p in problems if p)
    try:
        _target(engine, rec["repo"])
    except BreakGlassError as exc:
        return str(exc)
    pr = github.pull_request(repo=rec["repo"], number=rec["number"]) or {}
    if pr.get("state") != "open" or pr.get("merged"):
        return "the pull request isn't open"
    return "" if pr.get("head_sha") == rec["sha"] else (
        f"the pull request moved on from {rec['sha'][:7]}, the commit both people saw")


def _app_id() -> int:
    from .provision_queue import split

    name = "VALXEL_GITHUB_PROVISIONER_APP_ID" if split() else "VALXEL_GITHUB_APP_ID"
    return int(os.environ.get(name) or 0)


def run(engine, github, request_id: str) -> dict:
    """The provisioning side: check again, merge that commit with the tool's App able to bypass for
    the moment, and put the ruleset back."""
    from . import repo_standards as rs

    rec = get(engine, request_id)
    why = _why_not(engine, github, rec)
    if why:
        if rec is not None:
            rec.update(status="refused", result=why)
            _audit(engine, "refused", rec, AGENT, outcome="denied", reason=why)
            _save(engine, rec)
        return {**(rec or {}), "status": "refused", "result": why}
    if rec is None:  # (_why_not said so already)
        return {"status": "refused", "result": "no such request"}
    t = _target(engine, rec["repo"])
    _audit(engine, "merged", rec, AGENT)  # before the merge: one that can't be recorded doesn't happen
    spec = dict(t.plan["ruleset"])
    app = _app_id()
    already = app and str(spec.get("bypass_app_id") or "") == str(app)
    try:
        if app and not already:
            github.upsert_ruleset(repo=t.repo, branch=t.plan["default_branch"],
                                  spec={**spec, "extra_bypass_app_ids": [app]})
        github.merge(repo=t.repo, number=rec["number"], actor=AGENT, sha=rec["sha"])
        rec.update(status="merged", result=f"merged {rec['sha'][:7]}")
    except Exception as exc:  # noqa: BLE001 - recorded, and the ruleset still goes back
        rec.update(status="failed", result=f"{type(exc).__name__}: {exc}"[:500])
        _audit(engine, "failed", rec, AGENT, outcome="failure", reason=rec["result"])
    finally:
        if app and not already:  # back to what the standards say, whatever happened
            try:
                state = github.repo_state(repo=t.repo) or {"available": {}}
                github.upsert_ruleset(repo=t.repo, branch=t.plan["default_branch"],
                                      spec=rs.desired_ruleset(t.plan, state))
            except Exception as exc:  # noqa: BLE001 - the daily sweep puts it back too
                log.error("break-glass: couldn't put %s's ruleset back: %s", t.repo, exc)
    _save(engine, rec)
    engine.ingest([_signal(rec)], background=True)
    return rec


def _signal(rec: dict) -> dict:
    merged = rec["status"] == "merged"
    return {"source": "github-security", "category": "security", "status": "firing", "product_id": rec["product_id"],
            "component": "", "env": "production", "severity": "sev2",
            "title": (f"Break-glass merge: {rec['repo']}#{rec['number']}" if merged
                      else f"Break-glass merge failed: {rec['repo']}#{rec['number']}")[:200],
            "detail": (f"{rec['repo']}#{rec['number']} ({rec['title']}) merged past its rules at {rec['sha'][:7]}. "
                       f"Asked by {rec['requested_by']}, approved by {rec['approved_by']}: {rec['reason']}\n"
                       f"Result: {rec['result']}. Check what the skipped checks would have caught.")[:4000],
            "fingerprint": f"break-glass:{rec['id']}", "url": f"https://github.com/{rec['repo']}/pull/{rec['number']}",
            "at": _now().isoformat(), "no_correlate": True,
            "labels": {"repo": rec["repo"], "kind": "break-glass"}}
