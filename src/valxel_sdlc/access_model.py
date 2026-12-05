"""Who may call a product's APIs: drawn up at design, enforced in the API, applied to the product's
Keycloak by the pipeline (ADR 0008, fix 13).

Each product cluster runs Keycloak; a product gets one realm. Nothing in it is set up by hand:

  the HLD        '## Access' says, for each API repo (roles provider, bff, mcp-server), the
                 permissions it checks and the APIs it calls on a person's behalf, and the product's
                 roles, each a set of permissions:
                   '- acme-emr/emr-intake: permissions intake.read, intake.write; calls acme-emr/emr-agentic'
                   '- role Intake clerk: intake.read, intake.write'
                 G4 checks it (design_findings): every API repo has a line, permissions are
                 `<area>.<verb>`, a role uses only declared permissions, and a new role with the
                 same permissions as an existing one is refused: reuse it.
  access.yaml    each API repo's own file, which the coder writes: its audience, every endpoint's
                 permission (or `public`), and the APIs it calls. The build fails when it uses a
                 permission its HLD line doesn't declare, calls an API it doesn't name, or leaves
                 an endpoint out (the template's middleware denies an endpoint missing from it).
  the record     the product's released APIs and roles, in its governance repo (access/roles.yaml),
                 grown by each release through a pull request its owners review: what the next
                 design reuses and what the onboarding screen offers.
  Keycloak       at G4 the approved model, merged with the record, becomes one keycloak-realm
                 Resource (platform-resources): a client per API, its permissions as client roles,
                 the roles as composite realm roles, and an audience mapper plus standard token
                 exchange (RFC 8693) only on the clients allowed to call each API. The pipeline binds
                 it like any other Resource: dev and staging as they deploy, production when the
                 approver promotes.

People reach roles two ways (decision D7): in the product's own realm (option A: the product's
onboarding screen assigns them), or through their company's provider brokered into the realm
(option B1: a mapper turns their groups into the product's roles). Either way the API sees only
its own permissions in the token, and checks them per endpoint.
"""

from __future__ import annotations

import re
from typing import Any

import yaml

ROLES = ("provider", "bff", "mcp-server")  # repos that serve an API people's tokens reach
CALLERS = (*ROLES, "agent")  # repos that call those APIs on a person's behalf
PATH = "access.yaml"
CATALOG = "access/roles.yaml"
_PERM = re.compile(r"^[a-z][a-z0-9-]{0,30}\.[a-z][a-z0-9-]{0,30}$")
_REPO_LINE = re.compile(r"^- ([A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+)\s*:\s*(.+?)\s*$", re.MULTILINE)
_ROLE_LINE = re.compile(r"^- role ([A-Za-z][A-Za-z0-9 ._-]{0,60}?)\s*:\s*(.+?)\s*$", re.MULTILINE)
_ENDPOINT = re.compile(r"^(GET|POST|PUT|PATCH|DELETE) /\S*$")


def section(text: str, title: str) -> str:
    m = re.search(rf"^##\s+{re.escape(title)}\s*$(.*?)(?=^##\s|\Z)", text or "", re.M | re.S)
    return m.group(1) if m else ""


def _names(value: str) -> list[str]:
    return [x.strip() for x in value.split(",") if x.strip() and x.strip().lower() not in ("none", "-")]


def parse(hld: str) -> dict:
    """'## Access': {"apis": {repo: {"permissions", "calls", "problems"}}, "roles": {name: [perms]}}."""
    body = section(hld, "Access")
    apis: dict[str, dict] = {}
    for repo, rest in _REPO_LINE.findall(body):
        line: dict[str, Any] = {"permissions": [], "calls": [], "problems": []}
        for part in (p.strip() for p in rest.split(";") if p.strip()):
            word, _, value = part.partition(" ")
            if word not in ("permissions", "calls"):
                line["problems"].append(f"'{part}': say permissions <a.b, …> and calls <repo, …>")
                continue
            line[word] += _names(value)
        line["problems"] += [f"permission {p}: name it <area>.<verb>, lowercase" for p in line["permissions"]
                             if not _PERM.match(p)]
        apis[repo] = line
    roles = {name.strip(): _names(value) for name, value in _ROLE_LINE.findall(body)}
    return {"apis": apis, "roles": roles}


def _short(repo: str) -> str:
    return repo.rsplit("/", 1)[-1]


def _api_findings(apis: dict, mine: dict, record: dict) -> list[str]:
    out = [f"{repo} serves an API: say which permissions it checks under '## Access' "
           f"('- {repo}: permissions intake.read, intake.write; calls none')"
           for repo in sorted(r for r, role in mine.items() if role in ROLES and r not in apis)]
    for repo, line in sorted(apis.items()):
        if mine.get(repo) not in CALLERS:
            out.append(f"Access: {repo} isn't an API or agent repo in this design")
        out += [f"Access: {repo}: {p}" for p in line["problems"]]
        if mine.get(repo) in ROLES and not line["permissions"]:
            out.append(f"Access: {repo} checks no permissions: every endpoint needs one, or is public")
        for target in line["calls"]:
            known = target in record["apis"] or (target in apis and mine.get(target) in ROLES)
            if target == repo:
                out.append(f"Access: {repo} calls itself")
            elif not known:
                out.append(f"Access: {repo} calls {target}, which isn't an API of this product")
    return out


def _role_findings(roles: dict, declared: set, existing: dict) -> list[str]:
    out = []
    for name, perms in sorted(roles.items()):
        unknown = sorted(set(perms) - declared)
        if unknown:
            out.append(f"Access: role {name} uses {', '.join(unknown)}, which no API declares")
        if not perms:
            out.append(f"Access: role {name} grants nothing")
        same = [k for k, v in existing.items() if v == sorted(perms)] if name not in existing else []
        if same:
            out.append(f"Access: role {name} grants exactly what {same[0]} does: reuse {same[0]}")
    return out


def design_findings(hld: str, repos: list[dict], record: dict | None = None) -> list[str]:
    """G4: the access model is complete and consistent, and reuses the product's existing roles."""
    model = parse(hld)
    apis, roles = model["apis"], model["roles"]
    mine = {r["name"]: r.get("role") for r in repos}
    record = {"apis": {}, "roles": {}, **(record or {})}
    declared = {p for a in [*apis.values(), *record["apis"].values()] for p in a["permissions"]}
    existing = {k: sorted(v) for k, v in record["roles"].items()}
    out = _api_findings(apis, mine, record) + _role_findings(roles, declared, existing)
    granted = {p for v in [*roles.values(), *existing.values()] for p in v}
    out += [f"Access: no role grants any of {repo}'s permissions: nobody could call it"
            for repo, line in sorted(apis.items())
            if mine.get(repo) in ROLES and line["permissions"] and not set(line["permissions"]) & granted]
    return out


def coder_instruction(hld: str, repo: str) -> str:
    line = parse(hld)["apis"].get(repo)
    if not line or line["problems"]:
        return ""
    return (f" {PATH}: audience {_short(repo)}; every endpoint you serve, each with one of "
            f"{line['permissions'] or ['public']} or `public`; calls {line['calls'] or []}. The template's middleware "
            "denies an endpoint missing from it, so list them all.")


def stub_file(hld: str, repo: str) -> str:
    """The access.yaml a stand-in coder writes: one endpoint per permission, the calls as approved."""
    line = parse(hld)["apis"].get(repo)
    if not line or line["problems"] or not line["permissions"]:
        return ""
    area = _short(repo)
    endpoints = {f"{'GET' if p.endswith('.read') else 'POST'} /api/v1/{area}/{p.replace('.', '/')}": p
                 for p in line["permissions"]}
    return yaml.safe_dump({"audience": area, "endpoints": {"GET /healthz": "public", **endpoints},
                           "calls": [_short(c) for c in line["calls"]]}, sort_keys=False)


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _file(text: str) -> dict | None:
    try:
        raw = yaml.safe_load(text or "")
    except yaml.YAMLError:
        return None
    return raw if isinstance(raw, dict) else None


def config_findings(text: str, line: dict, repo: str) -> list[str]:
    """One API's access.yaml against its approved line."""
    raw = _file(text)
    if raw is None:
        return [f"{PATH} is missing or isn't YAML: write it from the HLD's Access line"]
    out = []
    if raw.get("audience") != _short(repo):
        out.append(f"{PATH}: audience is {raw.get('audience')!r}, not {_short(repo)!r}")
    endpoints = _dict(raw.get("endpoints"))
    if not endpoints:
        out.append(f"{PATH} lists no endpoints: the middleware would deny them all")
    allowed = set(line["permissions"]) | {"public"}
    for ep, perm in sorted(endpoints.items()):
        if not _ENDPOINT.match(str(ep)):
            out.append(f"{PATH}: {ep!r} isn't 'METHOD /path'")
        if perm not in allowed:
            out.append(f"{PATH}: {ep} needs {perm!r}, which the HLD's Access line doesn't declare")
    calls = sorted(str(c) for c in raw.get("calls") or [])
    approved = sorted(_short(c) for c in line["calls"])
    if calls != approved:
        out.append(f"{PATH}: calls {calls}, the HLD approves {approved}")
    return out


def build_findings(github, hld: str, results: dict, roles: dict[str, str] | None = None) -> list[str]:
    """After the coder: each API branch's access.yaml stays within its approved line."""
    lines = {r: x for r, x in parse(hld)["apis"].items() if not x["problems"]}
    out = []
    for tid, r in sorted(results.items()):
        if r.get("role") not in ROLES or not r.get("branch") or r.get("repo") not in lines:
            continue
        try:
            text = github.get_file(repo=r["repo"], path=PATH, ref=r["branch"])
        except Exception:  # noqa: BLE001 - unreadable counts as missing
            text = ""
        out += [f"{tid}: {f}" for f in config_findings(text or "", lines[r["repo"]], r["repo"])]
    return out


def load_record(text: str) -> dict:
    """access/roles.yaml: the product's released APIs and roles.
      apis:  {<org>/<repo>: {permissions: [<area>.<verb>, ...], calls: [<org>/<repo>, ...]}}
      roles: {<Name>: [<area>.<verb>, ...]}
    Anything unreadable counts as nothing released."""
    raw = _file(text) or {}
    roles, apis = _dict(raw.get("roles")), _dict(raw.get("apis"))
    return {
        "roles": {str(k): sorted({str(p) for p in v if _PERM.match(str(p))})
                  for k, v in roles.items() if isinstance(v, list)},
        "apis": {str(k): {"permissions": sorted({str(p) for p in v.get("permissions") or [] if _PERM.match(str(p))}),
                          "calls": sorted({str(c) for c in v.get("calls") or []})}
                 for k, v in apis.items() if isinstance(v, dict)},
    }


def dump_record(record: dict) -> str:
    return yaml.safe_dump({"apis": {k: record["apis"][k] for k in sorted(record["apis"])},
                           "roles": {k: sorted(v) for k, v in sorted(record["roles"].items())}}, sort_keys=False)


def merged_record(record: dict | None, hld: str) -> dict:
    """The product's APIs and roles once this design is in. A role or an API only grows here: taking a
    permission away from people is a change of its own, reviewed in the governance repo."""
    record = record or {"apis": {}, "roles": {}}
    model = parse(hld)
    roles = {k: sorted(set(v)) for k, v in record.get("roles", {}).items()}
    for name, perms in model["roles"].items():
        roles[name] = sorted(set(roles.get(name, [])) | set(perms))
    apis = {k: {"permissions": sorted(v["permissions"]), "calls": sorted(v["calls"])}
            for k, v in record.get("apis", {}).items()}
    for repo, line in model["apis"].items():
        if line["problems"]:
            continue
        old = apis.get(repo, {"permissions": [], "calls": []})
        apis[repo] = {"permissions": sorted(set(old["permissions"]) | set(line["permissions"])),
                      "calls": sorted(set(old["calls"]) | set(line["calls"]))}
    return {"apis": apis, "roles": roles}


def propose_record(services, product_id: str, hld: str, *, feature_id: str) -> dict | None:
    """After release: the APIs and roles the design added or grew, as a pull request to the product's
    governance repo (access/roles.yaml). Its owners review it; merged, the onboarding screen offers them."""
    gov = services.settings.entry(product_id).governance
    src = services.governance.source
    sha = src.resolve(gov.org, gov.repo, gov.ref)
    current = load_record(src.read(gov.org, gov.repo, CATALOG, sha, optional=True) or "")
    new = merged_record(current, hld)
    if new == current:
        return None
    title = f"{feature_id}: roles"
    branch = f"valxel/{feature_id}-roles"
    changed = [f"- {k}: {', '.join(v)}" for k, v in sorted(new["roles"].items()) if current["roles"].get(k) != v]
    changed += [f"- API {k}: {', '.join(v['permissions'])}" for k, v in sorted(new["apis"].items())
                if current["apis"].get(k) != v]
    gh = services.github
    gh.put_file(repo=gov.full_name, branch=branch, path=CATALOG, content=dump_record(new), message=title)
    pr = gh.open_pr(repo=gov.full_name, branch=branch, title=title, files=[CATALOG], labels=["valxel", "access"],
                    body=f"Released {feature_id}. APIs and roles its design approved at G4:\n" + "\n".join(changed)
                    + "\n\nMerge to offer them on the product's onboarding screen.")
    return {"url": pr["url"], "files": [CATALOG]}


# --- the product's realm ------------------------------------------------------------------------------
RESOURCE_TYPE = "keycloak-realm"


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def realm_parameters(product_id: str, record: dict, hld: str) -> dict:
    """The product's realm once this design is in: every API's permissions and calls, and every role.
    A keycloak-realm Resource (platform-resources) turns them into Keycloak's own objects: a client per
    API, its permissions as client roles, each role a composite of them, and an audience mapper plus
    standard token exchange (RFC 8693) only on the clients allowed to call that API. Built from the
    whole product, not just this feature, so binding it never drops another feature's API."""
    merged = merged_record(record, hld)
    apis = [{"audience": _slug(_short(r)), "permissions": sorted(a["permissions"]),
             "calls": sorted(_slug(_short(c)) for c in a["calls"])}
            for r, a in sorted(merged["apis"].items())]
    roles = [{"name": k, "permissions": sorted(v)} for k, v in sorted(merged["roles"].items())]
    return {"realm": _slug(product_id), "apis": apis, "roles": roles}
