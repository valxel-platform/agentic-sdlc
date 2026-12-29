"""Rules a product or a feature needs that nobody has said yet, worked out with its owner (#446, step 6).

The brief of a new product, and a feature's discovery, propose them with a reason and a source. The owner answers
each at the gate that approves the document: keep it, change its words, drop it, or say who should decide. The tool,
not a model, writes the answers into the document, so what binds later is exactly what the person accepted:

    ## Proposed rules  --the gate-->  ## Business rules (a brief) or ## Agreed rules (a feature, for its spec)
                                      ## Open rules      nobody is bound; whoever was named still has to answer
                                      ## Dropped rules   not proposed again

A kept rule is still approved and recorded where every rule is: at the product gate, or at G2 (knowledge/rules.py).
"""

from __future__ import annotations

import hashlib
import re

from ..agents import untrusted
from ..agents.parse import section
from ..gate_decisions import InvalidDecision
from . import rules as business

HEADING, AGREED, OPEN, DROPPED = "Proposed rules", "Agreed rules", "Open rules", "Dropped rules"
RESULTS = (AGREED, OPEN, DROPPED)
ANSWERS = ("keep", "change", "drop", "unsure")
SOURCES = ("regulation", "network", "practice", "owner")
OUTSIDE = ("regulation", "network")  # somebody else requires it, so it says where
_ITEM = re.compile(r"^- (R\d+)\s*\(([^,()]+),\s*(high|normal)\)\s*:\s*(.+)$", re.I)
_FIELD = re.compile(r"^\s+(?:- )?(why|source|ask|conflicts):\s*(.+)$", re.I)
_RESULT = re.compile(r"^- (.+?)(?:\s*\((waiting for|replaces) ([^()]+)\))?$")
_BR = re.compile(business._ID)

KEEP = ("The owner has answered some of the proposed rules. Leave those exactly as they are, with their reason and "
        "source, unless this feedback changes them: a changed one is asked again.")

CONTRACT = """## Proposed rules             (rules the business may need that nobody has said yet, costliest to miss first.
                              They bind nobody: the owner answers each one when this document is approved)
- R1 (<area>, <high | normal>): <one rule, in one sentence, as you would record it>
    why: <what goes wrong without it, and why it applies here>
    source: <regulation | network | practice | owner>: <a link, or the research (E3); for practice, whose>
    ask: <the question, only when a person has to choose>
    conflicts: BR-<id>        (a rule in force that says otherwise)
        high: getting it wrong costs money, harms someone, breaks a law or exposes private data
                              (or '- None: <why nothing here needs a rule beyond the ones already said>')"""


def _one_line(text) -> str:
    return " ".join(str(text or "").split())


def same_words(text: str) -> str:
    return _one_line(text).rstrip(".").casefold()


def parse(doc: str) -> dict:
    out: dict = {"rows": [], "none": "", "bad": []}
    for line in section(doc, HEADING).splitlines():
        if m := _ITEM.match(line):
            out["rows"].append({"id": m[1].upper(), "area": m[2].strip(), "impact": m[3].lower(),
                                "statement": _one_line(m[4]), "why": "", "source": "", "ask": "", "conflicts": []})
        elif (m := _FIELD.match(line)) and out["rows"]:
            key = m[1].lower()
            out["rows"][-1][key] = _BR.findall(m[2]) if key == "conflicts" else _one_line(m[2])
        elif m := re.match(r"- none\b[\s:.-]*(.*)$", line, re.I):
            out["none"] = m[1].strip() or "?"
        elif line.startswith("- "):
            out["bad"].append(line[2:])
    return out


def key(row: dict) -> str:
    """The proposal as it was read: an answer stands for these words, this reason and this source."""
    said = "|".join([same_words(row["statement"]), row["why"], row["source"], row["ask"], *row["conflicts"]])
    return hashlib.sha256(said.encode()).hexdigest()[:16]


def _kind(row: dict) -> str:
    return row["source"].partition(":")[0].strip().lower()


def problems(doc: str, pack: dict, research: str | None = None) -> list[str]:
    """What the writer has to fix. `research`: the note a brief cites; None when the document has none."""
    form = "'- R1 (<area>, high|normal): <rule>' with why: and source: under it, or '- None: <why>'"
    said = parse(doc)
    out = [f"'## {h}' is written from the owner's answers: leave it out" for h in RESULTS if section(doc, h)]
    if not section(doc, HEADING):
        return [*out, f"No '## {HEADING}' section: propose the rules this needs that nobody has said, or say why "
                      f"there are none ({form})"]
    out += [f"{HEADING}: {b!r} isn't in the form {form}" for b in said["bad"]]
    if said["none"] == "?" or not (said["rows"] or said["none"] or said["bad"]):
        out.append(f"{HEADING}: say why there are none ({form})")
    known, dropped = business.known(pack), {same_words(a["statement"]) for a in asked(pack) if a["state"] == "dropped"}
    recorded = {same_words(r["statement"]): r["id"] for r in business.binding(pack)}
    seen: set[str] = set()
    for r in said["rows"]:
        out += [f"{r['id']}: {p}" for p in _row_problems(r, known, research)]
        words = same_words(r["statement"])
        if words in recorded:
            out.append(f"{r['id']} is already {recorded[words]}: leave it out")
        if words in dropped:
            out.append(f"{r['id']} was proposed before and dropped: leave it out, or say in its words what changed")
        if r["id"] in seen or words in seen:
            out.append(f"{r['id']} is there twice")
        seen |= {r["id"], words}
    return out


def _row_problems(r: dict, known: dict, research: str | None) -> list[str]:
    out = [f"say {f}:" for f in ("why", "source") if not r[f]]
    if len(r["statement"]) > business.MAX_STATEMENT:
        out.append(f"state one rule in under {business.MAX_STATEMENT} characters")
    if r["source"] and _kind(r) not in SOURCES:
        out.append(f"start its source with one of {', '.join(SOURCES)}")
    elif _kind(r) in OUTSIDE and not cited(r, research):
        out.append("cites no source that can be opened: give a link" + (
            " or the research that found it (E3)" if research is not None else "") + ", or call it practice")
    out += [f"conflicts with {i}, which isn't a rule of this product" for i in r["conflicts"] if i not in known]
    return out


def cited(row: dict, research: str | None) -> bool:
    """It points at something a person can open. Whether that says so is the critic's and the approver's to check."""
    if re.search(r"https?://\S+\.\S+", row["source"]):
        return True
    from ..research import evidence

    found = {e["id"]: e for e in evidence(research or "") if e["id"]}
    return any(re.search(r"\bS\d+\b", str(found.get(i, {}).get("source") or "")) for i in
               re.findall(r"\bE\d+\b", row["source"]))


# --------------------------------------------------------------------------- the gate


def view(doc: str, pack: dict, before: dict | None = None) -> dict | None:
    """For the approver: what is proposed, the costliest first, and what still waits from earlier. None when there is
    nothing to say. `before`: answers given in an earlier round, by `key`; they stand while the proposal does."""
    said = parse(doc)
    waiting = [a for a in asked(pack) if a["state"] == "open"]
    if not (said["rows"] or waiting):
        return None
    theirs = business.known(pack)
    rows = [{**r, "key": key(r), "kind": _kind(r), "answered": (before or {}).get(key(r)),
             "conflicts": [{"id": i, "statement": (theirs.get(i) or {}).get("statement", "")} for i in r["conflicts"]]}
            for r in sorted(said["rows"], key=lambda r: r["impact"] != "high")]
    return {"rows": rows, "open": waiting,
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
                                **({"who": who[:120]} if said == "unsure" else {})}
    left = [i for i in shown.get("must_answer") or [] if rows[i]["key"] not in kept]
    if d["decision"] == "approve" and left:
        raise InvalidDecision(f"Answer {', '.join(left)} first (rule_answers): getting them wrong is costly. If you "
                              "aren't sure, name who should decide")
    if kept:
        d["rule_answers"] = kept


def _source(row: dict) -> str:
    what = {"regulation": "; needs a compliance check"}.get(_kind(row), "")
    return f"Source: {row['source']}{what}" if row["source"] else ""


def settle(doc: str, answers: dict, *, brief: bool) -> str:
    """The document with the owner's answers in place of the proposals. One nobody answered stays open."""
    said = parse(doc)
    if not said["rows"]:
        return doc
    kept, waiting, gone = [], [], []
    for r in said["rows"]:
        a = answers.get(key(r)) or {"answer": ""}
        why = " ".join(x for x in (r["why"].rstrip(".") + "." if r["why"] else "", _source(r)) if x)
        if a["answer"] in ("keep", "change"):
            old = f" (replaces {', '.join(r['conflicts'])})" if r["conflicts"] else ""
            kept += [f"- {a.get('statement') or r['statement']}{old}", f"    why: {why}"]
        elif a["answer"] == "drop":
            gone += [f"- {r['statement']}", f"    why: dropped by {a['by']}"]
        else:
            waiting += [f"- {r['statement']} (waiting for {a.get('who') or 'an answer'})", f"    why: {why}"]
    for h in (HEADING, *RESULTS):
        doc = _without(doc, h)
    if brief and kept:
        stated = [ln for ln in section(doc, "Business rules").splitlines() if not re.match(r"- none\b", ln, re.I)]
        doc = _without(doc, "Business rules")
        kept = [*stated, *kept]
    parts = (("Business rules" if brief else AGREED, kept), (OPEN, waiting), (DROPPED, gone))
    return doc.rstrip() + "\n" + "".join("\n## " + h + "\n" + "\n".join(lines) + "\n" for h, lines in parts if lines)


def _without(doc: str, heading: str) -> str:
    return re.sub(rf"(?ims)^##[ \t]+(?:\d+[.)][ \t]*)?(?:\*\*|__)?{re.escape(heading)}(?:\*\*|__)?[ \t]*:?[ \t]*$"
                  r".*?(?=^##[ \t]|\Z)", "", doc)


# --------------------------------------------------------------------------- afterwards


def results(doc: str, heading: str) -> list[dict]:
    out: list[dict] = []
    for line in section(doc, heading).splitlines():
        if m := _RESULT.match(line):
            out.append({"statement": m[1].strip(), "why": "", "who": m[3] if m[2] == "waiting for" else "",
                        "replaces": _BR.findall(m[3]) if m[2] == "replaces" else []})
        elif (m := _FIELD.match(line)) and out and m[1].lower() == "why":
            out[-1]["why"] = _one_line(m[2])
    return out


def outcome(doc: str, where: str) -> list[dict]:
    """What a settled document leaves to remember: what waits for an answer, and what not to ask again."""
    return [{"state": state, "from": where, **{k: r[k] for k in ("statement", "why", "who")}}
            for state, h in (("open", OPEN), ("dropped", DROPPED)) for r in results(doc, h)]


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
    for h, said in ((OPEN, "is still open"), (DROPPED, "was dropped by the owner")):
        out += [f"{rules[w]['id']} {said}: it can't be a rule here" for r in results(brief, h)
                if (w := same_words(r["statement"])) in rules]
    return out + [f"{rules[w]['id']} was proposed and never answered: it can't be a rule here"
                  for r in parse(brief)["rows"] if (w := same_words(r["statement"])) in rules]
