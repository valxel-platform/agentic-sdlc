"""A recovery: reading a workspace's existing systems with Recover, run as a LangGraph thread (ADR 0016).

    repos gate (the workspace's Architecture group: which repos Recover may read)
      -> start the Recover job, with a read-only token per org minted for these repos only
      -> wait for the job -> fetch Recover's draft: domains, catalogs, what each record supports
      -> domains gate (the Architecture group approves the domain map)
      -> record: more than one domain, or an estate already there: the estate repo gets the
         map entries (at L0) and catalogs, by pull request; with no estate yet, this approval
         is what the provisioning worker creates the estate repo against. One domain and no
         estate: nothing is written; the draft stays with the recovery, and its owner raises it
         (an inception of the existing product) when they want the tool to deliver to it.

Recover reads code and returns drafts; the tool writes them. Every domain starts at L0: an owner
raises it, and the daily estate check reports a raised domain that isn't set up yet.
"""

from __future__ import annotations

import operator
from functools import partial
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from .. import estate
from ..graph_events import event, now
from ..state import last

PRODUCT_ID = "ESTATE"  # a recovery belongs to a workspace: ESTATE-RCV-<n>
DECISIONS = ("approve", "abort")


def architecture(workspace: str) -> list[str]:
    """Who approves a recovery's gates: the workspace's Architecture group."""
    return [f"group:{workspace}/architecture"]


def by_org(repos: list[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for r in repos:
        org, name = r.split("/", 1)
        out.setdefault(org, []).append(name)
    return out


class RecoveryState(TypedDict, total=False):
    recovery_id: str
    product_id: str  # PRODUCT_ID
    workspace: str
    title: str
    created_by: str
    repos: list[str]  # org/repo
    prefix: str  # stripped from org names to get domain ids ("acme-")
    estate_org: str  # where the estate repo goes, if the recovery finds more than one domain
    estate_repo: Annotated[str, last]  # <estate_org>/estate-governance, when it's to be created
    job_id: Annotated[str, last]
    job: Annotated[dict, last]
    domains: Annotated[dict, last]  # Recover's map entries, by domain id
    catalogs: Annotated[dict, last]
    status: Annotated[str, last]  # awaiting_scope | recovering | awaiting_approval | recorded | dropped | failed
    gate_decisions: Annotated[list[dict], operator.add]
    events: Annotated[list[dict], operator.add]
    record: Annotated[dict, last]


def _decide(raw) -> dict:
    from ..gate_decisions import normalize

    return normalize(raw, DECISIONS)


def _gate(state: Any, gate: str, **extra) -> dict:
    return {
        "type": "gate",
        "gate": gate,
        "phase": "recovery",
        "kind": "recovery",
        "lane": state["workspace"],
        "feature_id": state["recovery_id"],
        "product_id": PRODUCT_ID,
        "workspace": state["workspace"],
        "title": state["title"],
        "approvers": architecture(state["workspace"]),
        "allowed": list(DECISIONS),
        **extra,
    }


def repos_gate(services, state: RecoveryState) -> Command:
    orgs = by_org(state["repos"])
    d = _decide(
        interrupt(
            _gate(
                state,
                "repos",
                repos=state["repos"],
                orgs=sorted(orgs),
                label=(
                    f"Recover reads {len(state['repos'])} repos in {', '.join(sorted(orgs))} "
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


def start(services, state: RecoveryState) -> dict:
    """Mint a read-only token per org for exactly these repos, and start the Recover job with them.
    The tokens go to Recover with the job and are kept nowhere here."""
    tokens = getattr(services.github, "tokens", None)
    credentials = {}
    if tokens is not None and callable(getattr(tokens, "scoped", None)):
        for org, names in by_org(state["repos"]).items():
            credentials[f"github.com/{org}"] = tokens.scoped(org, names, {"contents": "read"})
    job = services.recover.start(state["workspace"], state["repos"], credentials)
    return {
        "job_id": job["job_id"],
        "job": {k: job.get(k) for k in ("stage", "repos", "error")},
        "status": "recovering",
        "events": [event("start", "job_started", job["job_id"], repos=len(state["repos"]))],
    }


def wait_job(services, state: RecoveryState) -> Command:
    res = interrupt(
        {
            "type": "external",
            "wait": "recover_job",
            "feature_id": state["recovery_id"],
            "product_id": PRODUCT_ID,
            "workspace": state["workspace"],
            "job_id": state["job_id"],
            "since": now(),
            "label": f"Recover is reading {len(state['repos'])} repos",
        }
    )
    job = res.get("job") or {}
    if res.get("status") != "success":
        return Command(
            goto=END,
            update={
                "status": "failed",
                "job": job,
                "events": [event("wait", "job_failed", res.get("reason") or str(job.get("error") or ""))],
            },
        )
    return Command(goto="draft", update={"job": job, "events": [event("wait", "job_done", state["job_id"])]})


def draft(services, state: RecoveryState) -> dict:
    d = services.recover.draft(state["workspace"], prefix=state.get("prefix", ""))
    domains = dict(d.get("domains") or {})
    has_estate = estate.estate_of(services.settings, state["workspace"]) is not None
    estate_repo = ""
    if not has_estate and len(domains) > 1:
        estate_repo = f"{state.get('estate_org') or ''}/{estate.DEFAULT_REPO}" if state.get("estate_org") else ""
    return {
        "domains": domains,
        "catalogs": dict(d.get("catalogs") or {}),
        "estate_repo": estate_repo,
        "status": "awaiting_approval",
        "events": [event("draft", "drafted", f"{len(domains)} domains: {', '.join(sorted(domains))}")],
    }


def summary(state: Any) -> str:
    lines = []
    for did, d in sorted((state.get("domains") or {}).items()):
        deps = ", ".join(sorted(d.get("depends_on") or {})) or "none"
        lines.append(
            f"- {did} ({d.get('org') or 'no org'}): {len(d.get('repos') or [])} repos; depends on {deps}; "
            f"the record supports {d.get('record_supports') or 'L0 only'}"
        )
    return "\n".join(lines)


def domains_gate(services, state: RecoveryState) -> Command:
    domains = state.get("domains") or {}
    has_estate = estate.estate_of(services.settings, state["workspace"]) is not None
    findings = []
    if len(domains) > 1 and not has_estate and not state.get("estate_repo"):
        findings.append("More than one domain and no estate: start the recovery again naming estate_org")
    allowed = DECISIONS if not findings else ("abort",)
    where = (
        "the estate repo " + (state.get("estate_repo") or "")
        if not has_estate and len(domains) > 1
        else "the workspace's estate repo"
        if has_estate
        else "nowhere yet (one domain, no estate)"
    )
    packet = _gate(
        state,
        "domains",
        domains=sorted(domains),
        findings=findings,
        allowed=list(allowed),
        preview=f"# {state['title']}\n\nEvery domain starts at L0. Approving writes the map to {where}.\n\n"
        f"{summary(state)}",
    )
    from ..gate_decisions import normalize

    d = normalize(interrupt(packet), allowed)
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
    return Command(
        goto="record",
        update={"gate_decisions": [rec], "events": [event("domains", "approved", approver=d["approver"])]},
    )


def _entries(state: Any) -> list[dict]:
    return [
        {**d, "id": did, "level": d.get("level") or "L0"} for did, d in sorted((state.get("domains") or {}).items())
    ]


def record(services, state: RecoveryState) -> dict:
    ws, domains = state["workspace"], state.get("domains") or {}
    approver = next(
        (g["approver"] for g in reversed(state.get("gate_decisions") or []) if g.get("gate") == "domains"), ""
    )
    if estate.estate_of(services.settings, ws) is not None:
        import yaml

        files = {
            f"{estate.DOMAINS_DIR}/{e['id']}.yaml": estate.render_domain(_merge(services, ws, e))
            for e in _entries(state)
        }
        files |= {
            f"{estate.DOMAINS_DIR}/{did}/catalog.yaml": yaml.safe_dump(c, sort_keys=False, allow_unicode=True)
            for did, c in (state.get("catalogs") or {}).items()
        }
        try:
            pr = estate.estate_pr(
                services,
                ws,
                branch=f"valxel/{state['recovery_id']}",
                files=files,
                title=f"{state['recovery_id']}: recovered domain map",
                body=f"Domains Recover drafted, approved by {approver}; each starts at L0.",
                labels=["valxel", "recovery"],
            )
        except Exception as exc:  # noqa: BLE001 - the approval stands; record again
            return _failed(exc)
        return {
            "status": "recorded",
            "record": {"estate_pr": pr["url"]},
            "events": [event("record", "estate_pr", pr["url"])],
        }
    if len(domains) <= 1:
        return {
            "status": "recorded",
            "record": {"kept": "with the recovery: one domain, no estate"},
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
            config_repo=_config_repo(),
            domains=_entries(state),
            catalogs=state.get("catalogs") or {},
            backed_by=state["recovery_id"],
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


def _merge(services, ws: str, entry: dict) -> dict:
    """A recovered entry over the one already in the map: the owners' fields stay theirs."""
    try:
        have = {d["id"]: d for d in estate.read_estate(services, ws)["domains"]}
    except Exception:  # noqa: BLE001 - nothing readable: the recovered entry as it is
        return entry
    old = have.get(entry["id"]) or {}
    keep = {k: old[k] for k in ("name", "owners", "product", "level", "purpose") if old.get(k)}
    return {**entry, **keep}


def _config_repo() -> str:
    import os

    return os.environ.get("VALXEL_CONFIG_REPO", "")


def _failed(exc: Exception) -> dict:
    return {
        "status": "failed",
        "record": {"error": f"{type(exc).__name__}: {exc}"},
        "events": [event("record", "failed", f"{type(exc).__name__}: {exc}")],
    }


def build_recovery_graph(services, checkpointer=None):
    g = StateGraph(RecoveryState)
    g.add_node("repos_gate", partial(repos_gate, services), destinations=("start", END))
    g.add_node("start", partial(start, services))
    g.add_node("wait_job", partial(wait_job, services), destinations=("draft", END))
    g.add_node("draft", partial(draft, services))
    g.add_node("domains_gate", partial(domains_gate, services), destinations=("record", END))
    g.add_node("record", partial(record, services))
    g.add_edge(START, "repos_gate")
    g.add_edge("start", "wait_job")
    g.add_edge("draft", "domains_gate")
    g.add_edge("record", END)
    return g.compile(checkpointer=checkpointer, name="valxel_recovery")
