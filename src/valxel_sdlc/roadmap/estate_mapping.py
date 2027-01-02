"""A mapping: reading a workspace's existing systems with Estate Mapper, run as a LangGraph thread (ADR 0016).

    repos gate (the workspace's Architecture group: which repos Estate Mapper may read; not whoever asked)
      -> start an Estate Mapper job for the next BATCH repos, with read-only tokens per org minted for them
         just then (so a long mapping never outlives its tokens) -> wait for it -> the next batch
         -> a job that fails or stalls: the retry gate (retry starts it again with fresh tokens;
            what Estate Mapper already mapped is cached, so it picks up roughly where it stopped)
      -> fetch Estate Mapper's draft: domains, catalogs, what each record supports, and what changed
         against the estate's map (a later mapping adds repos to what earlier ones recorded)
      -> domains gate (the Architecture group approves the domain map; it can name the estate's
         org there if this mapping is the first to find a second domain)
      -> record: more than one domain, or an estate already there: the estate repo gets the
         map entries (at L0) and catalogs, by pull request; with no estate yet, this approval
         is what the provisioning worker creates the estate repo against. One domain and no
         estate: nothing is written; the draft stays with the mapping, and its owner raises it
         (an inception of the existing product) when they want the tool to deliver to it.

Estate Mapper reads code and returns drafts; the tool writes them. Every domain starts at L0: an owner
raises it, and the daily estate check reports a raised domain that isn't set up yet.
"""

from __future__ import annotations

import operator
import re
from functools import partial
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from .. import estate
from ..graph_events import event, now
from ..state import last

PRODUCT_ID = "ESTATE"  # a mapping belongs to a workspace: ESTATE-MAP-<n>
DECISIONS = ("approve", "abort")
RETRY = ("retry", "abort")
BATCH = 20  # repos per Estate Mapper job: each job's tokens are minted when it starts


_ORG = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")


def architecture(workspace: str) -> list[str]:
    """Who approves a mapping's gates: the workspace's Architecture group."""
    return [f"group:{workspace}/architecture"]


def by_org(repos: list[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for r in repos:
        org, name = r.split("/", 1)
        out.setdefault(org, []).append(name)
    return out


class MappingState(TypedDict, total=False):
    mapping_id: str
    product_id: str  # PRODUCT_ID
    workspace: str
    title: str
    created_by: str
    repos: list[str]  # org/repo
    prefix: str  # stripped from org names to get domain ids ("acme-")
    estate_org: str  # where the estate repo goes, if the mapping finds more than one domain
    # "" a mapping a person asked for | "refresh" the daily job re-reading repos with new commits,
    # already approved by an earlier mapping (no repos gate; no domain map gate unless it changed) |
    # "estate" create the workspace's estate from its registered products (no repos, no Estate Mapper job)
    mode: str
    accepted: dict  # single-domain approval retained on its mapping thread
    previous: dict  # refresh with no estate: the domains the last mapping recorded, to compare with
    heads: Annotated[dict, last]  # repo -> the commit Estate Mapper read, for the refresh job
    estate_repo: Annotated[str, last]  # <estate_org>/estate-governance, when it's to be created
    batch: Annotated[int, last]  # which BATCH of `repos` the current Estate Mapper job reads
    job_id: Annotated[str, last]
    grant_id: Annotated[str, last]  # what lets that job read its repos, until it's withdrawn
    job: Annotated[dict, last]
    delta: Annotated[dict, last]  # against the estate's map: new domains, repos added to existing ones
    domains: Annotated[dict, last]  # Estate Mapper's map entries, by domain id
    catalogs: Annotated[dict, last]
    staged_catalogs: Annotated[list[str], last]
    staging: Annotated[dict, last]
    prior_repos: Annotated[dict, last]
    map_revision: Annotated[str, last]
    catalog_targets: Annotated[dict, last]
    status: Annotated[str, last]  # awaiting_scope | mapping | awaiting_approval | recorded | dropped | failed
    gate_decisions: Annotated[list[dict], operator.add]
    events: Annotated[list[dict], operator.add]
    record: Annotated[dict, last]
    auto_retries: Annotated[int, last]  # jobs started again because their Estate Mapper pod stopped


# Estate Mapper fails a job this way when its pod stopped mid-job (a scale-down, a node gone): nothing went
# wrong with the job itself, so it starts again once by itself, before asking a person.
INTERRUPTED = "interrupted:"
AUTO_RETRIES = 1


def _decide(raw) -> dict:
    from ..gate_decisions import normalize

    return normalize(raw, DECISIONS)


def _gate(state: Any, gate: str, **extra) -> dict:
    return {
        "type": "gate",
        "gate": gate,
        "phase": "mapping",
        "kind": "mapping",
        "lane": state["workspace"],
        "feature_id": state["mapping_id"],
        "product_id": PRODUCT_ID,
        "workspace": state["workspace"],
        "title": state["title"],
        "approvers": architecture(state["workspace"]),
        "allowed": list(DECISIONS),
        **extra,
    }


def repos_gate(services, state: MappingState) -> Command:
    if state.get("mode") == "estate":
        return Command(goto="draft", update={"events": [event("repos", "none", "creates the estate only")]})
    if state.get("mode") == "refresh":  # the same repos an earlier mapping's approvers already approved
        return Command(goto="start", update={"events": [event("repos", "already_approved", state["created_by"])]})
    orgs = by_org(state["repos"])
    d = _decide(
        interrupt(
            _gate(
                state,
                "repos",
                repos=state["repos"],
                orgs=sorted(orgs),
                label=(
                    f"Estate Mapper reads {len(state['repos'])} repos in {', '.join(sorted(orgs))} "
                    "with a read-only token minted for this job and these repos only"
                ),
            )
        )
    )
    rec = {"gate": "repos", "lane": state["workspace"], "at": now(), **d}
    if d["decision"] != "approve":
        return Command(
            goto=END,
            update={
                "gate_decisions": [rec],
                "status": "dropped",
                "events": [event("repos", "dropped", d.get("feedback", ""), approver=d["approver"])],
            },
        )
    return Command(
        goto="start", update={"gate_decisions": [rec], "events": [event("repos", "approved", approver=d["approver"])]}
    )


def batch_of(state: Any) -> list[str]:
    b = state.get("batch") or 0
    return state["repos"][b * BATCH : (b + 1) * BATCH]


def start(services, state: MappingState) -> dict:
    """Mint a read-only token per org for exactly this batch's repos, and start its Estate Mapper job with
    them. The tokens go to Estate Mapper with the job and are kept nowhere here. A job that may have started
    unconfirmed has a grant and no id: the mapping waits until that grant is gone (engine `_wait_mapper_job`)."""
    from ..integrations.estate_mapper import JobUnconfirmed

    repos = batch_of(state)
    tokens = getattr(services.github, "tokens", None)
    credentials = {}
    if tokens is not None and callable(getattr(tokens, "scoped", None)):
        for org, names in by_org(repos).items():
            credentials[f"github.com/{org}"] = tokens.scoped(org, names, {"contents": "read"})
    try:
        job = services.estate_mapper.start(state["workspace"], repos, credentials)
    except JobUnconfirmed as exc:
        job = {"job_id": "", "grant_id": exc.grant_id, "stage": "unconfirmed", "error": str(exc)}
    return {
        "heads": {**(state.get("heads") or {}), **_heads(services, repos)},
        "job_id": job["job_id"],
        "grant_id": job.get("grant_id") or "",
        "job": {k: job.get(k) for k in ("stage", "repos", "error")},
        "status": "mapping",
        "events": [event("start", "job_started" if job["job_id"] else "job_unconfirmed",
                         job["job_id"] or job["error"], repos=len(repos), batch=state.get("batch") or 0)],
    }


def _heads(services, repos: list[str]) -> dict:
    """Each repo's latest commit as the job starts: what the refresh job compares with later."""
    out = {}
    for r in repos:
        try:
            out[r] = services.github.head_sha(repo=r) or ""
        except Exception:  # noqa: BLE001 - unknown: the refresh reads it again next time
            out[r] = ""
    return out


def wait_job(services, state: MappingState) -> Command:
    b, n = state.get("batch") or 0, len(state["repos"])
    res = interrupt(
        {
            "type": "external",
            "wait": "mapper_job",
            "feature_id": state["mapping_id"],
            "product_id": PRODUCT_ID,
            "workspace": state["workspace"],
            "job_id": state["job_id"],
            "grant_id": state.get("grant_id") or "",
            "since": now(),
            "label": f"Estate Mapper is reading repos {b * BATCH + 1}-{min(n, (b + 1) * BATCH)} of {n}"
            if state["job_id"]
            else "Estate Mapper didn't confirm the job and may still be reading; its approval is being withdrawn",
        }
    )
    job = res.get("job") or {}
    reason = str(res.get("reason") or job.get("error") or "")
    retried = state.get("auto_retries") or 0
    if res.get("status") != "success" and reason.startswith(INTERRUPTED) and retried < AUTO_RETRIES:
        return Command(
            goto="start",
            update={"job": job, "auto_retries": retried + 1,
                    "events": [event("wait", "job_interrupted", reason)]},
        )
    if res.get("status") != "success":
        return Command(
            goto="retry_gate",
            update={
                "status": "failed",
                "job": job,
                "events": [event("wait", "job_failed", res.get("reason") or str(job.get("error") or ""))],
            },
        )
    if (b + 1) * BATCH < n:
        return Command(
            goto="start", update={"job": job, "batch": b + 1, "events": [event("wait", "batch_done", state["job_id"])]}
        )
    return Command(goto="draft", update={"job": job, "events": [event("wait", "job_done", state["job_id"])]})


def retry_gate(services, state: MappingState) -> Command:
    """A failed or stalled job: start it again (fresh tokens; Estate Mapper's cache keeps what it mapped)."""
    from ..gate_decisions import normalize

    job = state.get("job") or {}
    d = normalize(
        interrupt(
            _gate(
                state,
                "retry",
                allowed=list(RETRY),
                label=f"Estate Mapper's job failed: {str(job.get('error') or 'no reason given')[:300]}",
            )
        ),
        RETRY,
    )
    rec = {"gate": "retry", "lane": state["workspace"], "at": now(), **d}
    if d["decision"] != "retry":
        return Command(
            goto=END,
            update={"gate_decisions": [rec], "events": [event("retry", "stopped", approver=d["approver"])]},
        )
    return Command(
        goto="start", update={"gate_decisions": [rec], "events": [event("retry", "retried", approver=d["approver"])]}
    )


def _registered(services, ws: str) -> dict:
    """The workspace's registered products as domain map entries: what an estate created on its own holds."""
    out = {}
    for pid in estate.domains_in(services.settings, ws):
        e = services.settings.entry(pid)
        out[estate.domain_id(pid)] = {"name": getattr(e, "name", "") or pid, "org": e.governance.org, "product": pid}
    return out


def _catalog_content(value: Any, key: str = "") -> Any:
    """Compare the record independently of the scan time, revisions and citation line numbers."""
    if isinstance(value, dict):
        return {k: _catalog_content(v, k) for k, v in value.items() if k not in {"built_from", "commit", "changes"}}
    if isinstance(value, list):
        return [_catalog_content(item, key) for item in value]
    if key in {"evidence", "other_evidence"} and isinstance(value, str):
        return re.sub(r":\d+$", "", value)
    return value


def _catalog_changed(old: dict, new: dict) -> bool:
    prior = {c["id"]: c.get("changes") for c in old.get("components", [])}
    flagged = any(c.get("changes") and c["changes"] != prior.get(c["id"]) for c in new["components"])
    return flagged or _catalog_content(old) != _catalog_content(new)


def draft(services, state: MappingState) -> Command:
    try:
        return _draft(services, state)
    except Exception as exc:  # noqa: BLE001 - end the mapping and release its repos
        return Command(goto=END, update=_failed(exc))


def _read_heads(state, domains, prior, held):
    """A missing head makes the daily scheduler retry even without another push."""
    retry = set()
    for did in held:
        retry.update(_repos(domains.get(did, {})))
        retry.update(prior.get(did, []))
    return {repo: sha for repo, sha in state.get("heads", {}).items() if repo not in retry}


def _draft(services, state):
    ws, mode = state["workspace"], state.get("mode", "")
    staging: dict = {}
    est: dict = {}
    held: dict = {}
    targets: dict = {}
    catalogs: dict = {}
    if mode == "estate":
        d: dict = {"domains": _registered(services, ws)}
    else:
        owners, catalogs, targets, est, staging, held = estate.redraft_inputs(services, ws, state.get("accepted") or {})
        d = services.estate_mapper.draft(ws, prefix=state.get("prefix", ""), overrides=owners, existing=catalogs)
    domains = dict(d.get("domains") or {})
    have = {d["id"]: d for d in est.get("domains", [])}
    prior = {did: sorted(_repos(d)) for did, d in have.items()}
    has_estate = estate.estate_of(services.settings, ws) is not None
    estate_repo = state.get("estate_repo") or ""
    if not has_estate and len(domains) > 1 and state.get("estate_org"):
        estate_repo = f"{state['estate_org']}/{estate.DEFAULT_REPO}"
    proposed = dict(d.get("catalogs") or {})

    changed = {
        did: target for did, target in targets.items()
        if did in proposed and (target["initial"] or _catalog_changed(catalogs[did], proposed[did]))
    }
    if mode == "refresh":
        for did, target in list(changed.items()):
            if pending := estate.pending_catalog(services.github, target["repo"], did):
                held[did] = f"Catalog awaiting review at {pending['url']}"
                del changed[did]
    active = {did: d for did, d in domains.items() if did not in held}
    previous = have if has_estate else state.get("previous")
    dl = delta(services, ws, active, have=previous) if has_estate or previous else {}
    staged = [
        did for did, cat in proposed.items()
        if est and did not in targets and did not in held and _catalog_changed(catalogs.get(did, {}), cat)
    ]
    update = {
        "staging": staging,
        "staged_catalogs": staged,
        "map_revision": est.get("sha", ""),
        "prior_repos": prior,
        "record": {"held": held} if held else {},
        "heads": _read_heads(state, domains, prior, held),
        "catalog_targets": changed,
        "domains": domains,
        "catalogs": proposed,
        "delta": dl,
        "estate_repo": estate_repo,
    }
    if mode == "refresh" and dl and not changed and not staged and not (dl["new"] or dl["changed"] or dl["removed"]):
        # Deferred domains remain eligible for the next daily refresh.
        return Command(
            goto=END, update={**update, "status": "unchanged", "events": [event("draft", "unchanged")]}
        )
    return Command(
        goto="domains_gate",
        update={
            **update,
            "status": "awaiting_approval",
            "events": [event("draft", "drafted", f"{len(domains)} domains: {', '.join(sorted(domains))}")],
        },
    )


def _repos(d: dict) -> set[str]:
    return {str(r.get("repo") or "") if isinstance(r, dict) else str(r) for r in d.get("repos") or []} - {""}


def delta(services, ws: str, domains: dict, have: dict | None = None) -> dict:
    """What this mapping changes in the estate's map (or in `have`, the last mapping's domains):
    domains it doesn't have, and repos added to or gone from ones it has. Estate Mapper drafts the whole
    workspace, so a later batch's draft repeats the earlier ones."""
    if have is None:
        try:
            have = {d["id"]: d for d in estate.read_estate(services, ws)["domains"]}
        except Exception:  # noqa: BLE001 - map unreadable: everything reads as new
            have = {}
    new = sorted(did for did in domains if did not in have)
    both = [did for did in domains if did in have]
    changed = {did: rs for did in both if (rs := sorted(_repos(domains[did]) - _repos(have[did])))}
    # a map entry with no repos (one an inception added) loses nothing: Estate Mapper hasn't read it
    removed = {
        did: rs for did in both if _repos(domains[did]) and (rs := sorted(_repos(have[did]) - _repos(domains[did])))
    }
    moved = set(new) | set(changed) | set(removed)
    return {"new": new, "changed": changed, "removed": removed, "unchanged": sorted(set(domains) - moved)}


def summary(state: Any) -> str:
    lines = [
        f"- {did} catalog goes to {target['repo']} for separate owner review."
        for did, target in sorted((state.get("catalog_targets") or {}).items())
    ]
    lines.extend(
        f"- {did} ({product}) has no registry domain yet. Its catalog stays staged in the estate."
        for did, product in sorted((state.get("staging") or {}).items())
    )
    lines.extend(f"- {did} held: {reason}" for did, reason in sorted(state.get("record", {}).get("held", {}).items()))
    dl = state.get("delta") or {}
    if dl:
        lines.append(
            f"Against the estate's map: {len(dl['new'])} new, {len(dl['changed'])} with repos added, "
            f"{len(dl.get('removed') or {})} with repos gone, {len(dl['unchanged'])} unchanged (not listed)."
        )
        lines += [f"- {did}: adds {', '.join(rs)}" for did, rs in sorted(dl["changed"].items())]
        lines += [f"- {did}: no longer has {', '.join(rs)}" for did, rs in sorted((dl.get("removed") or {}).items())]
    shown = set(dl["new"]) if dl else None
    for did, d in sorted((state.get("domains") or {}).items()):
        if shown is not None and did not in shown:
            continue
        deps = ", ".join(sorted(d.get("depends_on") or {})) or "none"
        lines.append(
            f"- {did} ({d.get('org') or 'no org'}): {len(d.get('repos') or [])} repos; depends on {deps}; "
            f"the record supports {d.get('record_supports') or 'L0 only'}"
        )
    return "\n".join(lines)


def domains_gate(services, state: MappingState) -> Command:
    domains = state.get("domains") or {}
    has_estate = estate.estate_of(services.settings, state["workspace"]) is not None
    needs_org = len(domains) > 1 and not has_estate and not state.get("estate_repo")
    findings = (
        ["More than one domain and no estate: approving needs estate_org, the GitHub org to create it in"]
        if needs_org
        else []
    )
    where = (
        "the estate repo " + (state.get("estate_repo") or "in the org you name")
        if not has_estate and (len(domains) > 1 or state.get("estate_repo"))
        else "the workspace's estate repo"
        if has_estate
        else "nowhere yet (one domain, no estate)"
    )
    packet = _gate(
        state,
        "domains",
        domains=sorted(domains),
        findings=findings,
        needs=["estate_org"] if needs_org else [],
        preview=f"# {state['title']}\n\nEvery domain starts at L0. Approving writes the map to {where}.\n\n"
        f"{summary(state)}",
    )
    from ..gate_decisions import normalize

    d = normalize(interrupt(packet), DECISIONS)
    rec = {"gate": "domains", "lane": state["workspace"], "at": now(), **d}
    if d["decision"] != "approve":
        return Command(
            goto=END,
            update={
                "gate_decisions": [rec],
                "status": "dropped",
                "events": [event("domains", "dropped", d.get("feedback", ""), approver=d["approver"])],
            },
        )
    org = str(d.get("estate_org") or "")
    if needs_org and not _ORG.fullmatch(org):  # asked again: the map can't be recorded without it
        return Command(
            goto="domains_gate",
            update={"events": [event("domains", "needs_estate_org", approver=d["approver"])]},
        )
    update: dict = {"gate_decisions": [rec], "events": [event("domains", "approved", approver=d["approver"])]}
    if needs_org:
        update |= {"estate_org": org, "estate_repo": f"{org}/{estate.DEFAULT_REPO}"}
    return Command(goto="record", update=update)


def _entries(state: Any) -> list[dict]:
    return [
        {**d, "id": did, "level": d.get("level") or "L0"} for did, d in sorted((state.get("domains") or {}).items())
    ]


def record(services, state: MappingState) -> dict:
    """One mapping at a time writes a workspace's estate (mappings run in parallel up to here):
    two creating it, or two opening its domain map's pull request at once, would collide."""
    import time

    cluster, lease = getattr(services, "cluster", None), None
    if cluster is not None:
        deadline = time.monotonic() + 300
        while (lease := cluster.lock(f"estate-record:{state['workspace']}")) is None:
            if time.monotonic() > deadline:
                return _failed(TimeoutError("another mapping is still recording this workspace's estate"))
            time.sleep(2)
    try:
        return _record(services, state)
    finally:
        if lease is not None:
            lease.release()


def _estate_changes(services, state, ptr, base):
    """Compare only planned writes against their original files, grouped by domain."""
    import yaml

    src = services.governance.source
    revision = state["map_revision"]
    files: dict = {}
    held = dict(state.get("record", {}).get("held", {}))
    entries = {entry["id"]: entry for entry in _entries(state)}
    staged_ids = set(state.get("staged_catalogs", []))
    for did in sorted((entries.keys() | staged_ids) - held.keys()):
        proposed = {}
        if did in entries:
            path = f"{estate.DOMAINS_DIR}/{did}.yaml"
            old = src.read(ptr.org, ptr.repo, path, revision, optional=True)
            previous = estate.parse_domain(old or "", path) or {}
            proposed[path] = (old, estate.render_domain(_merge(previous, entries[did])))
        if did in staged_ids:
            staged = f"{estate.DOMAINS_DIR}/{did}/catalog.yaml"
            proposed[staged] = (
                src.read(ptr.org, ptr.repo, staged, revision, optional=True),
                yaml.safe_dump(state["catalogs"][did], sort_keys=False, allow_unicode=True),
            )
        for name, (before, after) in proposed.items():
            if before == after:
                continue
            current = src.read(ptr.org, ptr.repo, name, base, optional=True)
            if current not in (before, after):
                held[did] = f"{name} changed during review"
            elif current != after:
                files.setdefault(did, {})[name] = after
    return files, held


def _record_estate(services, state, ptr, approver, recorded):
    base = estate.mapping_base(services, ptr)
    changes, held = _estate_changes(services, state, ptr, base)
    plans = {}
    for did, target in state.get("catalog_targets", {}).items():
        if did in held:
            continue
        try:
            plan, reason = estate.catalog_plan(services, state, did, target)
        except Exception as exc:  # noqa: BLE001 - a failed catalog read holds only its domain
            held[did] = str(exc) or type(exc).__name__
            continue
        if reason:
            held[did] = reason
        else:
            plans[did] = plan

    # Finish all file comparisons before creating any branches or pull requests.
    files = {p: text for did, group in changes.items() if did not in held for p, text in group.items()}
    events = []
    if held:
        recorded["held"] = held
        events.extend(event("record", "held", f"{did}: {reason}") for did, reason in held.items())
    for did, plan in plans.items():
        url = estate.mapping_pr(services.github, **plan)
        recorded.setdefault("catalog_prs", {})[did] = url
        events.append(event("record", "catalog_pr", url))
    if files:
        url = estate.mapping_pr(
            services.github,
            repo=ptr.full_name,
            branch=f"valxel/{state['mapping_id']}",
            base=base,
            files=files,
            title=f"{state['mapping_id']}: mapped domain map",
            body=f"Domains Estate Mapper drafted, approved by {approver}; each starts at L0.",
        )
        recorded["estate_pr"] = url
        events.append(event("record", "estate_pr", url))
    heads = _read_heads(state, state["domains"], state.get("prior_repos", {}), held)
    return {"status": "recorded", "record": recorded, "events": events, "heads": heads}


def _record(services, state: MappingState) -> dict:
    ws, domains = state["workspace"], state.get("domains") or {}
    approver = next(
        (g["approver"] for g in reversed(state.get("gate_decisions") or []) if g.get("gate") == "domains"), ""
    )
    if ptr := estate.estate_of(services.settings, ws):
        recorded: dict = {}
        try:
            return _record_estate(services, state, ptr, approver, recorded)
        except Exception as exc:  # noqa: BLE001 - keep the PRs already opened before the failure
            failure = _failed(exc)
            failure["record"].update(recorded)
            return failure
    if len(domains) <= 1 and state.get("mode") != "estate":
        return {
            "status": "recorded",
            "record": {"kept": "with the mapping: one domain, no estate"},
            "events": [event("record", "kept", "one domain: no estate; its owner raises it when ready")],
        }
    org = state["estate_repo"].split("/", 1)[0]
    try:
        res = estate.create(
            services,
            ws,
            org,
            name=f"{ws} estate",
            architects=architecture(ws),
            by=approver,
            registry_repo=_registry_repo(),
            domains=_entries(state),
            catalogs=state.get("catalogs") or {},
            backed_by=state["mapping_id"],
        )
    except estate.EstateError as exc:
        return _failed(exc)
    status = "recorded" if res["ok"] else "failed"
    return {
        "status": status,
        "record": res,
        "events": [
            event(
                "record",
                "estate_created" if res["ok"] else "estate_failed",
                res["estate_repo"],
                steps=[s["step"] for s in res["steps"] if not s["ok"]],
            )
        ],
    }


def _merge(old: dict, entry: dict) -> dict:
    """A mapped entry over the one already in the map: the owners' fields stay theirs."""
    keep = {k: old[k] for k in ("name", "owners", "product", "level", "purpose") if old.get(k)}
    return {**entry, **keep}


def _registry_repo() -> str:
    import os

    return os.environ.get("VALXEL_REGISTRY_REPO", "")


def _failed(exc: Exception) -> dict:
    return {
        "status": "failed",
        "record": {"error": f"{type(exc).__name__}: {exc}"},
        "events": [event("record", "failed", f"{type(exc).__name__}: {exc}")],
    }


def build_mapping_graph(services, checkpointer=None):
    g = StateGraph(MappingState)
    g.add_node("repos_gate", partial(repos_gate, services), destinations=("start", "draft", END))
    g.add_node("start", partial(start, services))
    g.add_node("wait_job", partial(wait_job, services), destinations=("draft", "start", "retry_gate"))
    g.add_node("retry_gate", partial(retry_gate, services), destinations=("start", END))
    g.add_node("draft", partial(draft, services), destinations=("domains_gate", END))
    g.add_node("domains_gate", partial(domains_gate, services), destinations=("record", "domains_gate", END))
    g.add_node("record", partial(record, services))
    g.add_edge(START, "repos_gate")
    g.add_edge("start", "wait_job")
    g.add_edge("record", END)
    return g.compile(checkpointer=checkpointer, name="valxel_mapping")
