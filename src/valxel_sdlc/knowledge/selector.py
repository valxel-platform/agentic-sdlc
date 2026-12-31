"""What an agent sees of the existing design (ADR 0019): the records in its role's reach (ADR 0021,
knowledge/reach.py), those it must have first, then the closest, with a minimum per kind, and the names of
what didn't fit. The budget is a limit: once the reach is covered, nothing more is added.

`select` is plain data in, plain data out. `for_agent` reads its task from a phase's context, and a
store keeps which ids each agent was shown (never their content), so a bad result can be traced to
missing knowledge or to a bad decision. On when knowledge.yaml's settings say `selector: on`.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import uuid
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Protocol

from .. import context_budget
from ..agents import untrusted
from ..duplicates import similarity, terms
from ..gateway.prompt import cap_tokens
from . import reach
from . import rules as business

# kind -> its heading, which says whose word it is (ADR 0019, section 3), in the prompt's order.
HEADINGS = {
    "rule": business.RULES,
    "term": business.TERMS,
    "decision": "Decisions (approved: follow them, or supersede one with a new ADR that says so)",
    "contract": "API contracts (implemented: as merged on each repo's default branch)",
    "capability": "Capabilities (live, or approved and in flight)",
    "roadmap": "Roadmap (approved goals and initiatives)",
    "feature": "Features of this product (don't redo one; extend it)",
    "incident": "Production incidents (observed, with likely causes: avoid repeating them)",
    "overview": "Architecture overview (approved)",
}
# Titles and causes that began outside the tool: requests, alerts, repo content (ADR 0008).
OUTSIDE = ("contract", "capability", "feature", "incident")
FAVORS = {
    "discovery": ("rule", "term", "capability", "feature", "roadmap"),
    "spec": ("rule", "term", "capability", "feature"), "designer": ("rule", "capability", "feature"),
    "architect": ("decision", "contract", "incident", "rule"), "planner": ("contract", "decision", "rule"),
    "coder": ("rule", "decision", "contract"), "reviewer": ("rule", "decision", "contract"),
    "release": ("contract", "incident", "rule"), "ops": ("incident", "capability", "decision"),
}
SHARE, FAVORED = 0.04, 0.12  # of the budget, kept for each kind before the rest is filled by rank
LIKE = 0.6  # the share of a lesson's `when` words a request must use: more than half
ABOUT = 5.0  # above every closeness: a term the request uses is about it
NAMED = 10.0  # above any other score: the request names the record by its id
LEFT_OUT_CHARS = 1000  # how much of the prompt may name what was left out
# Sources of what binds a design: approving a gate without one takes saying so (ADR 0019; engine.decide).
BINDING = ("architecture", "contract")
UI_ROLES = ("consumer", "site", "mobile")


@dataclass(frozen=True)
class Record:
    id: str
    kind: str
    title: str
    line: str  # its id and title
    full: str  # with everything known about it
    where: str = ""
    repos: tuple[str, ...] = ()
    always: bool = False  # it binds this task: the whole product's does before any component is known
    group: str = ""  # an API operation's repo: its operations share a line
    withheld: bool = False  # a decision not in force: its body is never shown
    owner: str = ""  # who keeps a rule or a decision (ADR 0021)

    @property
    def binds(self) -> bool:
        """Somebody has to follow it, if not this task."""
        return self.kind in ("rule", "decision") and not self.withheld


@dataclass
class Selection:
    text: str = ""
    shown: list[dict] = field(default_factory=list)
    left_out: list[dict] = field(default_factory=list)
    unread: list[dict] = field(default_factory=list)
    outside: list[dict] = field(default_factory=list)  # not this role's or this component's
    unresolved: bool = False
    why: str = ""  # why it is unresolved
    l4: int = 0  # the L4 cap it was sized for, in tokens (0: none)
    budget: dict = field(default_factory=dict)  # sizes only (context_budget.Budget.as_row)


def _one_line(text) -> str:
    return " ".join(str(text or "").split())


def _record(kind, ident, title, note="", detail="", **kw) -> Record:
    title = _one_line(title)
    line = f"- {ident}{f' ({note})' if note else ''}: {title}"
    return Record(ident, kind, title, line, line + detail, **kw)


def _rules(pack: dict, scope: set[str], role: str) -> Iterator[Record]:
    repo = (pack.get("architecture") or {}).get("repo") or ""
    for r in business.known(pack).values():
        repos, binds = tuple(r.get("repos") or ()), r["status"] in ("in_force", "approved")
        said = [f"{label}: {_one_line(', '.join(v) if isinstance(v, list) else v)}" for label, v in (
            ("Kept by", r.get("owner") if role not in reach.WHOLE else ""),  # they don't work by component
            ("Why", r.get("why")), ("Verified by", r.get("verified_by")), ("Supersedes", r.get("supersedes"))) if v]
        where = "" if r.get("elsewhere") or not r.get("path") else f"{repo}/{r['path']}".strip("/")
        # A rule naming no repo is the whole product's.
        yield _record("rule", r["id"], r["statement"], business.note(r),
                      "".join(f"\n  {s}" for s in said) if binds else "", repos=repos, withheld=not binds, where=where,
                      owner=r.get("owner") or "",
                      always=binds and reach.covers(r.get("owner") or "", repos, scope))
    for t in business.terms(pack).values():
        yield _record("term", _one_line(t["term"]), t["meaning"], where=f"{repo}/glossary.yaml".strip("/"))


def _decisions(pack: dict, scope: set[str]) -> Iterator[Record]:
    arch = pack.get("architecture") or {}
    adrs = [(a, arch.get("repo") or "") for a in arch.get("adrs") or []]
    for dep in (arch.get("dependencies") or {}).values():
        adrs += [(a, dep.get("repo") or "") for a in dep.get("adrs") or [] if a["status"] == "accepted"]
    for a, repo in adrs:
        repos, accepted = tuple(a.get("repos") or ()), a["status"] == "accepted"
        note = a["status"] + (f"; superseded by {a['superseded_by']}" if a.get("superseded_by") else "")
        names = f" [{', '.join(r.split('/', 1)[-1] for r in repos)}]" if repos else ""
        said = f"\n  {a['decision']}" if accepted and a.get("decision") else ""
        # A decision naming no repo is the whole product's.
        yield _record("decision", a["id"], a["title"], note, names + said, repos=repos,
                      withheld=not accepted, where=f"{repo}/{a.get('path') or ''}".strip("/"),
                      owner=a.get("owner") or "",
                      always=accepted and reach.covers(a.get("owner") or "", repos, scope))


def _contracts(pack: dict, changing: set[str]) -> Iterator[Record]:
    for name, api in sorted(((pack.get("contracts") or {}).get("apis") or {}).items()):
        if api.get("error"):
            continue  # unread()
        title = f"{api.get('title') or 'API'} {api['version']}" if api.get("version") else "no OpenAPI document found"
        where = f"{name}/{api.get('path') or ''}".strip("/")
        yield _record("contract", name, title, where=where, repos=(name,), always=name in changing)
        for op in api.get("operations") or []:
            yield Record(f"{name} {op}", "contract", op, op, op, where, (name,), f"{name} {op}" in changing, name)


def _capabilities(pack: dict) -> Iterator[Record]:
    caps = pack.get("capabilities") or {}
    for c in caps.get("live") or []:
        yield _record("capability", c["id"], c["name"], "live")
    for c in caps.get("in_design") or []:
        changes = c.get("contracts") or []
        what = "; changing " + ", ".join(f"{x['repo']} -> {x['next']}" for x in changes) if changes else ""
        yield _record("capability", c["id"], c["name"], f"approved design, in flight: {c.get('feature', '')}", what,
                      repos=tuple(x["repo"] for x in changes))


def _roadmap(pack: dict) -> Iterator[Record]:
    road = pack.get("roadmap") or {}
    for g in road.get("goals") or []:
        measure = f" (measure: {_one_line(g['measure'])})" if g.get("measure") else ""
        yield _record("roadmap", g["id"], g["title"], "goal", measure)
    for i in road.get("initiatives") or []:
        if i.get("status") in ("approved", "active"):
            yield _record("roadmap", i["id"], i["title"], f"initiative, {i.get('horizon') or '?'}",
                          f", goal {i.get('goal') or '?'}")


def _history(pack: dict) -> Iterator[Record]:
    """Features and incidents, newest first, so the newer wins between equals."""
    ended = {"released": "released", "stopped": "stopped"}
    for f in reversed((pack.get("features") or {}).get("features") or []):
        where = ended.get(f["status"], f"in progress, at {f.get('stage') or '?'}")
        yield _record("feature", f["feature_id"], f["title"], where)
    for i in (pack.get("incidents") or {}).get("incidents") or []:
        cause = f". Likely cause: {_one_line(i['cause'])}" if i.get("cause") else ""
        yield _record("incident", i["id"], i["title"], f"{i.get('severity')}, {i.get('status')}", cause,
                      repos=(i["component"],) if i.get("component") else ())


def _overview(pack: dict) -> Iterator[Record]:
    arch = pack.get("architecture") or {}
    for part in re.split(r"(?m)^(?=## )", (arch.get("overview") or "").strip()):
        if part.strip():
            title = _one_line(part.strip().splitlines()[0].lstrip("# "))
            yield Record(f"overview: {title}", "overview", "", "", part.strip(),
                         f"{arch.get('repo') or ''}/architecture/overview.md".strip("/"))


def records(pack: dict, task: dict, role: str = "") -> list[Record]:
    scope, _ = reach.scope_of(pack, task)
    changing = set(task.get("changing") or ())
    return [*_rules(pack, scope, role), *_decisions(pack, scope), *_contracts(pack, changing), *_capabilities(pack),
            *_roadmap(pack), *_history(pack), *_overview(pack)]


def unread(pack: dict) -> list[dict]:
    out = [{"source": s, "error": str(e)} for s, e in (pack.get("errors") or {}).items()]
    out += [{"source": f"architecture of {lane}", "error": str(d["error"])}
            for lane, d in ((pack.get("architecture") or {}).get("dependencies") or {}).items() if d.get("error")]
    out += [{"source": f"architecture record {u['path']}", "error": u["error"]}
            for u in (pack.get("architecture") or {}).get("unreadable") or []]
    out += [{"source": f"contract of {n}", "error": str(a["error"])}
            for n, a in ((pack.get("contracts") or {}).get("apis") or {}).items() if a.get("error")]
    return out


FRAME = 66  # a section's heading marks and, around text from outside, its block tags
LEFT_OUT_FRAME = 180  # the left-out section's heading, block tags and "and N more"


class _Page:
    """What has been chosen and the room it takes (never less than it will take when rendered)."""

    def __init__(self, head: str, room: int, must: dict[Record, bool]) -> None:
        self.room, self.used = room, len(head) + 1
        self.chosen: dict[Record, bool] = {}  # record -> in full, or its id and title only
        self._kinds: set[str] = set()
        self._groups: set[str] = set()
        for r, full in must.items():
            self._put(r, full, self._cost(r, full))
        self.fits = self.used <= room

    def _cost(self, r: Record, full: bool) -> int:
        if r in self.chosen:
            return len(r.full) - len(r.line)
        n = len(r.full if full else r.line) + 2
        if r.kind not in self._kinds:
            n += len(HEADINGS[r.kind]) + 2 * len(r.kind) + FRAME
        return n + (len(r.group) + 18 if r.group and r.group not in self._groups else 0)

    def _put(self, r: Record, full: bool, cost: int) -> None:
        self.chosen[r] = full
        self._kinds.add(r.kind)
        self._groups.add(r.group)
        self.used += cost

    def take(self, r: Record, full: bool, limit: int | None = None) -> int:
        """The room it took; 0 when it doesn't fit."""
        cost = self._cost(r, full)
        if self.used + cost > self.room or (limit is not None and cost > limit):
            return 0
        self._put(r, full, cost)
        return cost

    def fill(self, ranked: list[Record], levels: dict[Record, str], role: str, budget: int) -> None:
        favors, whole = FAVORS.get(role, ()), {r for r in ranked if levels[r] in (reach.FULL, reach.REST)}
        for kind in HEADINGS:  # each kind's own share first, so none crowds out another
            left = int(budget * (FAVORED if kind in favors else SHARE))
            for r in ranked:
                if r.kind == kind and r in whole and not self.chosen.get(r):
                    left -= self.take(r, True, left)
        for r in ranked:  # then the closest
            if not self.chosen.get(r) and not (r in whole and self.take(r, True)) and r.line and r not in self.chosen:
                self.take(r, False)


def _section(kind: str, mine: list[tuple[Record, bool]]) -> str:
    lines = [r.full if full else r.line for r, full in mine if not r.group]
    for repo in dict.fromkeys(r.group for r, _ in mine if r.group):
        lines.append(f"- {repo} operations: " + ", ".join(r.title for r, _ in mine if r.group == repo))
    return untrusted.lines(f"record-{kind}", lines) if kind in OUTSIDE else "\n".join(lines)


def _name(r: Record) -> str:
    title = f": {r.title}" if r.title and not r.group else ""
    return f"- {r.id}{title}" + (f" ({r.where})" if r.where else "")


def _left_out(left: list[Record], room: int) -> list[str]:
    if not left or room <= LEFT_OUT_FRAME:
        return []
    names, used = [], 0
    for name in map(_name, left):
        used += len(name) + 1
        if used > room - LEFT_OUT_FRAME:
            break
        names.append(name)
    more = len(left) - len(names)
    return [f"\n## Left out for space ({len(left)}; say so if your work depends on one)",
            *([untrusted.lines("record-left-out", names)] if names else []),
            *([f"And {more} more."] if more else [])]


def _head(pack: dict, missing: list[dict], notes: list[str], outside: int) -> str:
    arch = pack.get("architecture") or {}
    head = "# Existing design (build on it; supersede a decision only with a new ADR that says so)"
    if arch.get("repo"):
        head += f"\nArchitecture record: {arch['repo']}@{str(arch.get('sha', ''))[:7]}"
    if missing:
        head += ("\nCouldn't be read, so not below (say so if your work depends on it): "
                 + ", ".join(_one_line(m["source"]) for m in missing))
    if notes:
        head += "\n" + "\n".join(_one_line(n) for n in notes)
    if outside:
        head += (f"\nNot below: {outside} of this product's records, about other components or not for your role "
                 "(say so if your work depends on something you can't find here)")
    return head


def named(ident: str, text: str) -> bool:
    """The text says this id, not one it's only a part of."""
    return bool(re.search(rf"(?<![\w-]){re.escape(ident)}(?![\w-])", text, re.IGNORECASE))


def select(pack: dict, task: dict, role: str, budget: int) -> Selection:
    """task: {"title", "description", "repos": [...], "changing": [...]}, and maybe "learned"; `changing`
    names APIs by repo, or single operations by id. `learned` ([{"needs": [ids], "when": words}]) is what
    people's `context` lessons say requests like `when` were missing: it ranks those records higher, and
    never makes one binding. One the request or a person's feedback names by id ranks first.
    `repos` is empty before the architecture names them, and `components` says which part of a repo with
    several. What the role reads of that is reach.py's. The text stays within `budget`, except that every
    record the role must have keeps its id and title even when they alone go over it. When one doesn't fit as
    it must be read, can't be read or can't be placed, it's `unresolved`, and a phase asks a person before it
    starts (graph/phase.py)."""
    if not pack:
        return Selection()
    scope = set(task.get("repos") or ())

    asked = f"{task.get('title') or ''} {task.get('description') or ''}"
    words_asked = terms(asked)
    # Using one name of a term counts as using all of them, and puts the records it is about first (ADR 0021, 6).
    meant = business.means(pack, asked)
    about = {i for t in meant for i in t.get("records") or ()}
    task = {**task, "description": " ".join([task.get("description") or "", *(
        " ".join([t["term"], *(t.get("aliases") or ())]) for t in meant)]).strip()}
    lift: dict[str, float] = {}
    for x in task.get("learned") or ():
        # The share of `when`, not of the shorter text: "Customer login" isn't like "Give customers their
        # money back". Without `when`, it's for every request of its phase.
        when = terms(x["when"])
        like = len(when & words_asked) / max(1, len(when)) if x["when"] else 1.0
        if like >= LIKE:
            lift |= {i: max(like, lift.get(i, 0.0)) for i in x["needs"]}

    def score(r: Record) -> float:
        words = similarity(task.get("title") or "", task.get("description") or "", r.title, r.full)
        words += NAMED if named(r.id, asked) else 0.0
        words += ABOUT if r.id in about else 0.0
        return words + lift.get(r.id, 0.0) + (1.0 if scope & set(r.repos) else 0.0)

    found, missing = list(dict.fromkeys(records(pack, task, role))), unread(pack)
    seen = reach.of(found, pack, task, role, {*lift, *(r.id for r in found if named(r.id, asked))}, about)
    levels, outside = seen.levels, [r for r in found if r not in seen.levels]
    ranked = sorted(levels, key=score, reverse=True)
    head = _head(pack, missing, seen.notes, len(outside))
    must = {r: levels[r] == reach.FULL for r in ranked if levels[r] in (reach.FULL, reach.TITLE)}
    page, aside = _Page(head, budget, must), 0
    fits = page.fits
    if not fits:  # what a person is shown of it: as much as fits, and every title
        must = dict.fromkeys(must, False)
        page = _Page(head, budget, must)
    bare = page.used
    page.fill(ranked, levels, role, budget)
    if len(page.chosen) < len(ranked):  # name what's left out, never at a binding record's cost
        aside = max(0, min(LEFT_OUT_CHARS, budget // 8, budget - bare))
        page = _Page(head, budget - aside, must)
        page.fill(ranked, levels, role, budget)
    left = [r for r in ranked if r not in page.chosen]
    picked = [(r, page.chosen[r]) for r in found if r in page.chosen]
    sections = [f"\n## {heading}\n{_section(kind, mine)}" for kind, heading in HEADINGS.items()
                if (mine := [x for x in picked if x[0].kind == kind])]
    why = seen.why or ("" if fits else (
        f"The rules, decisions and contracts this work must follow ({len(must)} records) don't fit in what an agent is "
        "given. Split the work, or raise the smaller of max_chars (knowledge.yaml) and context_caps L4 (models.yaml), "
        "then retry"))
    return Selection(
        text="\n".join([head, *sections, *_left_out(left, aside)]) + "\n",
        shown=[{"id": r.id, "kind": r.kind, "full": not r.withheld and (full or r.full == r.line)}
               for r, full in picked],
        left_out=[{"id": r.id, "kind": r.kind, "title": r.title, "where": r.where} for r in left],
        unread=missing, outside=[{"id": r.id, "kind": r.kind} for r in outside], unresolved=bool(why), why=why)


# --------------------------------------------------------------------------- for one agent


def enabled(services) -> bool:
    kn = getattr(services, "knowledge", None)
    return kn is not None and bool(kn.cfg.settings.get("selector"))


def task_of(ctx: dict) -> dict:
    """What the work is and which repos it touches: the approved architecture's, or a build task's own."""
    from ..agents.parse import parse_affected_repos, parse_endpoints
    from . import _contract_lines

    hld = ctx.get("hld_text") or (ctx.get("parent_texts") or {}).get("HLD") or ""
    repos = [r["name"] for r in parse_affected_repos(hld)] if hld else []
    changing = [r for r, line in _contract_lines(hld).items() if "unchanged" not in line.lower()] if hld else []
    calls = [(e["repo"], c) for e in parse_endpoints(hld) for c in e["calls"]] if hld else []
    title, mine = ctx.get("title") or "", ctx.get("knowledge_task") or {}
    if mine:
        title = f"{mine.get('title') or ''} {title}".strip()
        repos = [mine["repo"]] if mine.get("repo") else []
        changing = [r for r in changing if r in repos]
    # Why the work was sent back, usually a person's words, counts as part of the request.
    description = f"{ctx.get('description') or ''} {ctx.get('feedback') or ''}".strip()
    return {"title": title, "description": description, "repos": repos, "changing": changing,
            **({"calls": calls} if calls else {}),
            **({"components": [mine["component"]]} if mine.get("component") else {})}


def _budget(services, ctx: dict, role: str, skills: tuple[str, ...], max_chars: int) -> context_budget.Budget:
    from ..agents.context import base_role, build_layers, skills_dir_of

    if not ctx.get("product_id"):  # inception's prompt layers have no cap
        return context_budget.Budget(0, max_chars, max_chars)
    snap, plan, base = services.snapshot(ctx["product_id"], ctx.get("governance")), None, base_role(role)
    variant = ctx.get("config_variant", "")
    if (adaptive := services.settings.adaptive_context) and base in adaptive.roles:
        bare = build_layers(role=role, skills=skills, constitution=snap.constitution, product=snap.product,
                            parent_texts=ctx.get("parent_texts") or {}, tail="",
                            skills_dir=skills_dir_of(services, variant), caps=services.settings.context_caps)
        plan = {k: cap_tokens(v) for k, v in bare.layers().items()}
    return context_budget.allocate(services, role=role, base=base, product=snap.product, layers=plan, variant=variant,
                                   product_context=snap.product_context, max_chars=max_chars,
                                   left=ctx.get("budget_remaining_usd"))


def for_agent(services, ctx: dict, role: str, skills: tuple[str, ...] = ()) -> Selection | None:
    """This agent's selection from the pack in its context; None while the selector is off. It has to fit
    the prompt layer it goes in (valxel_sdlc.context_budget) as well as `max_chars`, so nothing cuts it
    later. The same role, skills and context give the same selection: the critic's is its writer's. The
    `context` lessons the feature pinned for its phase count too (lessons.py)."""
    pack = ctx.get("knowledge") or {}
    if not pack or not enabled(services):
        return None
    from ..agents.context import base_role

    budget = _budget(services, ctx, role, skills, int(services.knowledge.cfg.settings.get("max_chars", 12000)))
    base, design = base_role(role), ""
    if "design" in pack and (base == "designer" or (ctx.get("knowledge_task") or {}).get("role") in UI_ROLES):
        from ..design_record import render as render_design

        design = render_design(pack["design"], budget.chars // 3)
    task = task_of(ctx)
    if ctx.get("phase"):  # a feature's phase; inception and ops have no lessons
        from ..lessons import missing_context

        task["learned"] = missing_context(services.snapshot(ctx["product_id"], ctx.get("governance")).lessons,
                                          ctx["phase"])
    chars = budget.chars
    sel = select(pack, task, base, chars - len(design))
    if sel.unresolved and budget.most > chars:
        chars = budget.most
        sel = select(pack, task, base, chars - len(design))
    sel.text += design
    sel.l4, sel.budget = budget.l4, budget.as_row(sel.text, chars)
    return sel


def keep(services, sel: Selection, ctx: dict, *, phase: str, role: str, escalated: bool = False) -> None:
    """Which ids this agent was shown, and the sizes; or, `escalated`, what didn't fit, so that no agent
    ran. Losing the row never stops the work."""
    store = getattr(services, "knowledge_selections", None)
    if store is None:
        return
    arch = (ctx.get("knowledge") or {}).get("architecture") or {}
    try:
        store.add({"product_id": ctx["product_id"], "feature_id": ctx["feature_id"], "phase": phase, "role": role,
                   "task": (ctx.get("knowledge_task") or {}).get("id") or "", "commit": str(arch.get("sha") or ""),
                   "shown": sel.shown, "left_out": [{"id": r["id"], "kind": r["kind"]} for r in sel.left_out],
                   "outside": sel.outside,
                   "unread": [u["source"] for u in sel.unread],
                   "budget": {**sel.budget, "run": ctx.get("knowledge_run") or "",
                              **({"escalated": True} if escalated else {})}})
    except Exception:
        logging.getLogger(__name__).warning("%s %s/%s: knowledge selection not kept", ctx.get("feature_id"), phase,
                                            role, exc_info=True)


def read_by(services, ctx: dict, before: Mapping | None = None) -> dict:
    """This phase run's entry in the feature's state (`knowledge_read`), and its name in `ctx` for the rows
    it keeps. `before`: the state, when part of the last run's work stands beside this one's."""
    if not enabled(services):
        return {}
    ctx["knowledge_run"] = ctx.get("knowledge_run") or uuid.uuid4().hex
    old = ((before or {}).get("knowledge_read") or {}).get("build") or {}
    return {"runs": [*(old.get("runs") or []), ctx["knowledge_run"]],
            "unread": sorted({u["source"] for u in unread(ctx.get("knowledge") or {})} | set(old.get("unread") or []))}


def _rows(services, feature_id: str) -> list[dict]:
    store = getattr(services, "knowledge_selections", None)
    try:
        return store.rows(feature_id) if store else []
    except Exception:
        logging.getLogger(__name__).warning("%s: knowledge selections not read", feature_id, exc_info=True)
        return []


def at_gate(services, state, phase: str, role: str) -> dict | None:
    """For the approver: what the writers of this phase had in front of them, each task's latest. What was
    unread comes from the feature's state; the kept rows, which may be missing, only add which records were
    shown (`shown` is None without them)."""
    read = (state.get("knowledge_read") or {}).get(phase)
    if not read:
        return None
    rows = [r for r in _rows(services, state["feature_id"]) if r["phase"] == phase and r["role"] == role
            and (r.get("budget") or {}).get("run") in read["runs"] and not r["budget"].get("escalated")]
    latest = {r["task"]: r for r in rows}
    shown = {(x["kind"], x["id"]) for r in latest.values() for x in r["shown"]}
    left = {(x["kind"], x["id"]) for r in latest.values() for x in r["left_out"]} - shown
    outside = {(x["kind"], x["id"]) for r in latest.values() for x in r.get("outside") or ()} - shown - left
    return {"shown": len(shown) if latest else None, "left_out": [{"kind": k, "id": i} for k, i in sorted(left)],
            "outside": [{"kind": k, "id": i} for k, i in sorted(outside)],
            "titles_only": sorted({x["id"] for r in latest.values() for x in r["shown"] if not x["full"]}),
            "unread": read["unread"], "must_accept": [u for u in read["unread"] if u.startswith(BINDING)]}


def missed(services, state, phase: str, role: str) -> list[Record]:
    """The records in force that this phase's writer wasn't given in full: what a correction may be about."""
    seen = at_gate(services, state, phase, role) if enabled(services) else None
    if not seen or not (seen["left_out"] or seen["outside"] or seen["titles_only"]):
        return []
    left, titles = {(x["kind"], x["id"]) for k in ("left_out", "outside") for x in seen[k]}, set(seen["titles_only"])
    pack = services.knowledge.collect(services.feature_snapshot(state))
    return [r for r in records(pack, {}) if not r.withheld and ((r.kind, r.id) in left or r.id in titles)]


class SelectionStore(Protocol):
    def add(self, row: dict) -> None: ...
    def rows(self, feature_id: str) -> list[dict]: ...


class InMemorySelectionStore:
    def __init__(self) -> None:
        self._rows: list[dict] = []
        self._lock = threading.Lock()

    def add(self, row: dict) -> None:
        with self._lock:
            self._rows.append(dict(row))

    def rows(self, feature_id: str) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._rows if r["feature_id"] == feature_id]


class PostgresSelectionStore:
    DDL = (
        """CREATE TABLE IF NOT EXISTS valxel_knowledge_selections (
             id BIGSERIAL PRIMARY KEY, product_id TEXT NOT NULL, feature_id TEXT NOT NULL, phase TEXT NOT NULL,
             role TEXT NOT NULL, task TEXT NOT NULL DEFAULT '', commit TEXT NOT NULL DEFAULT '',
             shown JSONB NOT NULL, left_out JSONB NOT NULL, unread JSONB NOT NULL,
             at TIMESTAMPTZ NOT NULL DEFAULT now())""",
        "ALTER TABLE valxel_knowledge_selections ADD COLUMN IF NOT EXISTS budget JSONB NOT NULL DEFAULT '{}'::jsonb",
        "ALTER TABLE valxel_knowledge_selections ADD COLUMN IF NOT EXISTS outside JSONB NOT NULL DEFAULT '[]'::jsonb",
        "CREATE INDEX IF NOT EXISTS valxel_knowledge_selections_feature "
        "ON valxel_knowledge_selections (feature_id, id)",
    )

    def __init__(self, pool) -> None:
        self.pool = pool
        with pool.connection() as conn:
            for stmt in self.DDL:
                conn.execute(stmt)

    def add(self, row: dict) -> None:
        with self.pool.connection() as conn:
            conn.execute(
                "INSERT INTO valxel_knowledge_selections (product_id, feature_id, phase, role, task, commit, shown, "
                "left_out, unread, outside, budget) VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb, "
                "%s::jsonb, %s::jsonb)",
                (*(row[k] for k in ("product_id", "feature_id", "phase", "role", "task", "commit")),
                 *(json.dumps(row[k]) for k in ("shown", "left_out", "unread")),
                 json.dumps(row.get("outside") or []), json.dumps(row.get("budget") or {})))

    def rows(self, feature_id: str) -> list[dict]:
        with self.pool.connection() as conn:
            got = conn.execute("SELECT * FROM valxel_knowledge_selections WHERE feature_id = %s ORDER BY id",
                               (feature_id,)).fetchall()
        return [dict(r) for r in got]
