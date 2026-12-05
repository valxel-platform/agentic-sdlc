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

ROLES = ("provider", "mcp-server")  # repos that serve an API people's tokens reach: each checks its permissions
EDGE = ("bff", "mobile")  # where people sign in: a client of the realm whose tokens carry the APIs it calls
CALLERS = (*ROLES, *EDGE, "agent")  # repos with an Access line; an agent may also serve an API (permissions)
KINDS = {"bff": "web", "mobile": "mobile", "agent": "agent"}  # a client's kind in the realm; others: api
_KIND_NAMES = ("api", "web", "mobile", "agent")
PATH = "access.yaml"
CATALOG = "access/roles.yaml"
_PERM = re.compile(r"^[a-z][a-z0-9-]{0,30}\.[a-z][a-z0-9-]{0,30}$")
_REPO_LINE = re.compile(r"^- ([A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+)\s*:\s*(.+?)\s*$", re.MULTILINE)
_ROLE_LINE = re.compile(r"^- role ([A-Za-z][A-Za-z0-9 ._-]{0,60}?)\s*:\s*(.+?)\s*$", re.MULTILINE)
# 'METHOD /path', or an MCP server's tools: 'TOOL <name>'.
_ENDPOINT = re.compile(r"^((GET|POST|PUT|PATCH|DELETE) /\S*|TOOL [A-Za-z_][A-Za-z0-9_]{0,63})$")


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


def _serves(line: dict, role: str | None) -> bool:
    """An API others may call: a provider or MCP server, or an agent that checks permissions."""
    return role in ROLES or (role == "agent" and bool(line["permissions"]))


def _api_findings(apis: dict, mine: dict, record: dict) -> list[str]:
    out = [f"{repo} serves an API: say which permissions it checks under '## Access' "
           f"('- {repo}: permissions intake.read, intake.write; calls none')"
           for repo in sorted(r for r, role in mine.items() if role in ROLES and r not in apis)]
    out += [f"{repo} is where people sign in: say which APIs it calls under '## Access' "
            f"('- {repo}: calls <org>/<api>, ...'), so their tokens can reach them"
            for repo in sorted(r for r, role in mine.items() if role in EDGE and r not in apis)]
    for repo, line in sorted(apis.items()):
        role = mine.get(repo)
        if role not in CALLERS:
            out.append(f"Access: {repo} isn't an API, sign-in or agent repo in this design")
        out += [f"Access: {repo}: {p}" for p in line["problems"]]
        if role in ROLES and not line["permissions"]:
            out.append(f"Access: {repo} checks no permissions: every endpoint needs one, or is public")
        if role in EDGE and line["permissions"]:
            out.append(f"Access: {repo} is where people sign in, and the APIs it calls check permissions: "
                       "give it calls only")
        for target in line["calls"]:
            known = target in record["apis"] or (target in apis and _serves(apis[target], mine.get(target)))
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
            if _serves(line, mine.get(repo)) and line["permissions"] and not set(line["permissions"]) & granted]
    return out


def coder_instruction(hld: str, repo: str, role: str = "") -> str:
    line = parse(hld)["apis"].get(repo)
    if not line or line["problems"]:
        return ""
    short = _short(repo)
    if role in EDGE:
        return (f" Sign-in: this repo is the realm's client {short} (BFF_CLIENT_ID {short}; its secret is the "
                f"Secret {short}-keycloak, key clientSecret, which the realm makes). People's tokens carry the "
                f"audiences of {line['calls'] or []}: call those APIs with the person's token, never another.")
    what, var = ("every tool you serve ('TOOL <name>')", "MCP_AUDIENCE") if role == "mcp-server" else (
        "every endpoint you serve ('METHOD /path', {id} for a path segment)", "APP_AUDIENCE")
    return (f" {PATH}: audience {short}; {what}, each with one of "
            f"{line['permissions'] or ['public']} or `public`; calls {[_short(c) for c in line['calls']]}. The "
            f"template's middleware denies anything missing from it, so list them all. workload.yaml's "
            f"{var} is {short}.")


def stub_file(hld: str, repo: str) -> str:
    """The access.yaml a stand-in coder writes: one endpoint per permission, the calls as approved."""
    line = parse(hld)["apis"].get(repo)
    if not line or line["problems"] or not line["permissions"]:
        return ""
    area = _short(repo)
    endpoints = {f"{'GET' if p.endswith('.read') else 'POST'} /api/v1/{area}/{p.replace('.', '/')}": p
                 for p in line["permissions"]}
    return yaml.safe_dump({"audience": area, "endpoints": {"GET /api/v1/status": "public", **endpoints},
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
            out.append(f"{PATH}: {ep!r} isn't 'METHOD /path' (or 'TOOL <name>' on an MCP server)")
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
        out += [f"{tid}: {f}" for f in audience_findings(github, r["repo"], r["branch"])]
    return out


def audience_findings(github, repo: str, ref: str) -> list[str]:
    """workload.yaml's APP_AUDIENCE (MCP_AUDIENCE on an MCP server) is the API's client: otherwise its
    permissions are read for another API."""
    try:
        raw = _file(github.get_file(repo=repo, path="workload.yaml", ref=ref) or "") or {}
    except Exception:  # noqa: BLE001 - no workload.yaml: nothing to compare
        return []
    rows = _dict(raw.get("configurations")).get("env") or []
    return [f"workload.yaml: {e['name']} is {str(e.get('value'))!r}, not {_short(repo)!r} (access.yaml's audience)"
            for e in rows if isinstance(e, dict) and e.get("name") in ("APP_AUDIENCE", "MCP_AUDIENCE")
            and str(e.get("value")) != _short(repo)]


def load_record(text: str) -> dict:
    """access/roles.yaml: the product's released APIs and roles.
      apis:  {<org>/<repo>: {kind: api|web|mobile|agent, permissions: [<area>.<verb>, ...], calls: [<org>/<repo>, ...]}}
      roles: {<Name>: [<area>.<verb>, ...]}
    Anything unreadable counts as nothing released."""
    raw = _file(text) or {}
    roles, apis = _dict(raw.get("roles")), _dict(raw.get("apis"))
    return {
        "roles": {str(k): sorted({str(p) for p in v if _PERM.match(str(p))})
                  for k, v in roles.items() if isinstance(v, list)},
        "apis": {str(k): {"kind": str(v.get("kind") or "api") if str(v.get("kind") or "api") in _KIND_NAMES else "api",
                          "permissions": sorted({str(p) for p in v.get("permissions") or [] if _PERM.match(str(p))}),
                          "calls": sorted({str(c) for c in v.get("calls") or []})}
                 for k, v in apis.items() if isinstance(v, dict)},
    }


def dump_record(record: dict) -> str:
    return yaml.safe_dump({"apis": {k: record["apis"][k] for k in sorted(record["apis"])},
                           "roles": {k: sorted(v) for k, v in sorted(record["roles"].items())}}, sort_keys=False)


def merged_record(record: dict | None, hld: str, roles_of: dict[str, str] | None = None) -> dict:
    """The product's APIs and roles once this design is in. A role or an API only grows here: taking a
    permission away from people is a change of its own, reviewed in the governance repo. `roles_of`
    (repo -> its role) says what kind of client each new line is: an API, a sign-in client, an agent."""
    record = record or {"apis": {}, "roles": {}}
    model = parse(hld)
    roles = {k: sorted(set(v)) for k, v in record.get("roles", {}).items()}
    for name, perms in model["roles"].items():
        roles[name] = sorted(set(roles.get(name, [])) | set(perms))
    apis = {k: {"kind": v.get("kind", "api"), "permissions": sorted(v["permissions"]), "calls": sorted(v["calls"])}
            for k, v in record.get("apis", {}).items()}
    for repo, line in model["apis"].items():
        if line["problems"]:
            continue
        old = apis.get(repo, {"kind": KINDS.get((roles_of or {}).get(repo, ""), "api"), "permissions": [], "calls": []})
        apis[repo] = {"kind": old["kind"], "permissions": sorted(set(old["permissions"]) | set(line["permissions"])),
                      "calls": sorted(set(old["calls"]) | set(line["calls"]))}
    return {"apis": apis, "roles": roles}


def roles_of(services, product_id: str) -> dict[str, str]:
    """repo -> its role, for the product's repos (what kind of client each Access line is)."""
    try:
        return {r.name: r.role for r in services.settings.entry(product_id).repos}
    except Exception:  # noqa: BLE001 - unknown product: every line counts as an API
        return {}


def propose_record(services, product_id: str, hld: str, *, feature_id: str) -> dict | None:
    """After release: the APIs and roles the design added or grew, as a pull request to the product's
    governance repo (access/roles.yaml). Its owners review it; merged, the onboarding screen offers them."""
    gov = services.settings.entry(product_id).governance
    src = services.governance.source
    sha = src.resolve(gov.org, gov.repo, gov.ref)
    current = load_record(src.read(gov.org, gov.repo, CATALOG, sha, optional=True) or "")
    new = merged_record(current, hld, roles_of(services, product_id))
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


def realm_parameters(product_id: str, record: dict, hld: str, roles: dict[str, str] | None = None) -> dict:
    """The product's realm once this design is in, for the whole product (binding it never drops
    another feature's client). A keycloak-realm Resource (platform-resources) turns it into Keycloak's
    own objects:

      apis   a confidential client per API (and per agent), its permissions as client roles, and
             standard token exchange (RFC 8693) with an audience mapper only for the APIs it may call;
      apps   where people sign in: a web app's BFF (a confidential client, code flow with PKCE) or a
             mobile app (a public client with PKCE), with an audience mapper for each API it calls,
             so people's tokens reach exactly those APIs. A mobile app's tokens also carry the BFF
             it goes through. Redirect addresses differ per environment: the pipeline sets them on
             each binding once the BFF is deployed there (`redirect_configs`);
      roles  each of the product's roles, a composite of API permissions."""
    merged = merged_record(record, hld, roles)
    apis, apps = [], []
    bffs = sorted(_slug(_short(r)) for r, a in merged["apis"].items() if a["kind"] == "web")
    for repo, a in sorted(merged["apis"].items()):
        calls = sorted(_slug(_short(c)) for c in a["calls"])
        if a["kind"] in ("web", "mobile"):
            apps.append({"client": _slug(_short(repo)), "kind": a["kind"],
                         "calls": sorted(set(calls) | (set(bffs) if a["kind"] == "mobile" else set()))})
        else:
            apis.append({"audience": _slug(_short(repo)), "permissions": sorted(a["permissions"]), "calls": calls})
    roles_out = [{"name": k, "permissions": sorted(v)} for k, v in sorted(merged["roles"].items())]
    return {"realm": _slug(product_id), "apis": apis, "apps": apps, "roles": roles_out}


def client_of(repo: str) -> str:
    """A repo's client id in the product's realm."""
    return _slug(_short(repo))


SIGN_IN_PATH = "/login/oauth2/code/keycloak"  # the BFF template's callback (Spring's, registration keycloak)


def redirect_configs(params: dict, urls: dict[str, str]) -> dict:
    """The realm binding's per-environment settings: each web app's sign-in and sign-out addresses,
    from its BFF's address in that environment ({client: url}). A web app whose BFF isn't deployed
    there yet gets none, so nobody can sign in through it, rather than a guessed address."""
    out = {}
    for app in params.get("apps") or []:
        url = (urls.get(app["client"]) or "").rstrip("/")
        if app["kind"] == "web" and url.startswith("https://"):
            out[app["client"]] = {"redirectUris": [url + SIGN_IN_PATH], "postLogoutRedirectUris": [url + "/*"],
                                  "webOrigins": [url]}
    return {"apps": out}
