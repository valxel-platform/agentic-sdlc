"""Rules a product or a feature needs that nobody has said yet, worked out with its owner (#446, step 6).

The brief of a new product, and a feature's discovery, propose them with a reason and a source. The owner answers
each at the gate that approves the document: keep it, change its words, drop it, or say who should decide. The tool,
not a model, writes the answers into the document, so what binds later is exactly what the person accepted:

    ## Proposed rules  --the gate-->  ## Business rules (a brief) or ## Agreed rules (a feature, for its spec)
                                      ## Open rules      nobody is bound; whoever was named still has to answer
                                      ## Dropped rules   not proposed again

An open rule that is costly to get wrong comes back at the gate that approves the spec, so nobody builds past it unseen.
A kept rule is still approved and recorded where every rule is: at the product gate, or at G2 (knowledge/rules.py).
"""

from __future__ import annotations

import hashlib
import re

from ..agents import untrusted
from ..agents.parse import section, sections
from ..duplicates import terms
from ..gate_decisions import InvalidDecision
from . import rules as business

HEADING, AGREED, OPEN, DROPPED = "Proposed rules", "Agreed rules", "Open rules", "Dropped rules"
RESULTS = (AGREED, OPEN, DROPPED)
ANSWERS = ("keep", "change", "drop", "unsure")
KEPT = ("keep", "change")
SOURCES = ("regulation", "network", "practice", "owner")
OUTSIDE = ("regulation", "network")  # somebody else requires it, so it says where
_ITEM = re.compile(r"^- (R\d+)\s*\(([^,()]+),\s*(high|normal)\)\s*:\s*(.+)$", re.I)
_FIELD = re.compile(r"^\s+(?:- )?(why|source|ask|conflicts|waiting for|area):\s*(.+)$", re.I)
_RESULT = re.compile(r"^- (.+?)(?:\s*\(replaces ([^()]+)\))?$")
_BR = re.compile(business._ID)
_LINK = re.compile(r"https?://\S+\.\S+")

KEEP = ("The owner has answered some of the proposed rules. Leave those exactly as they are, with their reason and "
        "source, unless this feedback changes them: a changed one is asked again.")

ANSWERED = ("The owner has now answered rules that were open. The brief lists them under Agreed rules and Dropped "
            "rules: state each agreed one under Business rules in exactly its words.")

CONTRACT = """## Proposed rules             (rules the business may need that nobody has said, costliest to miss first.
                              They bind nobody: the owner answers each one when this document is approved)
- R1 (<area>, <high | normal>): <one rule, in one sentence, as you would record it>
    why: <what goes wrong without it, and why it applies here>
    source: <regulation | network | practice | owner>: <a link, or the research (E3); for practice, whose>
        cite what you have seen say this, about this area; if you haven't, call it practice or ask
    ask: <the question, only when a person has to choose>
    conflicts: BR-<id>        (a rule in force that says otherwise)
        high: getting it wrong costs money, harms someone, breaks a law or exposes private data
                              (or '- None: <why nothing here needs a rule beyond the ones already said>')"""


def _one_line(text) -> str:
    return " ".join(str(text or "").split())


def same_words(text: str) -> str:
    return _one_line(text).rstrip(".").casefold()


def parse(doc: str, heading: str = HEADING) -> dict:
    """The proposals under every section with this heading, so that a second one can't hide any. An id used twice gets
    a new one: each is asked about by its id."""
    out: dict = {"rows": [], "none": "", "bad": [], "twice": []}
    for line in "\n".join(sections(doc, heading)).splitlines():
        if m := _ITEM.match(line):
            i, taken = m[1].upper(), {r["id"] for r in out["rows"]}
            if i in taken:
                out["twice"].append(i)
                i = next(f"R{n}" for n in range(101, 1000) if f"R{n}" not in taken)
            out["rows"].append({"id": i, "area": m[2].strip(), "impact": m[3].lower(), "statement": _one_line(m[4]),
                                "why": "", "source": "", "ask": "", "conflicts": [], "who": ""})
        elif (m := _FIELD.match(line)) and out["rows"]:
            key = {"waiting for": "who"}.get(m[1].lower(), m[1].lower())
            out["rows"][-1][key] = _BR.findall(m[2]) if key == "conflicts" else _one_line(m[2])
        elif m := re.match(r"- none\b[\s:.-]*(.*)$", line, re.I):
            out["none"] = m[1].strip() or "?"
        elif line.startswith("- "):
            out["bad"].append(line[2:])
    return out


def support(row: dict, research: str) -> list[dict]:
    """The passages of the research this proposal cites, once for each place they were found. Only a claim that names
    a listed source with a link counts: a label on its own supports nothing."""
    return _cited(row, research)[0]


def _cited(row: dict, research: str) -> tuple[list[dict], list[str]]:
    """What its citations lead to, and each one that leads nowhere: a good one beside it doesn't make up for it."""
    found: list[dict] = []
    lost: list[str] = []
    for i, claims in _trail(row, research):
        for e, places in claims:
            found += [{"id": i, "claim": e["claim"], "confidence": e["confidence"], "url": u} for _, u in places if u]
        if not claims or not all(places and all(u for _, u in places) for _, places in claims):
            lost.append(i)
    return found, lost


def _trail(row: dict, research: str) -> list[tuple[str, list[tuple[dict, list[tuple[str, str]]]]]]:
    """Each passage it cites, every claim listed under that id, and every source each names with its link, if any."""
    from ..research import evidence, sources

    listed, claims = sources(research), evidence(research)
    return [(i, [(e, [(n, (listed.get(n) or {}).get("url") or "") for n in _refs("S", e["source"])])
                 for e in claims if e["id"] == i]) for i in _refs("E", row["source"])]


def _refs(kind: str, text: str) -> list[str]:
    return list(dict.fromkeys(x.upper() for x in re.findall(rf"\b{kind}\d+\b", text, re.I)))


def key(row: dict, research: str = "", heading: str = HEADING) -> str:
    """The proposal as it was read: an answer stands for exactly this, and for what the research said then."""
    said = [heading, same_words(row["statement"]), *(row[k] for k in ("area", "impact", "why", "source", "ask")),
            *row["conflicts"], repr(_trail(row, research))]  # what it doesn't lead to as well
    return hashlib.sha256("|".join(said).encode()).hexdigest()[:16]


def _kind(row: dict) -> str:
    return row["source"].partition(":")[0].strip().lower()


def problems(doc: str, pack: dict, research: str | None = None) -> list[str]:
    """What the writer has to fix. `research`: the note a brief cites; None when the document has none."""
    form = "'- R1 (<area>, high|normal): <rule>' with why: and source: under it, or '- None: <why>'"
    said = parse(doc)
    out = [f"'## {h}' is written from the owner's answers: leave it out" for h in RESULTS if sections(doc, h)]
    if len(sections(doc, HEADING)) > 1:
        out.append(f"'## {HEADING}' is there twice: put every proposal under one")
    if not section(doc, HEADING):
        return [*out, f"No '## {HEADING}' section: propose the rules this needs that nobody has said, or say why "
                      f"there are none ({form})"]
    out += [f"{HEADING}: {b!r} isn't in the form {form}" for b in said["bad"]]
    if said["none"] == "?" or not (said["rows"] or said["none"] or said["bad"]):
        out.append(f"{HEADING}: say why there are none ({form})")
    known, dropped = business.known(pack), {same_words(a["statement"]) for a in asked(pack) if a["state"] == "dropped"}
    recorded = {same_words(r["statement"]): r["id"] for r in business.binding(pack)}
    stated = {same_words(r["statement"]) for r in results(doc, "Business rules")}
    out += [f"{i} is there twice" for i in said["twice"]]
    seen: set[str] = set()
    for r in said["rows"]:
        out += [f"{r['id']}: {p}" for p in _row_problems(r, known, research)]
        words = same_words(r["statement"])
        if words in recorded:
            out.append(f"{r['id']} is already {recorded[words]}: leave it out")
        if words in dropped:
            out.append(f"{r['id']} was proposed before and dropped: leave it out, or say in its words what changed")
        if words in stated:
            out.append(f"{r['id']} is under Business rules too: a rule the person stated isn't proposed, and one they "
                       "didn't isn't stated")
        if words in seen:
            out.append(f"{r['id']} is there twice")
        seen.add(words)
    return out


def _row_problems(r: dict, known: dict, research: str | None) -> list[str]:
    out = [f"say {f}:" for f in ("why", "source") if not r[f]]
    if len(r["statement"]) > business.MAX_STATEMENT:
        out.append(f"state one rule in under {business.MAX_STATEMENT} characters")
    if r["source"] and _kind(r) not in SOURCES:
        out.append(f"start its source with one of {', '.join(SOURCES)}")
    elif _kind(r) in OUTSIDE:
        out += _source_problems(r, research)
    elif research is not None:
        out += _lost(r, research)
    out += [f"conflicts with {i}, which isn't a rule of this product" for i in r["conflicts"] if i not in known]
    return out


def _source_problems(r: dict, research: str | None) -> list[str]:
    found = support(r, research or "")
    if not _refs("E", r["source"]) and _LINK.search(r["source"]):
        return []
    if not found:
        return ["cites no source that can be opened: give a link" + (
            " or research (E3) that names a listed source with one" if research is not None else "")
            + ", or call it practice"]
    about = terms(f"{r['statement']} {r['why']}")
    return _lost(r, research or "") + [f"{i} says '{claim[:120]}', which isn't about this rule" for i, claim in
                                       {p["id"]: p["claim"] for p in found}.items() if not about & terms(claim)]


def _lost(r: dict, research: str) -> list[str]:
    return [f"cites {i}, which isn't in the research with a source that can be opened" for i in _cited(r, research)[1]]


# --------------------------------------------------------------------------- the gate


def view(doc: str, pack: dict, before: dict | None = None, *, research: str = "",
         heading: str = HEADING) -> dict | None:
    """For the approver: what is proposed, the costliest first, and what still waits from earlier. None when there is
    nothing to say. `before`: answers given in an earlier round, by `key`; they stand while the proposal does.
    `heading` OPEN: at the gate that approves the spec, the ones left open at G1."""
    said, late = parse(doc, heading), heading == OPEN
    waiting = [a for a in asked(pack) if a["state"] == "open"]
    if not (said["rows"] or waiting):
        return None
    theirs = business.known(pack)
    rows = [{**r, "key": key(r, research, heading), "kind": _kind(r), "outside": _kind(r) in OUTSIDE,
             **dict(zip(("support", "lost"), _cited(r, research), strict=True)),
             "answered": (before or {}).get(key(r, research, heading)),
             "conflicts": [{"id": i, "statement": (theirs.get(i) or {}).get("statement", "")} for i in r["conflicts"]]}
            for r in sorted(said["rows"], key=lambda r: r["impact"] != "high")]
    return {"rows": rows, "open": waiting, "late": late,
            "must_answer": [r["id"] for r in rows if r["impact"] == "high" and not r["answered"]]}


def check(item: dict, d: dict) -> None:
    """Refuse answers that say nothing, and an approval that leaves a costly rule unanswered. Every way a decision
    arrives comes through here (engine.decide)."""
    shown = item.get("rule_proposals") or {}
    rows = {r["id"]: r for r in shown.get("rows") or []}
    kept = {}
    for a in d.pop("rule_answers", None) or []:
        i, said = str(a.get("id") or ""), str(a.get("answer") or "")
        words, who = _one_line(a.get("statement")), re.sub(r"[()]", "", _one_line(a.get("who"))).strip()
        if i not in rows or said not in ANSWERS:
            raise InvalidDecision(f"rule_answers: {i or '?'} must be one of the rules asked about, answered "
                                  f"{', '.join(ANSWERS)}")
        if said == "change" and not (re.search(r"\w", words) and len(words) <= business.MAX_STATEMENT):
            raise InvalidDecision(f"{i}: say the rule in your words, in under {business.MAX_STATEMENT} characters")
        if said == "unsure" and not who:
            raise InvalidDecision(f"{i}: name who should decide it")
        kept[rows[i]["key"]] = {"answer": said, "by": str(d.get("approver") or ""),
                                **({"statement": words} if said == "change" else {}),
                                **({"who": who[:120]} if said == "unsure" else {}),
                                **({"checked": True} if a.get("checked") is True and said in KEPT else {})}
    left = [i for i in shown.get("must_answer") or [] if rows[i]["key"] not in kept]
    if d["decision"] == "approve" and left:
        raise InvalidDecision(f"Answer {', '.join(left)} first (rule_answers): getting them wrong is costly. If you "
                              "aren't sure, name who should decide")
    answers = {**{r["key"]: r["answered"] for r in rows.values() if r["answered"]}, **kept}
    now = [r["id"] for r in rows.values() if (answers.get(r["key"]) or {}).get("answer") in KEPT]
    if d["decision"] == "approve" and shown.get("late") and now:
        raise InvalidDecision(f"{', '.join(now)} is a rule now, and this spec doesn't state it: send it back with "
                              "that answer")
    if kept:
        d["rule_answers"] = kept


def _reason(row: dict, answer: dict, research: str) -> str:
    """Why the rule is there, as recorded. A source somebody else's rule comes from is called one only when the owner
    said they checked it, or the research shows it for these very words; otherwise it is a claim to check."""
    why, own = row["why"].rstrip("."), answer["answer"] == "change"
    found, lost = _cited(row, research)
    where = " ".join([row["source"], *(f"[{p['id']}: {p['claim']}, {p['url']}]" for p in found)])
    if _kind(row) not in OUTSIDE:
        said = f"Source: {where}"
    elif answer.get("checked"):
        said = f"Source: {where}; checked by {answer['by']}"
    elif own or lost or not found:
        said = f"Not verified: {where}" + ("; the words are the owner's, not the source's" if own else "")
    else:
        said = f"Source: {where}"
    if _kind(row) == "regulation":
        said += "; needs a compliance check"
    return f"{'Proposed because: ' if own else ''}{why}. {said}"


def settle(doc: str, answers: dict, *, brief: bool = False, research: str = "", heading: str = HEADING) -> str:
    """The document with the owner's answers in place of the proposals. One nobody answered stays open. With `heading`
    OPEN, the ones left open are settled and the rest of what the owner said stays."""
    rows, late = parse(doc, heading)["rows"], heading == OPEN
    if not rows and (late or not any(sections(doc, h) for h in RESULTS)):
        return doc
    kept, waiting, gone = [], [], []
    for r in rows:
        a = answers.get(key(r, research, heading)) or {"answer": ""}
        mine = a.get("statement") or r["statement"]
        if a["answer"] in KEPT:
            old = f" (replaces {', '.join(r['conflicts'])})" if r["conflicts"] else ""
            kept += [f"- {mine}{old}", f"    why: {_reason(r, a, research)}", f"    area: {r['area']}"]
        if a["answer"] == "drop" or same_words(mine) != same_words(r["statement"]):
            did = "dropped" if a["answer"] == "drop" else "put in other words"
            gone += [f"- {r['statement']}", f"    why: {did} by {a['by']}"]
        if a["answer"] not in (*KEPT, "drop"):
            who = a.get("who") or r["who"] or "an answer"
            waiting += [f"- {r['id']} ({r['area']}, {r['impact']}): {r['statement']}",
                        *(f"    {k}: {r[k]}" for k in ("why", "source", "ask") if r[k]),
                        *([f"    conflicts: {', '.join(r['conflicts'])}"] if r["conflicts"] else []),
                        f"    waiting for: {who}"]
    if late:
        kept, gone = [*section(doc, AGREED).splitlines(), *kept], [*section(doc, DROPPED).splitlines(), *gone]
    into = "Business rules" if brief else AGREED
    if brief:  # what was proposed is a rule only as answered, wherever else the draft put it
        kept = [*_stated(doc, {same_words(r["statement"]) for r in rows}), *kept]
    for h in (HEADING, *RESULTS, *(("Business rules",) if brief else ())):
        doc = _without(doc, h)
    if brief and not kept:
        kept = ["- None: the owner kept none"]
    parts = ((into, kept), (OPEN, waiting), (DROPPED, gone))
    return doc.rstrip() + "\n" + "".join("\n## " + h + "\n" + "\n".join(lines) + "\n" for h, lines in parts if lines)


def _stated(doc: str, but: set[str]) -> list[str]:
    out, skip = [], False
    for line in "\n".join(sections(doc, "Business rules")).splitlines():
        if line.startswith("- "):
            m = _RESULT.match(line)
            skip = bool(re.match(r"- none\b", line, re.I)) or same_words(m[1] if m else line[2:]) in but
        if not skip:
            out.append(line)
    return out


def _without(doc: str, heading: str) -> str:
    return re.sub(rf"(?ims)^##[ \t]+(?:\d+[.)][ \t]*)?(?:\*\*|__)?{re.escape(heading)}(?:\*\*|__)?[ \t]*:?[ \t]*$"
                  r".*?(?=^##[ \t]|\Z)", "", doc)


# --------------------------------------------------------------------------- afterwards


def results(doc: str, heading: str) -> list[dict]:
    """The rules under a heading the answers were written to, or a brief's own Business rules."""
    out: list[dict] = []
    for line in "\n".join(sections(doc, heading)).splitlines():
        if m := _RESULT.match(line):
            out.append({"statement": m[1].strip(), "why": "", "area": "", "replaces": _BR.findall(m[2] or "")})
        elif (m := _FIELD.match(line)) and out and m[1].lower() in ("why", "area"):
            out[-1][m[1].lower()] = _one_line(m[2])
    return out


def proposed(doc: str) -> bool:
    """Whether anybody looked for the rules nobody had said: not when discovery was skipped."""
    return any(sections(doc, h) for h in (HEADING, *RESULTS))


def outcome(doc: str, where: str) -> list[dict]:
    """What a settled document leaves to remember: what waits for an answer, and what not to ask again."""
    return [{"state": state, "from": where, "statement": r["statement"], "why": r["why"], "who": r.get("who") or ""}
            for state, rows in (("open", parse(doc, OPEN)["rows"]), ("dropped", results(doc, DROPPED))) for r in rows]


def asked(pack: dict) -> list[dict]:
    """What owners were asked before, across the product: its brief, then its features. The last answer wins, and a
    rule since recorded isn't a question any more."""
    rows = [*((pack.get("architecture") or {}).get("asked") or []),
            *(a for e in (pack.get("capabilities") or {}).get("rules") or [] for a in e.get("asked") or [])]
    known = {same_words(r["statement"]) for r in business.binding(pack)}
    return [a for w, a in {same_words(a["statement"]): a for a in rows}.items() if w not in known]


def guide(pack: dict) -> str:
    """For whoever proposes rules: what has been asked already."""
    rows = asked(pack)
    if not rows:
        return ""
    now = {"open": "still open: ask again if this work touches it", "dropped": "dropped"}
    return ("Rules the owner was asked about before. Don't propose a dropped one again unless something changed, and "
            "say what:\n" + untrusted.lines("rules-asked", [f"- {a['statement']} ({now[a['state']]})" for a in rows]))


def disputed(rows: list[dict], brief: str) -> dict[str, str]:
    """Which of these rules the owner left open, dropped or never answered, by id, and which it was."""
    no = {same_words(r["statement"]): said for those, said in (
        (parse(brief)["rows"], "was never answered"), (parse(brief, OPEN)["rows"], "is still open"),
        (results(brief, DROPPED), "was dropped, or put in other words, by the owner")) for r in those}
    return {r["id"]: no[w] for r in rows if (w := same_words(r["statement"])) in no}


def unkept(prd: str, brief: str) -> list[str]:
    """What the owner settled at G1 that the spec doesn't keep to."""
    rules = {same_words(r["statement"]): r for r in business.parse(prd)["rules"]}
    out = []
    for a in results(brief, AGREED):
        mine = rules.get(same_words(a["statement"]))
        if not mine:
            out.append(f"Business rules: the owner agreed '{a['statement']}' at G1: state it in exactly those words")
        elif lost := [i for i in a["replaces"] if i not in mine["supersedes"]]:
            out.append(f"{mine['id']} replaces {', '.join(lost)}, as agreed at G1: end it with 'Supersedes "
                       f"{', '.join(lost)}'")
    return out + [f"{i} {said}: it can't be a rule here" for i, said in
                  disputed(business.parse(prd)["rules"], brief).items()]
