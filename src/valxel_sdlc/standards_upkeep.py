"""Keep every managed repo on the standards without anyone running `valxel repos apply`.

    sweep(engine)            daily, on the watcher: asks for every managed repo to be reconciled
    on_event(engine, ...)    GitHub says a repo's rules or settings changed: reconcile that repo now
    reconcile_repo(...)      the provisioning side: the plan from config/repos.yaml, applied with
                             `repo_standards.reconcile`; every fix raises an alert and is recorded
    managed_prs(engine)      every 15 minutes: pull requests that bring the platform's managed files
                             back (opened by a reconcile) are checked against the platform's copy;
                             one that matches exactly gets valxel/gates and is merged, without a person
    merge_managed(...)       the provisioning side's merge, after checking the pull request again

Who does what (security S4). The API process holds the Delivery App: it can read repos, post
statuses and comment, but can't change rules or settings, or merge a change to a workflow file
(GitHub wants the `workflows` permission for that). The provisioning worker holds the Provisioning
App, which can. So the API asks, naming only the repo (and, to merge, the pull request and the
commit it checked), and the worker works out the rest from the standards before it acts: a
compromised API can at most ask for the standard to be put back. With VALXEL_PROVISIONING other
than queue (a laptop, a small install) one process does both.

What's fixed and how (repo_standards): settings, security features, rulesets, team access, topics
and custom properties directly; the managed workflow files by pull request; visibility, a missing
repo and paid features are reported for a person and never changed.

Merging the managed-files pull requests without a person. Their content is decided upstream: the
platform's copy of each file, which changed through a reviewed pull request in agentic-sdlc and
reached this tool with a release. So the check here is exact, not a judgment: the pull request was
opened by the tool's GitHub App from a `valxel/managed-files-` branch in the repo itself, it adds or
changes only the paths the standards manage there, and every file at the checked commit is byte
for byte the platform's copy. The merge is bound to that commit, so a later push can't ride along.
A workspace can turn it off (`upkeep.managed_files.auto_merge: false` in its governance), and
VALXEL_MANAGED_FILES_AUTO_MERGE=off pauses it everywhere; those pull requests then wait for a person.
Every merge is an audit record naming the commit, the files and the tool version they came from.
"""

from __future__ import annotations

import logging
import os
from datetime import UTC, datetime, timedelta

from . import repo_standards as rs

log = logging.getLogger(__name__)

BRANCH = "valxel/managed-files-"  # repo_standards.reconcile's branch for the managed files
AGENT = "valxel-standards"  # who the tool acts as
NOTE = "standards:off"  # cluster note: repos with an open signal
SECURITY_AREAS = {"ruleset", "tags", "teams", "security", "visibility", "repo"}
_posted: set[tuple[str, str, str]] = set()  # (repo, sha, state) of valxel/gates this process posted


def _now() -> datetime:
    return datetime.now(UTC)


def _queued() -> bool:
    from .provision_queue import split

    return split()


def target_for(services, repo: str):
    """The managed repo's target (kind, product, plan from the standards), or None."""
    from .repo_policy import targets

    found = [t for t in targets(services, [repo]) if t.repo == repo]
    return found[0] if found else None


# ------------------------------------------------------------------ reconciling


def request(engine, repo: str, *, trigger: str, key: str) -> dict:
    """Ask for `repo` to be put back on the standards: a request on the provisioning queue, or the
    fix itself when this process provisions. `key` makes asking twice for the same reason one ask."""
    services = engine.services
    if _queued():
        return services.provision_queue.submit(kind="reconcile", key=f"reconcile:{repo}:{key}",
                                               payload={"repo": repo, "trigger": trigger})
    t = target_for(services, repo)
    if t is None:
        return {"status": "refused", "why": f"{repo} isn't a managed repo"}
    rep = reconcile_repo(engine, services.github, t, trigger=trigger)
    return {"status": "done", "result": rep.as_dict()}


def sweep(engine) -> list[str]:
    """Daily: every managed repo, so a change no event announced is caught within a day. Returns the
    repos asked for."""
    from .repo_policy import targets

    day = _now().date().isoformat()
    asked = []
    for t in targets(engine.services):
        try:
            request(engine, t.repo, trigger="daily", key=day)
            asked.append(t.repo)
        except Exception as exc:  # noqa: BLE001 - one repo's problem doesn't stop the others
            log.warning("standards sweep: %s: %s", t.repo, exc)
    return asked


EVENTS = ("repository_ruleset", "branch_protection_rule", "repository")


def on_event(engine, kind: str, event: dict) -> dict | None:
    """A GitHub event saying a repo's rules or settings changed. Only a trigger: the fix is worked out
    from the standards, so a forged event can do no more than ask for a check."""
    if kind not in EVENTS:
        return None
    repo = (event.get("repository") or {}).get("full_name", "")
    if not repo or target_for(engine.services, repo) is None:
        return None
    minute = _now().strftime("%Y-%m-%dT%H:%M")  # a burst of edits is one check
    return request(engine, repo, trigger=f"{kind}.{event.get('action', '')}".rstrip("."), key=minute)


def reconcile_repo(engine, github, t, *, trigger: str) -> rs.Report:
    """The provisioning side: apply the standards to one repo, then alert and record what changed."""
    rep = rs.reconcile(github, t, apply=True)
    record(engine, t, rep, trigger=trigger)
    return rep


def _cluster(engine):
    return getattr(engine, "cluster", None) or getattr(engine.services, "cluster", None)


def record(engine, t, rep: rs.Report, *, trigger: str) -> None:
    """A fix is an audit record and an alert to the repo's product (someone with admin rights
    changed it, or GitHub reset it); drift left for a person is an alert too; a repo back on the
    standards resolves its alert."""
    services = engine.services
    left = [d for d in rep.drift if d.fix in ("apply", "manual")]
    if rep.applied or rep.errors:
        try:
            services.audit.record(
                "repo.standards_restored", actor=AGENT, actor_type="service", resource=("repo", [t.repo]),
                outcome="failure" if rep.errors else "success",
                product="" if t.product == "platform" else t.product, reason=trigger[:300],
                details={"kind": t.kind, "applied": rep.applied, "left": len(left), "errors": len(rep.errors)})
        except Exception as exc:  # noqa: BLE001 - the fix happened; say so loudly
            log.error("standards: %s: fixed %s but couldn't record it: %s", t.repo, rep.applied, exc)
    if rep.applied:
        log.warning("standards: %s: restored %s (%s)", t.repo, ", ".join(rep.applied), trigger)
    cluster = _cluster(engine)
    before = set((cluster.get(NOTE) if cluster is not None else None) or [])
    product = t.product if t.product in services.settings.registry else ""
    status = "firing" if (rep.applied or left or rep.errors or not rep.exists) else "resolved"
    if status == "resolved" and t.repo not in before:
        return
    if cluster is not None:
        cluster.put(NOTE, sorted((before | {t.repo}) if status == "firing" else (before - {t.repo})))
    if not product:  # the platform's own repos: no product to alert, the log and audit trail have it
        if status == "firing":
            log.warning("standards: %s off the standards: %s", t.repo, "; ".join(d.line() for d in left))
        return
    engine.ingest([signal(t, rep, status, trigger, left)], background=True)


def signal(t, rep: rs.Report, status: str, trigger: str, left: list) -> dict:
    """An ops signal (the shape ops.signals takes), handed to the engine: delivery doesn't import ops."""
    areas = set(rep.applied) | {d.area for d in left}
    if status == "resolved":
        title, detail = f"{t.repo} is on the standards again", "Nothing differs from config/repos.yaml."
    elif rep.applied:
        title = f"{t.repo}: standards restored ({', '.join(rep.applied)})"
        detail = (f"{t.repo} had drifted from the standards ({trigger}); the tool put back: "
                  f"{', '.join(rep.applied)}. Someone with admin rights, or GitHub, changed it: check the "
                  f"repo's audit log (https://github.com/{t.repo}/settings/audit-log) for who.")
    else:
        title = f"{t.repo}: off the standards, needs a person"
        detail = "The tool can't fix these by itself:"
    if left and status == "firing":
        detail += "\n" + "\n".join(f"- {d.line()}" for d in left)
    if rep.errors:
        detail += "\nErrors:\n" + "\n".join(f"- {e}" for e in rep.errors)
    return {"source": "github-security", "category": "security", "status": status, "product_id": t.product,
            "component": "", "env": "production", "severity": "sev2" if areas & SECURITY_AREAS else "sev3",
            "title": title[:200], "detail": detail[:4000], "fingerprint": f"standards:{t.repo}",
            "url": f"https://github.com/{t.repo}/settings", "at": _now().isoformat(), "no_correlate": True,
            "labels": {"repo": t.repo, "kind": "standards"}}


# ------------------------------------------------------------------ the managed-files pull requests


def _bots() -> set[str]:
    """The tool's GitHub App logins that open these pull requests."""
    names = ("VALXEL_GITHUB_PROVISIONER_APP_SLUG", "VALXEL_GITHUB_APP_SLUG")
    return {f"{os.environ[n]}[bot]" for n in names if os.environ.get(n)}


def verify(github, t, pr: dict) -> str:
    """Why this pull request isn't exactly the platform's managed files for this repo, or ""."""
    bots = _bots()
    who = [f"its branch isn't {BRANCH}*" if not str(pr.get("branch", "")).startswith(BRANCH) else "",
           "it comes from a fork" if pr.get("fork") else "",
           f"it was opened by {pr.get('author')!r}, not the tool's GitHub App"
           if bots and pr.get("author") not in bots else ""]
    if any(who):
        return next(w for w in who if w)
    files = github.pr_files(repo=t.repo, number=pr["number"]) or []
    return _files_problem(github, t, files, pr["head_sha"]) if files else "GitHub lists no files for it"


def _files_problem(github, t, files: list[dict], sha: str) -> str:
    managed = dict(t.plan.get("managed_files") or {})
    for f in files:
        path = f["path"]
        if path not in managed:
            return f"it changes {path}, which the standards don't manage here"
        if f.get("status") not in ("added", "modified"):
            return f"it {f.get('status')} {path}"
        want = rs.managed_content(github, managed[path])
        if want is None or github.get_file(repo=t.repo, path=path, ref=sha) != want:
            return f"{path} isn't the platform's copy"
    return ""


def _green(github, repo: str, pr: dict) -> bool:
    """Every check on the commit passed, and every check the base branch requires reported success.
    valxel/gates is ours to post, so it's never waited on."""
    seen = {c.get("name"): c.get("state") for c in github.checks(repo=repo, sha=pr["head_sha"]).get("checks", [])
            if not str(c.get("name", "")).startswith("valxel/")}
    if not seen or any(s != "success" for s in seen.values()):
        return False
    required = github.required_checks(repo=repo, branch=pr.get("base") or "main") or []
    return all(seen.get(c) == "success" for c in required if not c.startswith("valxel/"))


def auto_merge_on(services, t) -> bool:
    if (os.environ.get("VALXEL_MANAGED_FILES_AUTO_MERGE", "on") or "on").lower() in ("off", "false", "0", "no"):
        return False
    if t.product in services.settings.registry:
        try:
            pol = getattr(services.snapshot(t.product).product, "upkeep", None) or {}
        except Exception:  # noqa: BLE001 - unreadable governance: leave it to a person
            return False
        return bool((pol.get("managed_files") or {}).get("auto_merge", True))
    # The platform's own repos follow the platform's policy (quality.yaml `upkeep:`).
    q = getattr(getattr(services.settings, "quality", None), "upkeep", None) or {}
    return bool((q.get("managed_files") or {}).get("auto_merge", True))


def _status(github, t, sha: str, state: str, description: str) -> None:
    context = t.plan["ruleset"].get("gates_check")
    if not context or (t.repo, sha, state) in _posted:
        return
    github.set_status(repo=t.repo, sha=sha, context=context, state=state, description=description[:140])
    _posted.add((t.repo, sha, state))


def managed_prs(engine) -> list[str]:
    """Every managed repo's open managed-files pull requests. Returns those asked to merge."""
    from .repo_policy import targets

    services = engine.services
    gh = services.github
    asked = []
    for t in targets(services):
        if t.kind == "lane" and t.product not in services.settings.registry:
            continue
        try:
            prs = [p for p in gh.open_pull_requests(repo=t.repo) or [] if str(p.get("branch", "")).startswith(BRANCH)]
        except Exception as exc:  # noqa: BLE001
            log.warning("managed files: %s: %s", t.repo, exc)
            continue
        for brief in prs:
            try:
                pr = {**brief, **(gh.pull_request(repo=t.repo, number=brief["number"]) or {})}
                pr["base"] = brief.get("base") or "main"
                why = verify(gh, t, pr)
                if why:
                    _status(gh, t, pr["head_sha"], "failure", f"Not the platform's managed files: {why}")
                    continue
                if not auto_merge_on(services, t):
                    continue
                if not _green(gh, t.repo, pr):
                    _status(gh, t, pr["head_sha"], "pending", "The platform's managed files: waiting for CI")
                    continue
                _status(gh, t, pr["head_sha"], "success", "The platform's managed files, exactly: merged by the tool")
                if _queued():
                    services.provision_queue.submit(
                        kind="merge_managed", key=f"merge_managed:{t.repo}#{pr['number']}:{pr['head_sha']}",
                        payload={"repo": t.repo, "number": pr["number"], "sha": pr["head_sha"]})
                else:
                    merge_managed(engine, gh, t, number=pr["number"], sha=pr["head_sha"])
                asked.append(f"{t.repo}#{pr['number']}")
            except Exception as exc:  # noqa: BLE001
                log.warning("managed files: %s#%s: %s", t.repo, brief.get("number"), exc)
    return asked


def merge_managed(engine, github, t, *, number: int, sha: str) -> str:
    """The provisioning side: check the pull request again, then merge exactly that commit. Returns
    why it refused, or ""."""
    pr = github.pull_request(repo=t.repo, number=number)
    if not pr or pr.get("state") != "open" or pr.get("merged"):
        return f"{t.repo}#{number} isn't open"
    if pr.get("head_sha") != sha:
        return f"{t.repo}#{number} moved on from {sha[:7]} since it was checked"
    why = verify(github, t, pr)
    if why:
        return why
    files = [f["path"] for f in github.pr_files(repo=t.repo, number=number) or []]
    from . import __version__

    # Recorded before the merge: a merge that can't be recorded doesn't happen (CLAUDE.md rule 7).
    engine.services.audit.record(
        "repo.managed_files_merged", actor=AGENT, actor_type="service", resource=("repo", [t.repo]),
        product="" if t.product == "platform" else t.product,
        reason="the platform's managed files, byte for byte",
        details={"pull_request": number, "sha": sha, "files": files, "tool_version": __version__})
    github.merge(repo=t.repo, number=number, actor=AGENT, sha=sha)
    log.info("standards: merged %s#%s (%s)", t.repo, number, ", ".join(files))
    _log_merge(engine, t, number=number, sha=sha, files=files, version=__version__)
    return ""


def _month(at: datetime | None = None) -> str:
    return (at or _now()).strftime("%Y-%m")


def _log_merge(engine, t, **merge) -> None:
    """The month's automatic merges, for the report someone signs off (merges_report)."""
    cluster = _cluster(engine)
    if cluster is None:
        return
    key = f"standards:merged:{_month()}"
    rows = list(cluster.get(key) or [])
    rows.append({"repo": t.repo, "product_id": t.product, "at": _now().isoformat(), **merge})
    cluster.put(key, rows[-5000:])


def merges_report(engine, product_id: str, month: str = "") -> dict:
    """A month's automatic merges of the managed files for one product (or "platform"), and who
    signed off on them. Default: last month."""
    month = month or _month(_now().replace(day=1) - timedelta(days=1))
    cluster = _cluster(engine)
    rows = [r for r in (cluster.get(f"standards:merged:{month}") if cluster is not None else None) or []
            if r.get("product_id") == product_id]
    signed = (cluster.get(f"standards:signed:{month}:{product_id}") if cluster is not None else None) or None
    return {"product_id": product_id, "month": month, "merges": rows, "signed_off": signed}


def sign_off(engine, product_id: str, month: str, *, by: str, note: str = "") -> dict:
    """A person has looked at the month's automatic merges. Recorded, and shown on the report."""
    rep = merges_report(engine, product_id, month)
    if rep["signed_off"]:
        raise ValueError(f"{month} was signed off by {rep['signed_off']['by']}")
    engine.services.audit.record(
        "repo.managed_merges_signed_off", actor=by, resource=("product", [product_id]),
        product="" if product_id == "platform" else product_id, reason=note[:300],
        details={"month": month, "merges": len(rep["merges"])})
    rec = {"by": by, "at": _now().isoformat(), "note": note[:500], "merges": len(rep["merges"])}
    _cluster(engine).put(f"standards:signed:{month}:{product_id}", rec)
    return {**rep, "signed_off": rec}


# ------------------------------------------------------------------ the worker's side


def run(engine, github, req: dict) -> tuple[str, dict]:
    """A reconcile or merge_managed request on the provisioning worker: (status, result). The
    request names a repo; the standards say what that repo should be."""
    p = req["payload"]
    t = target_for(engine.services, p.get("repo", ""))
    if t is None:
        return "refused", {"why": f"{p.get('repo')!r} isn't a managed repo"}
    if req["kind"] == "reconcile":
        rep = reconcile_repo(engine, github, t, trigger=str(p.get("trigger") or "request"))
        return "done", rep.as_dict()
    why = merge_managed(engine, github, t, number=int(p["number"]), sha=str(p["sha"]))
    return ("refused", {"why": why}) if why else ("done", {"merged": f"{t.repo}#{p['number']}"})
