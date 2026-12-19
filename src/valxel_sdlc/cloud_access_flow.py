"""A feature's AWS permissions, through the pipeline (valxel_sdlc.cloud_access does the checking).

A design that provisions its own service names the actions its OpenTofu needs ('iam:' lines,
resources.py). Those are granted to the connect stack's product role, in the workspace's
cloud-access repository, one copy per account:

    G4 approved     cloud_access_nonprod: the repository is set up if it's missing (the provisioning
                    worker, backed by the approved G4); the change is committed to both copies as a
                    pull request, with its review, and merged. The non-prod run waits for the G4
                    approver's approval in GitHub; then Valxel applies it to the non-prod account,
                    before the feature's repos are made.
    G6 approved     cloud_access_prod: Valxel starts the prod run for the commit non-prod applied. It
                    waits for the G6 approver's approval in GitHub; then Valxel applies it to the
                    prod account.

Each step is safe to run again: setup is keyed per repository, the pull request per feature, the prod
run per commit, and applying a version already applied changes nothing.

shortcut: one non-production and one production account per workspace (the first product's
runtime.cloud names them); a workspace whose products use other accounts needs one copy per account.
"""

from __future__ import annotations

import re
from functools import reduce
from pathlib import Path

from langgraph.types import Command, interrupt

from . import cloud_access as ca
from .cloud import onboarding
from .resources import self_provisioned

WAIT = "cloud_access"
WORKFLOW = "cloud-access.yml"
WORKFLOW_TEXT = Path(__file__).with_name("cloud_access_workflow.yml")
FILES = {"nonprod": "aws/nonprod.yaml", "prod": "aws/prod.yaml"}
ENVS = {"nonprod": "cloud-access-nonprod", "prod": "cloud-access-prod"}
PLANES = {"nonprod": "non_production", "prod": "production"}
GATE = {"nonprod": "g4", "prod": "g6"}
MARKER = "              # Each service a product's approved design needs (valxel_sdlc.cloud_access_flow.grant).\n"


# ------------------------------------------------------------------------------- what a design needs

def needs(hld: str) -> list[dict]:
    """The design's own services with actions to grant (an offered one's were granted already)."""
    return [e for e in self_provisioned(hld) if e.get("iam") and not e.get("module")]


def sid(e: dict) -> str:
    return "Svc" + "".join(w[:1].upper() + w[1:] for w in re.split(r"[^A-Za-z0-9]+", e["name"]) if w)


def _group(actions: list[str], *prefixes: str) -> list[str]:
    return [a for a in actions if a.split(":", 1)[-1].startswith(prefixes)]


def grant(text: str, e: dict) -> str:
    """The copy with the service's actions on the product role: creating only with the workspace's tag,
    changing only what carries it, reading settings anywhere."""
    if f"- Sid: {sid(e)}" in text:
        return text
    if MARKER not in text:
        raise ca.CloudAccessError("That copy of the connect stack has no place for products' services: it's older "
                                  "than version 6")
    acts = list(dict.fromkeys(e["iam"]))
    create = _group(acts, "Create", "Tag", "AddTags")
    look = [a for a in _group(acts, "Describe", "List") if a not in create]
    change = [a for a in acts if a not in create and a not in look]
    block = ""
    for suffix, group, cond in (("Create", create, "aws:RequestTag"), ("Look", look, ""),
                                ("Change", change, "aws:ResourceTag")):
        if not group:
            continue
        block += (f"              - Sid: {sid(e)}{suffix}\n"
                  "                Effect: Allow\n"
                  f"                Action: [{', '.join(group)}]\n"
                  '                Resource: "*"\n')
        if cond:
            tag = f'"{cond}/valxel:workspace": !Ref WorkspaceId'
            block += f"                Condition: {{ StringEquals: {{ {tag} }} }}\n"
    return text.replace(MARKER, block + MARKER)


def g4_view(hld: str) -> list[dict]:
    """What G4 shows: each service's actions, the ones that read data or use keys marked."""
    return [{"service": e["name"], "type": e["type"], "actions": e["iam"],
             "careful": [a for a in e["iam"] if ca._matches(a, ca.DATA)]} for e in needs(hld)]


# ------------------------------------------------------------------------------------- the repository

def _cloud(snap) -> dict:
    rt = snap.product.runtime or {}
    c = rt.get("cloud") or ({"provider": "aws", **rt["aws"]} if rt.get("aws") else {})
    return c if c.get("provider") == "aws" else {}


def repo_of(product) -> str:
    return f"{product.org}/{product.workspace}-cloud-access"


def client_for(services, workspace: str, account: str, region: str):
    """The account's updater role (tests pass services.stack_client)."""
    made = getattr(services, "stack_client", None)
    if callable(made):
        return made(workspace, account, region)
    from .cloud.aws.stacks import AwsStackClient

    return AwsStackClient(workspace=workspace, account=account, region=region,
                          external_id=services.connections.external_id(workspace))


def reviewers(services, product_id: str, gate: str, org: str) -> list[dict]:
    """The gate's approvers as GitHub environment reviewers: people by their linked accounts, teams as
    teams. An identity provider's group can't be one; GitHub takes six at most."""
    ws = services.workspaces
    approvers = list(services.snapshot(product_id).product.approvers.get(gate, []))
    approvers += [a for a in ws.approvers(product_id).get(gate, []) if a not in approvers]
    workspace = services.snapshot(product_id).product.workspace
    members = {m["id"]: m for m in ws.members(workspace)}
    out: list[dict] = []
    for raw in approvers:
        a = raw.strip().lstrip("@")
        if a.startswith("group:"):
            ids = [m for m in members.values() if f"{workspace}/" + a.split("/", 1)[-1]
                   in ws.groups_of({m["id"]}, {workspace})]
            out += [{"type": "User", "id": i} for m in ids if m.get("github_id")
                    and (i := services.github.account_id(org=org, login=m["github_login"]))]
        elif a.startswith("idp:"):
            continue
        elif "/" in a:
            team_org, slug = a.split("/", 1)
            if (i := services.github.account_id(org=team_org, team=slug)):
                out.append({"type": "Team", "id": i})
        elif (i := services.github.account_id(org=org, login=a)):
            out.append({"type": "User", "id": i})
    return list({(r["type"], r["id"]): r for r in out}.values())[:6]


def make_repo(services, p: dict) -> dict:
    """The repository, its two copies and workflow on main, and its two environments: what the
    provisioning worker runs (or this process, without a worker)."""
    gh = services.github
    result = gh.create_repo(repo=p["repo"], template=None, private=True,
                            description=f"{p['workspace']}: what Valxel may do in your AWS accounts (connect stack)")
    for path, content in sorted(p["files"].items()):
        gh.put_file(repo=p["repo"], branch="main", path=path, content=content, message=f"Cloud access: {path}")
    org = p["repo"].split("/", 1)[0]
    for kind, env in ENVS.items():
        gh.put_environment(repo=p["repo"], name=env, reviewers=reviewers(services, p["product_id"], GATE[kind], org))
        for name, value in sorted((p["variables"].get(env) or {}).items()):
            gh.set_env_variable(repo=p["repo"], env=env, name=name, value=value)
    return {"result": result}


def why_not(engine, p: dict) -> str:
    """The worker's check: a feature with an approved G4 stands behind the repository, which is its
    product's workspace's, with only the files Valxel writes there, the workflow exactly the platform's."""
    state = engine._state(p.get("backed_by") or "") or {}
    approved = any(d.get("gate") == "g4" and d.get("decision") == "approve" for d in state.get("gate_decisions") or [])
    if not approved:
        return f"{p.get('backed_by')!r} has no approved G4 behind {p.get('repo')}"
    product = engine.services.snapshot(state["product_id"]).product
    if p.get("repo") != repo_of(product) or p.get("workspace") != product.workspace:
        return f"{p.get('repo')} isn't {product.workspace}'s cloud-access repository ({repo_of(product)})"
    files = p.get("files") or {}
    if set(files) != {*FILES.values(), f".github/workflows/{WORKFLOW}"}:
        return f"a cloud-access repository holds {', '.join(sorted(FILES.values()))} and its workflow, nothing else"
    if files[f".github/workflows/{WORKFLOW}"] != WORKFLOW_TEXT.read_text():
        return "its workflow isn't the platform's"
    for kind, path in FILES.items():
        locked = ca.locked_values(files[path])
        if locked.get("CloudAccessRepo") != p["repo"] or locked.get("CloudAccessEnvironment") != ENVS[kind]:
            return f"{path} isn't locked to {p['repo']} and {ENVS[kind]}"
    return ""


def setup(services, state: dict, snap, cloud: dict) -> dict:
    """Ask for the repository: {"waiting": [what a person must do]} when an account's stack can't take
    it yet, else {"request": ...}."""
    product, repo = snap.product, repo_of(snap.product)
    region, accounts = cloud.get("region", ""), onboarding.plane_accounts(cloud)
    files, variables, waiting = {}, {}, []
    for kind, plane in PLANES.items():
        account, env = accounts.get(plane, ""), ENVS[kind]
        if not account:
            waiting.append(f"set runtime.cloud's {plane.replace('_', '-')} account in product.yaml")
            continue
        stack = f"valxel-{product.workspace}"
        try:
            client = client_for(services, product.workspace, account, region)
            params = client.parameters(stack)
        except Exception as exc:  # noqa: BLE001 - said to the person, asked again on the watcher's next look
            waiting.append(f"Valxel couldn't read the {stack} stack in AWS account {account} ({type(exc).__name__}); "
                           "check its connection")
            continue
        if params.get("CloudAccessRepo") != repo or params.get("CloudAccessEnvironment") != env:
            waiting.append(f"in AWS account {account}, update the {stack} stack once (version 6) with "
                           f"CloudAccessRepo={repo} and CloudAccessEnvironment={env}")
            continue
        files[FILES[kind]] = ca.render(client.current_template(stack), {k: params.get(k, "") for k in ca.LOCKED})
        variables[env] = {"AWS_REGION": region, "CLOUD_ACCESS_BUCKET": client.bucket(stack),
                          "UPLOAD_ROLE_ARN": f"arn:aws:iam::{account}:role/valxel/valxel-{product.workspace}-upload"}
    if waiting:
        return {"waiting": waiting}
    files[f".github/workflows/{WORKFLOW}"] = WORKFLOW_TEXT.read_text()
    p = {"workspace": product.workspace, "repo": repo, "product_id": state["product_id"],
         "backed_by": state["feature_id"], "files": files, "variables": variables}
    queued = getattr(services.provisioner, "create_cloud_access_repo", None)
    return {"request": queued(p) if callable(queued) else make_repo(services, p)}


# ------------------------------------------------------------------------------------- the change

def propose(services, state: dict, snap, hld: str) -> dict:
    """The feature's change to both copies, as a pull request with its review; {"granted"} when main
    has it already, {"none"} when the design needs nothing."""
    want = needs(hld)
    if not want:
        return {"status": "none"}
    repo, gh = repo_of(snap.product), services.github
    current = {k: gh.get_file(repo=repo, path=p, ref="") for k, p in FILES.items()}
    if not all(current.values()):
        return {"status": "missing"}
    new = {k: reduce(grant, want, text) for k, text in current.items()}
    if new == current:
        return {"status": "granted"}  # shortcut: another feature's change; its apply isn't waited for here
    branch = f"valxel/{state['feature_id']}-cloud-access"
    for k, path in FILES.items():
        gh.put_file(repo=repo, branch=branch, path=path, content=new[k],
                    message=f"{state['feature_id']}: AWS actions for {', '.join(e['name'] for e in want)}")
    review = ca.summary(ca.review(current["nonprod"], new["nonprod"]))
    pr = gh.open_pr(repo=repo, branch=branch, files=list(FILES.values()), labels=["valxel", "cloud-access"],
                    title=f"{state['feature_id']}: AWS actions for {', '.join(e['name'] for e in want)}",
                    body=(f"{state['feature_id']} ({state.get('title', '')}) was approved at G4 with these services. "
                          "Merged, the non-prod upload waits for a G4 approver's approval here, in GitHub; the "
                          "prod upload, after G6, for a G6 approver's.\n\n" + review))
    return {"status": "proposed", "number": pr["number"], "url": pr["url"], "review": review}


# --------------------------------------------------------------------------------------- the nodes

def _packet(state: dict, kind: str, **more) -> dict:
    return {"type": "external", "wait": WAIT, "product_id": state["product_id"], "feature_id": state["feature_id"],
            "environment": ENVS[kind], **more}


def _prepare_nonprod(services, state: dict, snap, cloud: dict, approver: str) -> dict:
    """{"status": done|wait, ...}: the next thing to wait for, or nothing to do."""
    ref = (state.get("artifacts") or {}).get("HLD")
    hld = services.artifacts.load(ref) if ref else ""
    repo = repo_of(snap.product)
    got = propose(services, state, snap, hld)
    if got["status"] in ("none", "granted"):
        return {"status": "done", "nonprod": got["status"]}
    if got["status"] == "missing":
        asked = setup(services, state, snap, cloud)
        label = ("Before the AWS change can be proposed: " + "; ".join(asked["waiting"])) if asked.get("waiting") \
            else f"The provisioning worker is setting up {repo}"
        return {"status": "wait", "packet": _packet(state, "nonprod", step="setup", repo=repo, label=label)}
    merged = services.github.merge(repo=repo, number=got["number"], actor=approver or "valxel")
    commit = merged.get("merge_sha") or merged.get("sha") or ""
    return {"status": "wait", "commit": commit, "pr": got["url"],
            "packet": _packet(state, "nonprod", step="apply", repo=repo, commit=commit, pr=got["url"],
                              label=f"A G4 approver approves the AWS change in GitHub ({repo}, cloud-access-nonprod)")}


def make_node(services, kind: str, after: str):
    """cloud_access_<kind>: decide what to wait for, then cloud_access_<kind>_wait waits for it."""
    wait_node = f"cloud_access_{kind}_wait"

    def node(state) -> Command:
        ca_state = dict(state.get("cloud_access") or {})
        if ca_state.get(kind) in ("applied", "none", "granted", "skipped"):
            return Command(goto=after)
        snap = services.snapshot(state["product_id"], state.get("governance"))
        cloud = _cloud(snap)
        approver = next((d.get("approver", "") for d in reversed(state.get("gate_decisions") or [])
                         if d.get("gate") == GATE[kind] and d.get("decision") == "approve"), "")
        if not cloud or (kind == "prod" and ca_state.get("nonprod") != "applied"):
            return Command(goto=after, update={"cloud_access": {**ca_state, kind: "skipped"}})
        if kind == "nonprod":
            got = _prepare_nonprod(services, state, snap, cloud, approver)
            if got["status"] == "done":
                return Command(goto=after, update={"cloud_access": {**ca_state, kind: got["nonprod"]}})
            ca_state |= {k: got[k] for k in ("commit", "pr") if k in got}
            return Command(goto=wait_node, update={"cloud_access": {**ca_state, "wait": got["packet"]}})
        repo, commit = repo_of(snap.product), ca_state.get("commit", "")
        runs = services.github.workflow_runs(repo=repo, event="workflow_dispatch")
        if not any((r.get("display_title") or "").endswith(commit) for r in runs):
            services.github.dispatch_workflow(repo=repo, workflow=WORKFLOW, ref="main", inputs={"commit": commit})
        packet = _packet(state, "prod", step="apply", repo=repo, commit=commit,
                         label=f"A G6 approver approves the AWS change in GitHub ({repo}, cloud-access-prod)")
        return Command(goto=wait_node, update={"cloud_access": {**ca_state, "wait": packet}})

    def wait(state) -> Command:
        ca_state = dict(state.get("cloud_access") or {})
        packet = ca_state.get("wait") or {}
        got = interrupt({**packet, "attempt": ca_state.get("attempts", 0)})
        if (got or {}).get("status") == "success":
            if packet.get("step") == "setup":  # the repository exists: propose the change now
                return Command(goto=f"cloud_access_{kind}", update={"cloud_access": {**ca_state, "wait": {}}})
            return Command(goto=after, update={"cloud_access": {**ca_state, kind: "applied", "wait": {}}})
        from .graph_events import event

        return Command(goto=f"cloud_access_{kind}", update={
            "cloud_access": {**ca_state, "attempts": ca_state.get("attempts", 0) + 1, "wait": {}},
            "events": [event("cloud_access", f"{kind}_not_applied", (got or {}).get("reason", "") or "stopped")]})

    return (node, (after, wait_node)), (wait, (after, f"cloud_access_{kind}"))


# ------------------------------------------------------------------------------------ the watcher

def _run_for(services, packet: dict) -> dict | None:
    gh, repo, commit = services.github, packet["repo"], packet.get("commit", "")
    if packet["environment"] == ENVS["nonprod"]:
        runs = [r for r in gh.workflow_runs(repo=repo, head_sha=commit) if r.get("event") == "push"]
    else:
        runs = [r for r in gh.workflow_runs(repo=repo, event="workflow_dispatch")
                if (r.get("display_title") or "").endswith(commit)]
    runs = [r for r in runs if r.get("name") in ("", "cloud-access")]
    return max(runs, key=lambda r: r.get("id", 0)) if runs else None


def apply_run(services, *, repo: str, run_id: int, environment: str, workspace: str, account: str, region: str,
              product_id: str) -> dict:
    """Apply what a cloud-access run uploaded: GitHub's approver must be the gate's (linked), the file
    the approved commit's, the change set what it says. Recorded before anything changes."""
    kind = next(k for k, e in ENVS.items() if e == environment)
    v = ca.from_run(services.github, repo=repo, run_id=run_id, path=FILES[kind], environment=environment,
                    workspace=workspace, account=account, region=region)
    ok = ca.allowed(services, v, product_id)
    detail = {"account": account, "environment": environment, "commit": v.commit, "allowed": ok}
    services.workspaces.store.audit(workspace, f"github:{v.approved_by}", "cloud_access.apply", detail)
    got = ca.apply(client_for(services, workspace, account, region), v, approver_allowed=ok)
    services.workspaces.store.audit(workspace, f"github:{v.approved_by}", "cloud_access.applied",
                                    {**detail, "status": got["status"]})
    if kind == "nonprod":  # what the prod job waits for (cloud_access_workflow.yml)
        services.github.set_status(repo=repo, sha=v.commit, context="cloud-access / nonprod", state="success",
                                   description="Applied to the non-prod account")
    return got


def check(services, packet: dict) -> dict | None:
    """The watcher's look at a cloud_access wait: the resume value once it's over, else None."""
    snap = services.snapshot(packet["product_id"])
    if packet.get("step") == "setup":
        if all(services.github.get_file(repo=packet["repo"], path=p, ref="") for p in FILES.values()):
            return {"status": "success"}
        # The stacks may be ready now (a person updated them): ask again; the request is keyed.
        setup(services, {"product_id": packet["product_id"], "feature_id": packet["feature_id"]}, snap, _cloud(snap))
        return None
    run = _run_for(services, packet)
    if run is None or run.get("status") != "completed":
        return None  # not started, or waiting for the approval in GitHub
    if run.get("conclusion") != "success":
        return {"status": "failure", "reason": f"the {packet['environment']} run ended: {run.get('conclusion')}"}
    cloud = _cloud(snap)
    kind = next(k for k, e in ENVS.items() if e == packet["environment"])
    try:
        got = apply_run(services, repo=packet["repo"], run_id=run["id"], environment=packet["environment"],
                        workspace=snap.product.workspace, account=onboarding.plane_accounts(cloud)[PLANES[kind]],
                        region=cloud.get("region", ""), product_id=packet["product_id"])
    except ca.CloudAccessError as exc:
        return {"status": "failure", "reason": str(exc)}
    return {"status": "success", "applied": got["status"]}
