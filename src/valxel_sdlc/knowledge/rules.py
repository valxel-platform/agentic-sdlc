"""Business rules and terms (ADR 0019, section 2): what the business requires, whatever the implementation.

A PRD states them, the gate that approves the spec approves them, the catalog carries them while the
feature is in flight, and the release writes them to the product's governance repo:

    rules/BR-<feature id>-<n>.yaml     one rule per file; never rewritten to mean something else
    glossary.yaml                      terms: [{term, meaning, feature, aliases, records}]: `aliases` are the other
                                       names people use for it, `records` the ids of what it is about (ADR 0021, 6)
"""

from __future__ import annotations

import hashlib
import re
import textwrap

import yaml

from ..agents.parse import parse_acs, parse_nfrs, section
from ..duplicates import similarity, spoken

STATUSES = ("in_force", "superseded", "retired")
_ID = r"BR-[A-Z0-9]+(?:-[A-Z0-9]+)*"
_RULE = re.compile(rf"^({_ID})\s*:\s*(.+)$")
_CRITERIA = re.compile(r"\s*\(((?:AC|NFR)-\d+(?:\s*(?:,|and)\s*(?:AC|NFR)-\d+)*)\)")
_SUPERSEDES = re.compile(rf"[.;,]?\s*\bSupersedes\s+({_ID}(?:\s*(?:,|and)\s*{_ID})*)", re.I)
_WHY = re.compile(r"^\s+(?:-\s*)?why:\s*(.+)$", re.I)
_BEHIND = re.compile(r"\b(?:ADR-[A-Z0-9]+(?:-[A-Z0-9]+)*|[A-Z][A-Z0-9]*-INC-\d+)\b")
RULES = "Business rules (approved: keep to them; only a PRD's Business rules can supersede one)"
TERMS = "Terms (approved: use them with these meanings)"
NAMES = ("aliases", "records")  # what a term may also carry
_NAMES = re.compile(r"^\s+(?:-\s*)?(also|records):\s*(.+)$", re.I)
MAX_STATEMENT = 300  # its id and statement are always in the prompt of work it binds


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def parse_rule(text: str, path: str) -> dict:
    """A rule file as data; `repos` are the ones it binds, its owner's with them. Raises ValueError when it
    can't be relied on: a rule nobody can read is reported, never skipped."""
    from . import owners

    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ValueError(f"not valid YAML: {exc}") from exc
    if not isinstance(raw, dict) or not raw.get("id") or not raw.get("statement"):
        raise ValueError("needs an id and a statement")
    if raw.get("status") not in STATUSES:
        raise ValueError(f"status must be one of {', '.join(STATUSES)}")
    if str(raw["id"]) != path.rsplit("/", 1)[-1].rsplit(".", 1)[0]:
        raise ValueError(f"its id is {raw['id']}, not its file's name")
    applies = raw.get("applies_to") or {}
    if not isinstance(applies, dict):
        raise ValueError("applies_to must name its owner, capabilities or repos")
    owner = str(applies.get("owner") or "")
    if owner and not owners.valid(owner):
        raise ValueError(f"owner {owner!r} must be a component (<org>/<repo>), domain:<id> or product")
    many = {k: [str(x) for x in v or []] for k, v in (
        ("repos", applies.get("repos")), ("capabilities", applies.get("capabilities")),
        ("verified_by", raw.get("verified_by")),
        ("motivated_by", raw.get("motivated_by")), ("supersedes", raw.get("supersedes")))}
    many["repos"] = owners.reach(owner, many["repos"])
    approved = raw.get("approved")
    return {"id": str(raw["id"]), "owner": owner, "statement": str(raw["statement"]), "why": str(raw.get("why") or ""),
            "approved": {k: str(v) for k, v in approved.items()} if isinstance(approved, dict) else {},
            "status": raw["status"], "feature": str(raw.get("feature") or ""), **many,
            "superseded_by": str(raw.get("superseded_by") or ""), "path": path, "digest": digest(text)}


def parse_glossary(text: str) -> list[dict]:
    """glossary.yaml's terms. Raises ValueError when it isn't one."""
    try:
        raw = yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        raise ValueError(f"not valid YAML: {exc}") from exc
    rows = raw.get("terms") or [] if isinstance(raw, dict) else None
    if not isinstance(rows, list) or any(not isinstance(t, dict) or not t.get("term") or not t.get("meaning")
                                         for t in rows):
        raise ValueError("needs 'terms:', each with a term and a meaning")
    if any(not isinstance(t.get(k) or [], list) for t in rows for k in NAMES):
        raise ValueError("a term's aliases and records must be lists")
    out: list[dict] = [{"term": str(t["term"]), "meaning": str(t["meaning"]), "feature": str(t.get("feature") or ""),
            **{k: [str(x) for x in t[k]] for k in NAMES if t.get(k)}} for t in rows]
    if len({(t["term"].casefold(), t["meaning"]) for t in out}) != len({t["term"].casefold() for t in out}):
        raise ValueError("a term has two meanings")
    return out


def _terms(doc: str) -> tuple[list[dict], list[str]]:
    out: list[dict] = []
    bad = []
    last: dict = {}  # the term the lines under it add to; a throwaway for one that isn't kept
    for line in section(doc, "Terms").splitlines():
        if more := _NAMES.match(line):
            last["records" if more[1].lower() == "records" else "aliases"] = [
                x.strip() for x in more[2].split(",") if x.strip()]
        if not line.startswith("- "):
            continue
        body, last = line[2:].strip(), {}
        term, meaning = (x.strip() for x in (body.partition(":")[0], body.partition(":")[2]))
        if term.lower() == "none" or (term.casefold(), meaning) in {(t["term"].casefold(), t["meaning"]) for t in out}:
            continue
        if term and meaning:
            last |= {"term": term, "meaning": meaning}
            out.append(last)
        else:
            bad.append(body)
    return out, bad


def parse(doc: str) -> dict:
    """What a PRD (or a product brief) says under Business rules and Terms."""
    out: dict = {"rules": [], "relies_on": [], "none": "", "bad": [], "terms": [], "bad_terms": []}
    # A typographic hyphen in an id ('BR\u2011CLN\u20111') is a hyphen.
    for line in section(doc, "Business rules").replace("\u2010", "-").replace("\u2011", "-").splitlines():
        if (why := _WHY.match(line)) and out["rules"]:
            out["rules"][-1] |= {"why": why[1].strip(), "motivated_by": _BEHIND.findall(why[1])}
        if not line.startswith("- "):
            continue
        body = line[2:].strip()
        if m := _RULE.match(body):
            old = [i for g in _SUPERSEDES.findall(m[2]) for i in re.findall(_ID, g)]
            cited = [i for g in _CRITERIA.findall(m[2]) for i in re.findall(r"(?:AC|NFR)-\d+", g)]
            said = _CRITERIA.sub("", _SUPERSEDES.sub("", m[2])).strip()
            out["rules"].append({"id": m[1], "statement": said, "criteria": cited, "supersedes": old,
                                 "why": "", "motivated_by": []})
        elif body.lower().startswith("relies on") and (ids := re.findall(_ID, body)):
            out["relies_on"] += ids
        elif none := re.match(r"none\b[\s:.-]*(.*)$", body, re.I):
            out["none"] = none[1].strip() or "?"
        else:
            out["bad"].append(body)
    out["terms"], out["bad_terms"] = _terms(doc)
    return out


# --------------------------------------------------------------------------- what the pack holds


def recorded(pack: dict) -> dict[str, dict]:
    """The product's own rules in Git, whatever their status."""
    return {r["id"]: r for r in (pack.get("architecture") or {}).get("rules") or []}


def _flying(pack: dict, but: str) -> list[dict]:
    """What approved features haven't released yet (`but`: leave this one out). A stopped feature's go."""
    gone = {f["feature_id"] for f in (pack.get("features") or {}).get("features") or [] if f["status"] == "stopped"}
    return [e for e in (pack.get("capabilities") or {}).get("rules") or [] if e["feature"] not in {*gone, but}]


def known(pack: dict, but: str = "") -> dict[str, dict]:
    """Every rule an agent may meet: approved and in flight, the lanes this product depends on, and its own
    record, which wins: once a rule is in Git, Git says what it is."""
    lanes = ((pack.get("architecture") or {}).get("dependencies") or {}).values()
    return {**{r["id"]: r for e in _flying(pack, but) for r in e.get("rules") or []},
            **{r["id"]: {**r, "elsewhere": True} for d in lanes for r in d.get("rules") or []
               if r["status"] == "in_force"},
            **recorded(pack)}


def terms(pack: dict, but: str = "") -> dict[str, dict]:
    return {t["term"].casefold(): t for t in
            [*(t for e in _flying(pack, but) for t in e.get("terms") or []),
             *((pack.get("architecture") or {}).get("terms") or [])]}


def binding(pack: dict, but: str = "") -> list[dict]:
    return [r for r in known(pack, but).values() if r["status"] in ("in_force", "approved")]


def note(r: dict) -> str:
    if r["status"] == "approved":
        return f"approved, in flight: {r.get('feature', '')}"
    return r["status"].replace("_", " ") + (f" by {r['superseded_by']}" if r.get("superseded_by") else "")


def closest(rules: list[dict], title: str, description: str) -> list[dict]:
    return sorted(rules, key=lambda r: similarity(title, description, r["statement"], r.get("why") or ""),
                  reverse=True)


def render(pack: dict) -> list[str]:
    """The rules and terms for a prompt, while the selector is off."""
    out = [f"- {r['id']} ({note(r)}): {r['statement']}" for r in sorted(binding(pack), key=lambda r: r["id"])]
    words = [f"- {t['term']}: {t['meaning']}" for t in terms(pack).values()]
    return [*([f"\n## {RULES}", *out] if out else []), *([f"\n## {TERMS}", *words] if words else [])]


def for_critic(pack: dict, shown: set[str], ctx: dict, room: int = 6000) -> str:
    """The rules a PRD's critic must hold it to that its writer wasn't shown, the closest first."""
    rest = closest([r for r in binding(pack, ctx.get("feature_id", "")) if r["id"] not in shown],
                   ctx.get("title", ""), ctx.get("description", ""))
    lines: list[str] = []
    for r in rest:
        line = f"- {r['id']} ({note(r)}): {' '.join(r['statement'].split())}"
        room -= len(line) + 1
        if room < 0:
            break
        lines.append(line)
    more = len(rest) - len(lines)
    return "\n".join(["Business rules in force the writer wasn't shown:", *lines,
                      *([f"({more} more don't fit)"] if more else [])]) if lines else ""


# --------------------------------------------------------------------------- checks


def problems(prd: str, pack: dict, feature_id: str) -> list[str]:
    """What keeps a PRD's rules from being recorded as they stand. Whether the PRD contradicts a rule is the
    critic's and the approver's to judge."""
    if not section(prd, "Business rules"):
        return ["PRD has no '## Business rules' section: list the rules this feature sets, changes or relies on, "
                "or '- None: <why>'"]
    said = parse(prd)
    form = f"'- BR-{feature_id}-1: <rule> (AC-1)', '- Relies on BR-...' or '- None: <why>'"
    out = [f"Business rules: {b!r} isn't in the form {form}" for b in said["bad"]]
    if said["none"] == "?" or not (said["none"] or said["rules"] or said["relies_on"] or said["bad"]):
        out.append(f"Business rules: say which rules apply, or why none do ({form})")
    return out + _new(prd, said, pack, feature_id) + _cited(said, pack, feature_id) + _defined(said, pack, feature_id)


def _new(prd: str, said: dict, pack: dict, feature_id: str) -> list[str]:
    out, criteria, used = [], {**parse_acs(prd), **parse_nfrs(prd)}, set(recorded(pack))
    for r in said["rules"]:
        i = r["id"]
        if not re.fullmatch(rf"BR-{re.escape(feature_id)}-\d+", i):
            out.append(f"{i}: number a new rule BR-{feature_id}-<n>; to use an existing one, write 'Relies on {i}'")
        elif i in used:
            out.append(f"{i} is already used: a rule's id is never reused")
        used.add(i)
        if not re.search(r"\w", r["statement"]):
            out.append(f"{i} says nothing: state the rule before its criterion")
        if not r["criteria"]:
            out.append(f"{i} names no criterion: end it with the one that shows it holds, '(AC-1)'")
        out += [f"{i} cites {c}, which the PRD doesn't have" for c in r["criteria"] if c not in criteria]
        if len(r["statement"]) > MAX_STATEMENT:
            out.append(f"{i} is {len(r['statement'])} characters: state one rule in under {MAX_STATEMENT}")
    return out


def _cited(said: dict, pack: dict, feature_id: str) -> list[str]:
    out, theirs = [], known(pack, feature_id)
    for verb, i in [*(("Relies on", i) for i in said["relies_on"]),
                    *(("Supersedes", i) for r in said["rules"] for i in r["supersedes"])]:
        old = theirs.get(i)
        if not old:
            out.append(f"{verb} {i}, which is not in the product's rules")
        elif old["status"] in ("superseded", "retired"):
            out.append(f"{verb} {i}, which is {note(old)}: use the rule in force")
        elif verb == "Supersedes" and old.get("elsewhere"):
            out.append(f"Supersedes {i}, another product's rule: only that product can change it")
    return out


def _defined(said: dict, pack: dict, feature_id: str) -> list[str]:
    have, out = terms(pack, feature_id), [f"Terms: {b!r} isn't in the form '- <term>: <meaning>'"
                                          for b in said["bad_terms"]]
    for t in said["terms"]:
        old = have.setdefault(t["term"].casefold(), t)  # so two meanings in this PRD clash too
        if old["meaning"] != t["meaning"]:
            out.append(f"Terms: '{t['term']}' already means '{old['meaning']}': use it with that meaning, or "
                       "choose another word")
        elif any(set(t.get(k) or ()) - set(old.get(k) or ()) for k in NAMES):
            out.append(f"Terms: '{t['term']}' is already in the glossary: add its other names or records there "
                       "(glossary.yaml), not in this PRD")
        if gone := [i for i in t.get("records") or () if i not in _ids(pack)]:
            out.append(f"Terms: '{t['term']}' is about {', '.join(gone)}, which the product doesn't have")
    return out


def _ids(pack: dict) -> set[str]:
    """The ids a term may point at: rules, decisions and capabilities."""
    caps = pack.get("capabilities") or {}
    return {*known(pack), *(a["id"] for a in (pack.get("architecture") or {}).get("adrs") or []),
            *(c["id"] for k in ("live", "in_design") for c in caps.get(k) or [])}


def means(pack: dict, asked: str) -> list[dict]:
    """The terms a request uses, by any of their names. A name two terms share says neither: guessing would bring in
    the wrong one's records."""
    whose: dict[str, list[dict]] = {}  # each phrase of the request that is a name, and the terms it names
    for t in terms(pack).values():
        for phrase in {p for name in (t["term"], *(t.get("aliases") or ())) for p in spoken(asked, name)}:
            whose.setdefault(phrase, []).append(t)
    found = [ts[0] for ts in whose.values() if len(ts) == 1]
    return list({t["term"].casefold(): t for t in found}.values())


def basis(prd: str, pack: dict) -> dict[str, str]:
    """The exact text of each recorded rule the PRD replaces, as its writer and critic read it."""
    have = recorded(pack)
    return {i: have[i]["digest"] for r in parse(prd)["rules"] for i in r["supersedes"] if i in have}


def view(prd: str, pack: dict, state) -> dict:
    """For the approver of a spec: approving it approves these rules."""
    said, fid = parse(prd), state["feature_id"]
    theirs = known(pack, fid)

    def row(i: str) -> dict:
        r = theirs.get(i)
        return {"id": i, "statement": r["statement"] if r else "", "note": note(r) if r else "not in the record"}

    cited = {*said["relies_on"], *(i for r in said["rules"] for i in r["supersedes"])}
    near = closest([r for r in binding(pack, fid) if r["id"] not in cited], state["title"],
                   state.get("description") or "")
    return {"new": [{**r, "supersedes": [row(i) for i in r["supersedes"]]} for r in said["rules"]],
            "relies_on": [row(i) for i in said["relies_on"]], "terms": said["terms"], "none": said["none"],
            "closest": [row(r["id"]) for r in near[:8]], "more": max(0, len(near) - 8),
            "problems": problems(prd, pack, fid) if "rules" in (pack.get("architecture") or {}) else [],
            "unread": unread(pack),
            # Approving without having read these takes saying so, whatever the selector (engine.decide).
            "must_accept": sorted({*unread_sources(pack), *((state.get("rules") or {}).get("unread") or [])})}


def unread_sources(pack: dict) -> list[str]:
    """Which sources of the rules couldn't be read, named as the knowledge selector names them."""
    arch = pack.get("architecture") or {}
    return [k for k in ("architecture", "capabilities") if k in (pack.get("errors") or {})] + [
        f"architecture record {u['path']}" for u in arch.get("unreadable") or []]


def unread(pack: dict) -> list[str]:
    arch = pack.get("architecture") or {}
    failed = {k: v for k, v in (pack.get("errors") or {}).items() if k in ("architecture", "capabilities")}
    return [*(f"{k}: {v}" for k, v in failed.items()),
            *(f"{u['path']}: {u['error']}" for u in arch.get("unreadable") or [])]


# --------------------------------------------------------------------------- files


def _yaml(data: dict) -> str:
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=110)


def render_rule(r: dict, *, feature_id: str, capabilities: list[str], repos: list[str], approved: dict,
                owner: str = "") -> str:
    """`repos`: with an owner, the others that must keep it too."""
    applies = {k: v for k, v in (("owner", owner), ("capabilities", capabilities), ("repos", repos)) if v}
    return _yaml({"id": r["id"], "status": "in_force", "statement": r["statement"],
                  **({"why": r["why"]} if r.get("why") else {}), **({"area": r["area"]} if r.get("area") else {}),
                  **({"applies_to": applies} if applies else {}),
                  **({"verified_by": [f"{feature_id}/{c}" for c in r["criteria"]]} if r.get("criteria") else {}),
                  **({"motivated_by": r["motivated_by"]} if r.get("motivated_by") else {}),
                  **({"feature": feature_id} if feature_id else {}), "approved": approved,
                  "supersedes": r.get("supersedes") or [], "superseded_by": ""})


def same(approved: str, path: str, have: dict) -> bool:
    """Whether the recorded rule is the approved one. A later feature may have superseded it since."""
    ours = parse_rule(approved, path)
    return all(ours[k] == have[k] for k in ours if k not in ("digest", "path", "status", "superseded_by"))


def mark_superseded(text: str, by: str) -> str:
    """The rule file, superseded. Indented, so that it shares no line with the file it replaces: git then
    can't merge it cleanly with any other change to that file, however far apart the edits are."""
    body = _yaml({**yaml.safe_load(text), "status": "superseded", "superseded_by": by})
    return f"# Superseded by {by}\n" + textwrap.indent(body, "  ")


def always_conflicts(old: str, new: str) -> bool:
    """Whether git refuses to merge `new` with any other change to `old`: they have no line in common."""
    return not set(old.splitlines()) & set(new.splitlines())


def render_glossary(rows: list[dict]) -> str:
    return _yaml({"terms": [{k: v for k, v in t.items() if v} for t in rows]})
