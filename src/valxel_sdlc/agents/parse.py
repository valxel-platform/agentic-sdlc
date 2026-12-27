"""Parsers for the structured sections agents write; shared by templates and evaluators."""

from __future__ import annotations

import json
import re

from ..repo_roles import ROLE_PATTERN

# '- AC-1 (G1): Given ...' (the goal it serves, in brackets, is optional for older documents)
_AC = re.compile(r"^- (AC-\d+)(?:\s*\(([^)]*)\))?:\s*(.+)$", re.M)
# '- NFR-1 (performance, G1): <measurable target>'
_NFR = re.compile(r"^- (NFR-\d+)\s*\(\s*([a-z][a-z -]*?)\s*(?:,\s*(G\d+)\s*)?\):\s*(.+)$", re.M)
NFR_KINDS = ("performance", "availability", "reliability", "scalability", "security", "privacy",
             "accessibility", "compliance", "usability", "maintainability", "observability", "other")
# '- TC-1 (AC-1, error): <what it checks> -> TASK-1 tests/test_x.py::test_name'
_CASE = re.compile(r"^- (TC-\d+)\s*\(\s*((?:AC|NFR)-\d+)\s*,\s*([a-z][a-z -]*?)\s*"
                   r"(?:,\s*([a-z][a-z -]*?)\s*)?\):\s*(.+?)\s*->\s*(.+?)\s*$", re.M)
CASE_KINDS = ("happy", "error", "edge", "permission", "dependency", "data", *NFR_KINDS)
# Where a case runs, from smallest to whole: a level that doesn't fit its test reference is a finding.
CASE_LEVELS = ("unit", "contract", "integration", "acceptance", "suite", "manual")
LEVELS_BY_VIA = {"test": ("unit", "contract", "integration"), "acceptance": ("acceptance",),
                 "suite": ("suite",), "manual": ("manual",)}
_DEFER = re.compile(r"^- ((?:AC|NFR)-\d+)\s*->\s*deferred\s*:\s*(.*?)\s*$", re.M | re.I)
_KIND = r"(?:\s+as\s+[a-z][a-z0-9-]*)?"  # a new kind of component's name: '(new: event-worker as model-scorer)'
_REPO = re.compile(r"^- ([A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+) \((?:new:\s*)?(" + ROLE_PATTERN + r")" + _KIND
                   + r"\)\s*$", re.M)
_TRACE = re.compile(r"^- ((?:AC|NFR)-\d+) -> (TASK-\d+)(?: / (\S+))?\s*$", re.M)
_JSON_BLOCK = re.compile(r"```json\n(.*?)\n```", re.S)


def section(text: str, heading: str) -> str:
    """Body of a '## heading' section, up to the next '## ' heading, with its lists tidied (tidy).

    The heading matches whatever its case, with a number in front ('## 3. Acceptance criteria'),
    bold, or a colon after it, since models and people write all of these. Of a heading written
    twice this is the first: a reader keyed by id would let the second replace it (see sections)."""
    return next(iter(sections(text, heading)), "")


def sections(text: str, heading: str) -> list[str]:
    """The body of every section with this heading, for a reader that compares what they say."""
    pattern = rf"^##[ \t]+(?:\d+[.)][ \t]*)?(?:\*\*|__)?{re.escape(heading)}(?:\*\*|__)?[ \t]*:?[ \t]*$(.*?)(?=^##[ \t]|\Z)"
    return [tidy(m.group(1).strip()) for m in re.finditer(pattern, text or "", re.M | re.S | re.I)]


_MARKER = re.compile(r"^ {0,3}(?:[-*+\u2022]|\d{1,3}[.)])[ \t]+")
_WRAPPED = re.compile(r"^(\*\*|__)(.+?)\1(.*)$")
_ARROW = re.compile(r"[ \t]*(?:\u2192|\u27f6|=>|[\u2013\u2014]>|-{2,}>)[ \t]*")
_ID_DASH = re.compile(r"\b(AC|NFR|TC|TASK|GOAL|ADR|REQ)[\u2010\u2011\u2012\u2013\u2014](?=\w)")
_TICKED = re.compile(r"`([^`\s]+)`")


def tidy(body: str) -> str:
    """List items written the ways Markdown allows, as the '- ' items the parsers read.

    A line that is a list item at the top level ('* x', '+ x', '\u2022 x', '1. x', up to three spaces
    in) becomes '- x'. In an item, emphasis around its start ('**AC-1** (G1): ...' or
    '**AC-1 (G1):** ...') goes, typographic arrows become '->', a typographic dash in an id
    ('AC\u20111') becomes '-', backticks around a single token ('`org/repo`') go, and curly quotes
    become straight ones. Other lines, items nested deeper and code blocks are left as they are."""
    out, fenced = [], False
    for line in body.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        m = None if fenced else _MARKER.match(line)
        if not m:
            out.append(line)
            continue
        item = line[m.end():].strip()
        if w := _WRAPPED.match(item):
            item = (w.group(2) + w.group(3)).strip()
        item = _ARROW.sub(" -> ", item)
        item = _ID_DASH.sub(r"\1-", item)
        item = _TICKED.sub(r"\1", item)
        item = item.replace("\u201c", '"').replace("\u201d", '"').replace("\u2018", "'").replace("\u2019", "'")
        out.append("- " + item)
    return "\n".join(out)


def split_sections(text: str) -> tuple[str, list[tuple[str, str]]]:
    """The text before the first '## ' heading, and each section as (heading, full text)."""
    parts = re.split(r"(?m)^(?=## )", text or "")
    head = parts[0] if parts and not parts[0].startswith("## ") else ""
    return head, [(p.splitlines()[0][3:].strip(), p) for p in parts if p.startswith("## ")]


def merge_sections(previous: str, revision: str) -> str:
    """The previous document with the revision's sections in place: a section with the same
    heading is replaced, a new one is added at the end, and the rest is kept as it was. A revision
    that starts with a '# ' title replaces the text before the first section too."""
    head, old = split_sections(previous)
    new_head, new = split_sections(revision)
    if not new:  # not sections at all: the whole document again
        return revision
    replaced = dict(new)
    out = [new_head if new_head.lstrip().startswith("# ") else head]
    out += [replaced.pop(h, body) for h, body in old]
    out += [body for h, body in new if h in replaced]
    return "\n\n".join(p.strip("\n") for p in out if p.strip()) + "\n"


def bullets(text: str) -> list[str]:
    return [ln[2:].strip() for ln in text.splitlines() if ln.startswith("- ")]


def parse_acs(prd: str) -> dict[str, str]:
    return {ac: text for ac, _, text in _AC.findall(section(prd, "Acceptance criteria"))}


def parse_ac_goals(prd: str) -> dict[str, list[str]]:
    """Each criterion's goals, from '- AC-1 (G1): ...' ('(G1, G2)' for several)."""
    return {ac: re.findall(r"\bG\d+\b", goals or "") for ac, goals, _ in _AC.findall(section(prd, "Acceptance criteria"))}


def parse_nfrs(prd: str) -> dict[str, dict]:
    """'## Non-functional requirements' lines: id -> {kind, goal, text}."""
    return {n: {"kind": kind.strip(), "goal": goal or "", "text": text.strip()}
            for n, kind, goal, text in _NFR.findall(section(prd, "Non-functional requirements"))}


def parse_cases(plan: str) -> list[dict]:
    """'## Test cases' lines: '- TC-1 (AC-1, happy[, level]): what -> test'. The level is unit,
    contract or integration for a repo's own test (unit when not given), acceptance, suite or manual.
    The test reference after '->' is one of:
    'TASK-1 <path>::<test name>' (a test in that task's repo), 'acceptance <file> "<title>"' (the
    product's acceptance repo), 'suite <name>' (a quality suite: performance, perf-smoke, sast, ...),
    or 'manual: <why>' (a check people do; it needs an override at G6)."""
    out = []
    for cid, req, kind, level, what, ref in _CASE.findall(section(plan, "Test cases")):
        case = {"id": cid, "req": req, "kind": kind.strip(), "level": level.strip(), "what": what, "ref": ref,
                "via": "unknown"}
        if m := re.match(r"^(TASK-\d+)\s+(\S+?)::(\S+)$", ref):
            case.update(via="test", task=m.group(1), file=m.group(2), test=m.group(3))
        elif m := re.match(r'^acceptance\s+(\S+)(?:\s+"([^"]+)")?$', ref):
            case.update(via="acceptance", file=m.group(1), test=m.group(2) or "")
        elif m := re.match(r"^suite\s+([\w./-]+)$", ref):
            case.update(via="suite", suite=m.group(1))
        elif m := re.match(r"^manual\s*:\s*(.+)$", ref):
            case.update(via="manual", why=m.group(1))
        # No level written: the smallest the reference allows ('TASK-n ...' is a unit test).
        case["level"] = case["level"] or (LEVELS_BY_VIA.get(case["via"]) or ("",))[0]
        out.append(case)
    return out


def parse_critical_acs(prd: str) -> list[str]:
    """Criteria the spec marks critical ('- AC-1 (G1, critical): ...'): a journey the product can't
    work without. The product owners confirm them by approving the spec at G2."""
    return [ac for ac, tags, _ in _AC.findall(section(prd, "Acceptance criteria"))
            if re.search(r"\bcritical\b", tags or "", re.I)]


def parse_deferred(plan: str) -> dict[str, str]:
    """Requirements the plan deliberately leaves out: id -> reason ('' when none was given)."""
    return dict(_DEFER.findall(section(plan, "Traceability")))


def is_testable(ac: str) -> bool:
    low = ac.lower()
    return low.startswith("given ") and " when " in low and " then " in low


def parse_affected_repos(hld: str) -> list[dict]:
    return [{"name": n, "role": r} for n, r in _REPO.findall(section(hld, "Affected repos"))]


_AUDIT = re.compile(r"^- ([a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+)\s*:\s*(.+?)\s*$", re.M)


def parse_audit(hld: str) -> list[dict]:
    """'## Audit' bullets: '- patient.read: patient (who opened which chart)' -> action and record type."""
    return [{"action": a, "record": r.split("(", 1)[0].strip()} for a, r in _AUDIT.findall(section(hld, "Audit"))]


_ENDPOINT = re.compile(r"^- ([\w.-]+/[\w.-]+)\s*:\s*([a-z, ]+?)\s*(?:;\s*calls\s+(.+?))?\s*$", re.M)
VISIBILITIES = ("none", "project", "namespace", "internal", "external")


def parse_endpoints(hld: str) -> list[dict]:
    """'## Endpoints' bullets: '- acme-clinic/cln-bff: external; calls cln-intake-api, cln-web' ->
    who may reach each component (OpenChoreo endpoint visibility) and what it calls (VX-17)."""
    out = []
    for repo, vis, calls in _ENDPOINT.findall(section(hld, "Endpoints")):
        out.append({"repo": repo, "visibility": [v.strip() for v in vis.split(",") if v.strip()],
                    "calls": [c.strip() for c in (calls or "").split(",") if c.strip()]})
    return out


_EVENT = re.compile(r"^- (valxel\.[a-z0-9_-]+\.[a-z0-9_-]+\.v\d+)\s*:\s*(.+?)\s*$", re.M)


def parse_events(hld: str) -> list[dict]:
    """'## Events' bullets: '- valxel.consent.recorded.v1: published by cln-intake-api, applied by
    cln-consent-worker' -> event type and description (VX-16)."""
    return [{"type": t, "about": a} for t, a in _EVENT.findall(section(hld, "Events"))]


_GOAL_LINE = re.compile(r"^(GOAL-[A-Za-z0-9-]*[A-Za-z0-9])\s*:\s*(.*)$")
_INSTR = re.compile(r"^([A-Za-z][\w.]*)\s*\(([^)]*)\)\s*:\s*(.*)$")
_EMITS = re.compile(r"^([A-Za-z][\w.]*)\s*:\s*([\w.-]+/[\w.-]+)")


def parse_product_goal(brief: str) -> tuple[list[str], str]:
    """'## Product goal' bullets: '- GOAL-CLN-1: <how this feature moves it>' -> the goal ids, and the
    reason when the brief says '- None: <why>'."""
    ids, none = [], ""
    for b in bullets(section(brief, "Product goal")):
        m = _GOAL_LINE.match(b)
        if m:
            ids.append(m.group(1))
        elif b.lower().startswith("none"):
            none = b.split(":", 1)[1].strip() if ":" in b else "none"
    return ids, none


def parse_instrumentation(prd: str) -> list[dict]:
    """'## Instrumentation' bullets: '- alert_opened (GOAL-AW-1): fires when a manager opens an alert;
    properties: farm_size, minutes_since_sent' -> event, the goals it feeds, when, properties."""
    out = []
    for b in bullets(section(prd, "Instrumentation")):
        m = _INSTR.match(b)
        if not m:
            continue
        body = m.group(3)
        props: list[str] = []
        pm = re.search(r"propert(?:y|ies)\s*:\s*(.+)$", body, re.I)
        if pm:
            props = [x.strip().strip("`") for x in re.split(r"[,;]", pm.group(1)) if x.strip()]
            props = [] if [x.lower() for x in props] == ["none"] else props
            body = body[:pm.start()].rstrip(" ;,")
        out.append({"event": m.group(1), "goals": re.findall(r"GOAL-[A-Za-z0-9-]*[A-Za-z0-9]", m.group(2)),
                    "when": body.strip(), "properties": props})
    return out


def parse_emitters(hld: str) -> dict[str, str]:
    """The HLD's '## Instrumentation' bullets: '- alert_opened: acme-farm/farm-api' -> event -> repo."""
    out = {}
    for b in bullets(section(hld, "Instrumentation")):
        m = _EMITS.match(b)
        if m:
            out[m.group(1)] = m.group(2)
    return out


def parse_trace(plan: str) -> list[tuple[str, str, str]]:
    return _TRACE.findall(section(plan, "Traceability"))


def parse_tasks(plan: str) -> list[dict]:
    m = _JSON_BLOCK.search(plan)
    if not m:
        return []
    try:
        data = json.loads(m.group(1))
    except json.JSONDecodeError:
        return []
    return list(data.get("tasks", []))


_NEW_REPO = re.compile(r"^- ([A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+) \(((?:new:\s*)?[a-z][a-z-]*" + _KIND + r")\):\s*(.*?)"
                       r"(?:\s*\[(ADR-[^\]]+)\])?\s*$", re.M)


def parse_new_repos(hld: str) -> list[dict]:
    """`## New repos` lines: `- org/name (role): purpose [ADR-id]`. The ADR must exist in the
    HLD's ADRs section and name the repo, or the proposal carries no ADR.

    `(new: <role> as <kind>)` proposes a component no template fits: it starts from the nearest
    role's template (so the platform's security, audit, observability and metrics come with it) and
    is built beyond it; its ADR says why no template fits and what's different (`new`, `why`). The
    kind ('model-scorer') names what it is, the same across products, so repeats become a template."""
    adrs = {ln.split(":", 1)[0].strip(): ln for ln in bullets(section(hld, "ADRs"))}
    out = []
    for name, written, purpose, adr in _NEW_REPO.findall(section(hld, "New repos")):
        ok = adr if adr and adr in adrs and name in adrs[adr] else ""
        new = written.startswith("new:")
        role, _, kind = written.removeprefix("new:").strip().partition(" as ")
        out.append({"name": name, "role": role.strip(), "purpose": purpose.strip(), "adr": ok, "new": new,
                    "kind": kind.strip() if new else "",
                    "why": adrs[ok].split(":", 1)[1].strip() if new and ok else ""})
    return out


_OPTION = re.compile(r"^-\s*Option\s+(\d+)\s*(\(recommended\))?\s*:\s*(.+?)\s*$", re.I)


def parse_options(hld: str) -> list[dict]:
    """'## Options': each option with its indented lines (fit, effort, risk, cost, why not) as keys."""
    out: list[dict] = []
    for raw in section(hld, "Options").splitlines():
        line = raw.strip()
        m = _OPTION.match(line)
        if m:
            out.append({"n": int(m.group(1)), "recommended": bool(m.group(2)), "summary": m.group(3)})
        elif out and line and not line.startswith("- "):
            for part in line.split(";"):
                if ":" in part:
                    k, v = part.split(":", 1)
                    out[-1][k.strip().lower()] = v.strip()
    return out


SCREEN_ROLES = ("consumer", "mobile")  # the repos that draw what people see
_SCREEN = re.compile(r"^-\s*(S\d+)\s*:\s*(.+?)\s*$", re.M)
_APP = re.compile(r"\s*\((web|mobile|app)\s*:\s*([A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+)\)\s*(?:\[([^\]]*)\])?\s*$", re.I)


def parse_screens(ux: str) -> dict[str, str]:
    """The UX spec's screens: {'S1': 'Check-in form', ...} (the app in brackets left off)."""
    return {m.group(1): _APP.sub("", m.group(2)).strip() for m in _SCREEN.finditer(section(ux, "Screens"))}


def parse_screen_kinds(ux: str) -> dict[str, str]:
    """Each screen's kind of app, as the spec says it: '- S1: Check-in (web: acme/cln-web)' -> {'S1': 'web'}."""
    out = {}
    for m in _SCREEN.finditer(section(ux, "Screens")):
        a = _APP.search(m.group(2))
        out[m.group(1)] = a.group(1).lower() if a else ""
    return out


def parse_screen_apps(ux: str) -> dict[str, str]:
    """Which app repo each screen lives in: '- S1: Check-in form (web: acme/cln-web)' -> {'S1': 'acme/cln-web'}."""
    out = {}
    for m in _SCREEN.finditer(section(ux, "Screens")):
        a = _APP.search(m.group(2))
        out[m.group(1)] = a.group(2) if a else ""
    return out


def parse_screen_routes(ux: str) -> dict[str, str]:
    """Each screen's route in its app, when given: '- S1: Check-in (web: acme/web) [/checkin]' -> {'S1': '/checkin'}."""
    out = {}
    for m in _SCREEN.finditer(section(ux, "Screens")):
        a = _APP.search(m.group(2))
        if a and a.group(3):
            out[m.group(1)] = a.group(3).strip()
    return out


def parse_states(ux: str) -> dict[str, str]:
    """'## States': '- S1: loading, empty, error (...), success' -> {'S1': 'loading, empty, ...'}."""
    return {m.group(1): m.group(2) for m in _SCREEN.finditer(section(ux, "States"))}


_FLOW = re.compile(r"^-\s*(start|S\d+)\s*->\s*(S\d+|done|cancel)\s*(?::\s*(.*))?$", re.M | re.I)


def parse_flow(ux: str) -> list[tuple[str, str, str]]:
    """'## Flow': '- start -> S1: from the menu', '- S1 -> S2: Save', '- S2 -> done' -> [(from, to, how)]."""
    return [(a if a.lower() != "start" else "start", b if not b.lower() in ("done", "cancel") else b.lower(),
             (c or "").strip()) for a, b, c in _FLOW.findall(section(ux, "Flow"))]


_COPY = re.compile(r"^-\s*(S\d+)\b[^:]*:\s*[\"“](.+?)[\"”]\s*$", re.M)


def parse_copy(ux: str) -> dict[str, list[str]]:
    """'## Copy': '- S1 save button: "Check in"' -> {'S1': ['Check in', ...]}."""
    out: dict[str, list[str]] = {}
    for sid, text in _COPY.findall(section(ux, "Copy")):
        out.setdefault(sid, []).append(text)
    return out


def parse_sequences(hld: str, heading: str = "Flows") -> list[dict]:
    """'## Flows' (or another section): each mermaid sequenceDiagram: its title line, participants
    and whether it shows a failure."""
    out = []
    for block in re.findall(r"```mermaid\n(.*?)\n```", section(hld, heading), re.S):
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if not lines or not lines[0].startswith("sequenceDiagram"):
            out.append({"ok": False, "participants": [], "failure": False, "title": ""})
            continue
        parts = {m.group(1) for ln in lines for m in [re.match(r"(?:participant|actor)\s+([\w.-]+)", ln)] if m}
        for ln in lines:
            m = re.match(r"([\w.]+(?:-[\w.]+)*)\s*--?(?:>>|>|x|\))[+-]?\s*([\w.]+(?:-[\w.]+)*)\s*:", ln)
            if m:
                parts |= {m.group(1), m.group(2)}
        title = next((ln[6:].strip() for ln in lines if ln.lower().startswith("title")), "")
        failure = any(re.match(r"(alt|else|break|opt)\b", ln) for ln in lines) or "fail" in block.lower()
        out.append({"ok": True, "participants": sorted(parts), "failure": failure, "title": title})
    return out


# --------------------------------------------------------------------------- data and threats (HLD)

_TABLE = re.compile(r"^-\s*([A-Za-z_][\w.]*)\s*:\s*(new|changed|none)\b\s*;?\s*(.*)$", re.I)
_KEYED = re.compile(r"^-\s*(Migration|Backfill|Retention|Rollback)\s*:\s*(.+)$", re.I)


def parse_data(hld: str) -> dict:
    """'## Data': tables (new, changed or none, and what changes), and the migration, backfill,
    retention and rollback lines."""
    out: dict = {"tables": [], "migration": "", "backfill": "", "retention": "", "rollback": "", "bad": []}
    for line in section(hld, "Data").splitlines():
        line = line.strip()
        if not line.startswith("- "):
            continue
        if m := _KEYED.match(line):
            out[m.group(1).lower()] = m.group(2).strip()
        elif m := _TABLE.match(line):
            out["tables"].append({"table": m.group(1), "change": m.group(2).lower(), "what": m.group(3).strip()})
        elif not line[2:].lower().startswith("none"):
            out["bad"].append(line)
    return out


_BOUNDARY = re.compile(r"^-\s*Boundary\s*:\s*([\w.-]+/[\w.-]+)\s*:\s*(.+)$", re.I)
_AUTHZ = re.compile(r"^-\s*Authorization\s*:\s*([\w.-]+/[\w.-]+)\b\s*([^:]*):\s*(.+)$", re.I)
_THREAT = re.compile(r"^-\s*([^:]+?)\s*:\s*(.+?);\s*prevented\s*:\s*(.+?);\s*detected\s*:\s*(.+)$", re.I)


def parse_threats(hld: str) -> dict:
    """'## Threats': where untrusted input enters, who may call what, and each threat with how it's
    prevented and detected."""
    out: dict = {"boundaries": [], "authorization": [], "threats": [], "bad": []}
    for line in section(hld, "Threats").splitlines():
        line = line.strip()
        if not line.startswith("- "):
            continue
        if m := _BOUNDARY.match(line):
            out["boundaries"].append({"repo": m.group(1), "where": m.group(2).strip()})
        elif m := _AUTHZ.match(line):
            out["authorization"].append({"repo": m.group(1), "endpoint": m.group(2).strip(), "rule": m.group(3).strip()})
        elif m := _THREAT.match(line):
            out["threats"].append({"threat": m.group(1).strip(), "who": m.group(2).strip(),
                                   "prevented": m.group(3).strip(), "detected": m.group(4).strip()})
        else:
            out["bad"].append(line)
    return out


def hld_adrs(hld: str) -> list[dict]:
    """The HLD's own ADR lines as {id, title, supersedes}, with the context, alternatives,
    consequences and owner written under each."""
    return adr_lines(section(hld, "ADRs"))


def adr_lines(body: str) -> list[dict]:
    """hld_adrs, of one ADRs section."""
    out: list[dict] = []
    for line in body.splitlines():
        if m := re.match(r"- (ADR-[A-Za-z0-9-]+):\s*(.*)", line):
            sup = re.search(r"[Ss]upersedes\s+(ADR-[A-Z0-9-]+)", line)
            out.append({"id": m.group(1), "title": m.group(2).strip(), "supersedes": sup.group(1) if sup else ""})
        elif line.startswith("- "):
            out.append({})  # another bullet: what is under it isn't the last ADR's
        elif out and out[-1] and (
                f := re.match(r"\s+(?:- )?(context|alternatives|consequences|owner):\s*(.+)", line, re.I)):
            key, said = f.group(1).lower(), f.group(2).strip()
            if key == "owner" and out[-1].get(key, said) != said:
                out[-1]["owners"] = [*out[-1].get("owners", [out[-1][key]]), said]  # knowledge/owners.py refuses it
            out[-1][key] = said
    return [a for a in out if a]
