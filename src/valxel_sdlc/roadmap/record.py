"""The roadmap record: a product's goals, initiatives and releases, kept in its governance repo.

    roadmap/
      goals.yaml                    outcomes for a period: id, title, measure, period, metric (how the
                                    tool reads it: valxel_sdlc.outcomes), parent (later, for a
                                    portfolio goal the product goal rolls up to)
      initiatives/INI-CLN-1.md      one approved initiative per file
      releases/REL-CLN-1.md         one release per file: a launch group or a release train

Initiatives and releases are Markdown with YAML front matter, like ADRs: people read documents,
the tool reads data. They change through pull requests, which the pipeline opens when an
initiative is approved at its gate and when a release is created or completes.

Scope is the product, or the portfolio: a program (ADR 0016) is an initiative across a workspace's
domains, kept in its estate repo (valxel_sdlc.estate) rather than any product's:

    programs/ESTATE-PRG-1.md   scope: portfolio; its steps, waves, status and who approved it

Each domain's share is an ordinary initiative in that product's roadmap, naming its `program`.
"""

from __future__ import annotations

import re

import yaml

from ..agents.parse import section

HORIZONS = ("now", "next", "later")
SCOPES = ("product", "portfolio")
PROGRAM_STATUSES = ("proposed", "approved", "active", "done", "dropped", "rolled_back")
STEP_KINDS = ("change", "expand", "migrate", "contract")
INITIATIVE_STATUSES = ("proposed", "approved", "active", "done", "dropped")
RELEASE_MODELS = ("launch", "train")
SHIP_MODELS = (*RELEASE_MODELS, "each")  # an initiative's: each = every feature ships on its own
RELEASE_STATUSES = ("planned", "ready", "approved", "shipped", "cancelled")
_FRONT = re.compile(r"\A---\n(.*?)\n---\n?(.*)\Z", re.S)


def _split(text: str) -> tuple[dict, str] | None:
    m = _FRONT.match((text or "").replace("\r\n", "\n"))
    if not m:
        return None
    try:
        meta = yaml.safe_load(m.group(1)) or {}
    except yaml.YAMLError:
        return None
    return (meta, m.group(2)) if isinstance(meta, dict) and meta.get("id") else None



_MUST = re.compile(r"\s*\((?:must|must-have|must have)\)\s*$", re.IGNORECASE)
_NEEDS = re.compile(r"\s*\[needs:\s*([^\]]*)\]\s*$", re.IGNORECASE)


def candidate(line: str) -> dict | None:
    """One candidate bullet: '- Title (must): what it does [needs: Other title; Another]'. needs: the
    other candidates it builds on (T-106), so they're started first."""
    line = line.strip()
    if not line.startswith("- "):
        return None
    body = line[2:]
    needs: list[str] = []
    if m := _NEEDS.search(body):
        needs = [n.strip() for n in re.split(r"[;,]", m.group(1)) if n.strip() and n.strip().lower() != "none"]
        body = body[: m.start()]
    title, _, desc = body.partition(":")
    if not title.strip():
        return None
    return {"title": _MUST.sub("", title).strip(), "description": desc.strip(), "must": bool(_MUST.search(title)),
            "needs": needs}


def candidates(body: str) -> list[dict]:
    """'## Candidate features' bullets (see candidate)."""
    return [c for line in section(body, "Candidate features").splitlines() if (c := candidate(line))]


def parse_goals(text: str) -> list[dict]:
    raw = yaml.safe_load(text or "") or {}
    out = []
    for g in raw.get("goals") or []:
        if isinstance(g, dict) and g.get("id"):
            out.append({"id": str(g["id"]), "title": str(g.get("title") or ""), "measure": str(g.get("measure") or ""),
                        "period": str(g.get("period") or ""), "parent": str(g.get("parent") or ""),
                        "metric": g.get("metric")})  # checked by valxel_sdlc.outcomes.parse_metric
    return out


def parse_initiative(text: str, path: str = "") -> dict | None:
    sp = _split(text)
    if not sp:
        return None
    meta, body = sp
    horizon = str(meta.get("horizon") or "later").lower()
    status = str(meta.get("status") or "proposed").lower()
    model = str(meta.get("release_model") or "launch").lower()
    return {
        "id": str(meta["id"]), "title": str(meta.get("title") or ""), "goal": str(meta.get("goal") or ""),
        "horizon": horizon if horizon in HORIZONS else "later",
        "status": status if status in INITIATIVE_STATUSES else "proposed",
        "budget_usd": float(meta.get("budget_usd") or 0), "lanes": [str(x) for x in meta.get("lanes") or []],
        "release_model": model if model in SHIP_MODELS else "launch",
        "target_date": str(meta.get("target_date") or ""),
        "measure": str(meta.get("measure") or ""), "owner": str(meta.get("owner") or ""),
        "scope": str(meta.get("scope") or "product") if str(meta.get("scope") or "product") in SCOPES else "product",
        "program": str(meta.get("program") or ""),  # the portfolio program this initiative is a domain's share of
        "approved_by": str(meta.get("approved_by") or ""), "approved_at": str(meta.get("approved_at") or ""),
        # When the product council reviews whether its goal is moving (outcome loop, step 5).
        "review_by": str(meta.get("review_by") or ""),
        "outcome": section(body, "Outcome"), "candidates": candidates(body), "path": path,
        # What the plan bet on, checked at its review (valxel_sdlc.research).
        "assumptions": section(body, "Assumptions"),
    }


def render_initiative(i: dict, *, body: str = "") -> str:
    meta = {k: i.get(k) for k in ("id", "title", "goal", "horizon", "status", "budget_usd", "lanes", "release_model",
                                  "target_date", "measure", "owner", "scope", "program", "approved_by", "approved_at",
                                  "review_by")}
    meta = {k: v for k, v in meta.items() if v not in (None, "", [])}
    front = yaml.safe_dump(meta, sort_keys=False, allow_unicode=True).strip()
    if not body:
        body = (f"## Outcome\n\n{i.get('outcome') or i['title']}\n\n## Candidate features\n\n"
                + "\n".join(f"- {c['title']}: {c.get('description', '')}".rstrip(": ") for c in i.get("candidates", []))
                + "\n")
    return f"---\n{front}\n---\n# {i['id']}: {i['title']}\n\n{body.strip()}\n"


def parse_release(text: str, path: str = "") -> dict | None:
    sp = _split(text)
    if not sp:
        return None
    meta, body = sp
    model = str(meta.get("model") or "launch").lower()
    status = str(meta.get("status") or "planned").lower()
    return {
        "id": str(meta["id"]), "title": str(meta.get("title") or ""),
        "model": model if model in RELEASE_MODELS else "launch",
        "status": status if status in RELEASE_STATUSES else "planned",
        "target_date": str(meta.get("target_date") or ""), "features": [str(f) for f in meta.get("features") or []],
        "initiative": str(meta.get("initiative") or ""), "approved_by": str(meta.get("approved_by") or ""),
        "notes": section(body, "Release notes"), "path": path,
    }


def render_release(r: dict, *, notes: str = "", evidence: str = "") -> str:
    meta = {k: r.get(k) for k in ("id", "title", "model", "status", "target_date", "initiative", "features",
                                  "approved_by", "approved_at")}
    meta = {k: v for k, v in meta.items() if v not in (None, "", [])}
    front = yaml.safe_dump(meta, sort_keys=False, allow_unicode=True).strip()
    kind = "Launch group" if r["model"] == "launch" else "Release train"
    return (f"---\n{front}\n---\n# {r['id']}: {r['title']}\n\n{kind}.\n\n"
            f"## Release notes\n\n{notes.strip() or 'Written when the release is approved.'}\n"
            + (f"\n## Evidence\n\n{evidence.strip()}\n" if evidence.strip() else ""))


def update_initiative(text: str, changes: dict, review_line: str = "") -> str:
    """The initiative file with front-matter fields changed and a line added under '## Reviews'.
    Everything else in it stays as written."""
    m = _FRONT.match((text or "").replace("\r\n", "\n"))
    if not m:
        raise ValueError("The initiative record has no front matter")
    meta = yaml.safe_load(m.group(1)) or {}
    meta.update({k: v for k, v in changes.items() if v not in (None, "")})
    body = m.group(2).rstrip("\n")
    if review_line:
        if re.search(r"^## Reviews\s*$", body, re.M):
            head, _, rest = body.partition("## Reviews")
            nxt = re.search(r"^## ", rest, re.M)
            if nxt:
                body = head + "## Reviews" + rest[:nxt.start()].rstrip("\n") + f"\n- {review_line}\n\n" + rest[nxt.start():]
            else:
                body = head + "## Reviews" + rest.rstrip("\n") + f"\n- {review_line}"
        else:
            body += f"\n\n## Reviews\n\n- {review_line}"
    front = yaml.safe_dump(meta, sort_keys=False, allow_unicode=True).strip()
    return f"---\n{front}\n---\n{body}\n"


def parse_program(text: str, path: str = "") -> dict | None:
    """programs/<id>.md: a portfolio initiative across domains (scope: portfolio)."""
    sp = _split(text)
    if not sp:
        return None
    meta, body = sp
    status = str(meta.get("status") or "proposed").lower()
    steps = []
    for st in meta.get("steps") or []:
        if isinstance(st, dict) and st.get("id") and st.get("domain"):
            kind = str(st.get("kind") or "change").lower()
            steps.append({"id": str(st["id"]), "domain": str(st["domain"]),
                          "kind": kind if kind in STEP_KINDS else "change", "what": str(st.get("what") or ""),
                          **({"unaffected": dict(st["unaffected"])} if isinstance(st.get("unaffected"), dict) else {}),
                          "contract": str(st.get("contract") or ""), "needs": [str(n) for n in st.get("needs") or []]})
    return {"id": str(meta["id"]), "title": str(meta.get("title") or ""), "scope": "portfolio",
            "workspace": str(meta.get("workspace") or ""),
            "status": status if status in PROGRAM_STATUSES else "proposed", "steps": steps,
            "waves": [[str(x) for x in w] for w in meta.get("waves") or []],
            "children": {str(k): str(v) for k, v in (meta.get("children") or {}).items()},
            "owner": str(meta.get("owner") or ""), "approved_by": str(meta.get("approved_by") or ""),
            "approved_at": str(meta.get("approved_at") or ""), "outcome": section(body, "Outcome"), "path": path}


def render_program(prog: dict, *, body: str = "") -> str:
    meta = {k: prog.get(k) for k in ("id", "title", "workspace", "status", "owner", "approved_by", "approved_at")}
    meta = {"scope": "portfolio", **{k: v for k, v in meta.items() if v not in (None, "", [])}}
    meta["steps"] = [{k: v for k, v in st.items() if v not in (None, "", [])} for st in prog.get("steps") or []]
    if prog.get("waves"):
        meta["waves"] = prog["waves"]
    if prog.get("children"):
        meta["children"] = dict(prog["children"])
    front = yaml.safe_dump(meta, sort_keys=False, allow_unicode=True).strip()
    if not body:
        body = (f"## Outcome\n\n{prog.get('outcome') or prog['title']}\n\n## Steps\n\n"
                + "\n".join(f"- {st['id']} ({st['kind']}, {st['domain']}): {st.get('what', '')}"
                             + (f" [needs: {', '.join(st['needs'])}]" if st.get("needs") else "")
                             for st in prog.get("steps") or []) + "\n")
    return f"---\n{front}\n---\n# {prog['id']}: {prog['title']}\n\n{body.strip()}\n"


def program_path(program_id: str) -> str:
    """Where a program's record lives in its estate repo; its other documents go in programs/<id>/."""
    from ..estate import PROGRAMS_DIR

    return f"{PROGRAMS_DIR}/{program_id}.md"


def read_programs(services, workspace: str) -> dict:
    """A workspace's programs at its estate repo's current head (valxel_sdlc.estate)."""
    from ..estate import PROGRAMS_DIR, estate_of

    ptr = estate_of(services.settings, workspace)
    if ptr is None:
        return {"repo": "", "sha": "", "programs": []}
    src = services.governance.source
    sha = src.resolve(ptr.org, ptr.repo, ptr.ref)
    programs = []
    for path in src.list(ptr.org, ptr.repo, PROGRAMS_DIR, sha):
        prog = parse_program(src.read(ptr.org, ptr.repo, path, sha) or "", path) if path.endswith(".md") else None
        if prog:
            programs.append(prog)
    return {"repo": ptr.full_name, "sha": sha, "programs": programs}


ROADMAP_DIR = "roadmap"


def read_roadmap(services, product_id: str) -> dict:
    """The product's roadmap record at its governance repo's current head."""
    gov = services.settings.entry(product_id).governance
    src = services.governance.source
    sha = src.resolve(gov.org, gov.repo, gov.ref)
    goals = parse_goals(src.read(gov.org, gov.repo, f"{ROADMAP_DIR}/goals.yaml", sha, optional=True) or "")
    initiatives, releases = [], []
    for path in src.list(gov.org, gov.repo, f"{ROADMAP_DIR}/initiatives", sha):
        i = parse_initiative(src.read(gov.org, gov.repo, path, sha) or "", path) if path.endswith(".md") else None
        if i:
            initiatives.append(i)
    for path in src.list(gov.org, gov.repo, f"{ROADMAP_DIR}/releases", sha):
        r = parse_release(src.read(gov.org, gov.repo, path, sha) or "", path) if path.endswith(".md") else None
        if r:
            releases.append(r)
    return {"repo": gov.full_name, "sha": sha, "goals": goals, "initiatives": initiatives, "releases": releases}
