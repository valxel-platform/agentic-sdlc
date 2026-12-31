"""How far each role sees from its task (ADR 0021, sections 2 to 4).

`of` gives each record a level: FULL and TITLE must be shown, in full or by id and title; REST and HINT are shown
the same two ways while they fit; without a level the record is outside this role's reach, and only counted.
It also says what the role has to be told (`notes`) and why no agent may start (`why`). Plain data in and out.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..duplicates import spoken, terms

FULL, TITLE, REST, HINT = "full", "title", "rest", "hint"
# The kinds each role reads. A role not named here, like the architect, reads all of them.
KINDS = {
    "discovery": ("rule", "term", "capability", "feature", "roadmap", "overview"),
    "spec": ("rule", "term", "capability", "feature", "overview"),
    "designer": ("rule", "term", "capability", "feature", "overview"),
    "planner": ("rule", "term", "decision", "contract", "overview"),
    "coder": ("rule", "term", "decision", "contract", "incident"),
    "reviewer": ("rule", "term", "decision", "contract", "incident"),
    "release": ("rule", "contract", "incident"),
    "ops": ("decision", "capability", "incident"),
}
WHOLE = ("discovery", "spec", "designer")  # they read the product (its domains, from #446 step 10), not a component
ONE_TASK = ("coder", "reviewer")  # their task is in one component, so a repo with several has to say which


@dataclass
class Reach:
    levels: dict = field(default_factory=dict)  # record -> level
    notes: list[str] = field(default_factory=list)
    why: str = ""  # why no agent may start; '' when one may


def _repo(name: str) -> str:
    return "/".join(name.split("/")[:2])


def overlap(a: str, b: str) -> bool:
    """The same component, or one is a part of the other."""
    return a == b or a.startswith(f"{b}/") or b.startswith(f"{a}/")


def names(owner: str, repos) -> list[str]:
    """The components a record binds, by their whole id: `repos` cuts an owner that is part of a repo to the repo."""
    return [owner, *(r for r in repos if r != _repo(owner))] if "/" in owner else list(repos)


def covers(owner: str, repos, scope) -> bool:
    """A record that names no component is the whole product's."""
    mine = names(owner, repos)
    return not mine or any(overlap(n, c) for n in mine for c in scope)


def _calls(pack: dict, task: dict, scope) -> tuple[dict[str, set[str] | None], set[str]]:
    """The APIs the components call, each with the operations (None: some call doesn't say which), and who calls them.
    One step: what is called by what they call is left out."""
    apis = (pack.get("contracts") or {}).get("apis") or {}
    called: dict[str, set[str] | None] = {}
    edges = [(x["from_id"], x["to_id"], x.get("note") or "") for x in pack.get("links") or [] if x["type"] == "calls"]
    known = {*apis, *(b for _, b, _ in edges)}
    for a, b in task.get("calls") or ():  # this feature's own design, which often names a repo by its short name
        full = [k for k in known if k == b or k.split("/", 1)[-1] == b]
        edges.append((a, full[0] if len(full) == 1 else b, ""))
    for a, b, note in edges:
        if any(overlap(a, c) for c in scope) and not any(overlap(b, c) for c in scope):
            to = _repo(b)
            said = {op for part in note.split("; ") for op in (apis.get(to) or {}).get("operations") or []
                    if part == op or part.endswith(f" {op}")}
            whole = called.get(to, set()) is None or len(said) < len(note.split("; "))
            called[to] = None if whole else (called.get(to) or set()) | said
    return called, {a for a, b, _ in edges if any(overlap(b, c) for c in scope)} - set(scope)


def _gaps(pack: dict, called: dict, scope, role: str) -> list[str]:
    who, apis = ", ".join(sorted(scope)), (pack.get("contracts") or {}).get("apis") or {}
    if "contract" not in KINDS[role]:
        return []
    if not called:
        others = any(not any(overlap(a, c) for c in scope) for a in apis)
        return [f"No record says what {who} calls. If it calls another component, that contract isn't below."
                ] if others else []
    return [f"Which operations of {to} {who} calls isn't recorded, so all of them are below." if to in apis else
            f"{who} calls {to}, whose contract isn't in the record." for to, ops in sorted(called.items())
            if ops is None or to not in apis]


def scope_of(pack: dict, task: dict) -> tuple[set[str], str]:
    """The components the task is in, and why one it names can't be relied on: then the task's repos stand for it.
    A name that isn't exactly one of its repo's components would open other components' records."""
    repos, said = set(task.get("repos") or ()), task.get("components") or []
    known = (pack.get("architecture") or {}).get("components")
    for c in said:
        if not isinstance(c, str) or (repos and not any(c == r or c.startswith(f"{r}/") for r in repos)):
            where = ", ".join(sorted(repos))
            return repos, f"The task's component, {c!r}, isn't in its repo ({where}). Correct the plan"
        if c.count("/") > 1 and c not in (known or ()):
            why = "isn't a component in" if known is not None else "can't be checked against"
            return repos, f"The task's component, {c}, {why} the product's catalog.yaml. Correct it, then retry"
    return set(said) or repos, ""


def _unreadable(pack: dict, kinds, apis_needed, uses_apis: bool = False) -> str:
    """What must be read and couldn't be. However much room there is, nobody knows what it says."""
    arch = pack.get("architecture") or {}
    if uses_apis and (pack.get("errors") or {}).get("contracts"):
        return "The API contracts couldn't be read, and this work calls or changes one. Retry once they can"
    if (pack.get("errors") or {}).get("architecture") and {"rule", "decision"} & set(kinds):
        return "The product's rules and decisions couldn't be read. Retry once they can"
    of_kind = {"rules": "rule", "glossary.yaml": "term"}
    bad = [u for u in arch.get("unreadable") or [] if of_kind.get(u["path"].split("/", 1)[0], "decision") in kinds]
    if bad:
        said = "; ".join(f"{u['path']} ({u['error']})" for u in bad[:5])
        return f"Records this work may have to follow can't be relied on: {said}. Fix them, then retry"
    apis = (pack.get("contracts") or {}).get("apis") or {}
    lost = sorted(a for a in apis_needed if (apis.get(a) or {}).get("error"))
    if lost:
        return f"The API contract of {', '.join(lost)} couldn't be read, and this work uses it. Retry once it can"
    return ""


def misplaced(found, pack: dict, scope, role: str) -> str:
    """A rule given to a part of the task's repo that can't be told from another part."""
    held = [(r.id, n) for r in found if r.binds for n in names(r.owner, r.repos)
            if n.count("/") > 1 and any(_repo(n) == _repo(c) for c in scope)]
    known = (pack.get("architecture") or {}).get("components")
    lost = [f"{i} is kept by {n}" for i, n in held if known is not None and n not in known]
    if lost:
        return f"{'; '.join(lost[:5])}, which isn't a component in the product's catalog.yaml. Correct it, then retry"
    for c in sorted(scope):
        parts = sorted({n for _, n in held if n.startswith(f"{c}/")})
        if role in ONE_TASK and len(parts) > 1:
            return (f"{c} holds several components with rules of their own ({', '.join(parts)}). Send the plan back so "
                    "that each task there names its `component`")
    return ""


def _nearby(found, levels: dict, asked: str) -> dict:
    """The terms the request, or one record in reach, uses: a glossary is the whole product's."""
    said = [asked, *(r.full for r in levels)]
    return {r: REST for r in found if r.kind == "term" and any(spoken(text, r.id) for text in said)}


def _contract(r, called: dict, scope, changing) -> str | None:
    api = r.repos[0]
    if any(overlap(api, c) for c in scope):
        return FULL if not r.group or r.id in changing else REST
    if api not in called:
        return None
    ops = called[api]
    # A call that doesn't say which operation needs the whole contract, as the agent is told.
    return FULL if ops is None or not r.group or r.title in ops else None


def _incident(r, scope, role: str) -> str | None:
    short = {_repo(c).split("/")[-1] for c in scope}  # an alert often names a component by its short name
    here = any(n in short or any(overlap(n, c) for c in scope) for n in r.repos)
    return REST if here or (role == "ops" and not r.repos) else None


def _component(found, pack: dict, task: dict, role: str, scope, asked: str) -> Reach:
    kinds, changing = KINDS[role], set(task.get("changing") or ())
    called, callers = _calls(pack, task, scope)
    built = [(x["to_id"], x["from_id"]) for x in pack.get("links") or [] if x["type"] == "implements"]

    def binding(r) -> str | None:
        if r.always:
            return TITLE if (role, r.kind) == ("planner", "decision") else FULL
        # The rules of whoever calls this: one given to the wrong component shows up here (section 5).
        near = role == "reviewer" and r.kind == "rule" and r.binds and any(overlap(r.owner, c) for c in callers)
        return HINT if near else None

    def capability(r) -> str | None:
        by = {*r.repos, *(a for cap, a in built if cap == r.id)}
        return REST if not by or any(overlap(n, c) for n in by for c in scope) else None

    levels = {"rule": binding, "decision": binding, "capability": capability, "overview": lambda r: REST,
              "contract": lambda r: _contract(r, called, scope, changing),
              "incident": lambda r: _incident(r, scope, role)}
    out = {r: level for r in found if r.kind in kinds and r.kind in levels and (level := levels[r.kind](r))}
    if "term" in kinds:
        out |= _nearby(found, out, asked)
    reads = "contract" in kinds
    own = {_repo(c) for c in scope} | set(called) if reads else set()
    why = _unreadable(pack, kinds, own, reads and bool(called or changing)) or misplaced(found, pack, scope, role)
    return Reach(out, _gaps(pack, called, scope, role), why)


def of(found, pack: dict, task: dict, role: str, named, about=frozenset()) -> Reach:
    """`named`: the ids the request, a person's feedback or a `context` lesson asks for. They are in reach, because a
    person said so, and never binding. `about`: the records of a term the request uses: discovery reads them in full."""
    scope, wrong = scope_of(pack, task)
    asked = f"{task.get('title') or ''} {task.get('description') or ''}"
    words = terms(asked)
    if role in WHOLE:
        def level(r):
            if role == "discovery":  # the closest in full: those that share a word with the request
                return REST if r.kind != "rule" or not r.binds or r.id in about or words & terms(r.title) else HINT
            if role == "spec":
                return FULL if r.kind == "term" or (r.kind == "rule" and r.binds) else REST
            return FULL if r.always else REST

        got = Reach({r: level(r) for r in found if r.kind in KINDS[role]}, why=_unreadable(pack, KINDS[role], ()))
    elif role in KINDS and scope:
        got = _component(found, pack, task, role, scope, asked)
    else:  # everything: the architect, a role without a reach of its own, or a task that names no component yet
        kinds = KINDS.get(role, ("rule", "term", "decision", "contract"))
        got = Reach({r: FULL if r.always else REST for r in found}, why=_unreadable(pack, kinds, ()))
    got.why = wrong or got.why
    got.levels |= {r: REST for r in found if r.id in named and got.levels.get(r, HINT) == HINT}
    return got
