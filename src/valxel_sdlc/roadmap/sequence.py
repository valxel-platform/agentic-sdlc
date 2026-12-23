"""A program's order: steps, and the waves they ship in (ADR 0016).

A program asks each domain for its share as a step. Most steps are plain changes. A contract change
between domains is ordered so nothing breaks while it rolls out:

    additive:  the provider adds it (change)      -> each consumer uses it (change, needs the provider's)
    breaking:  the provider expands (old + new)   -> each consumer migrates (needs the expand)
               -> the provider contracts (drops the old; needs every migrate)

Steps whose needs have all shipped form a wave; a wave ships together (one portfolio release), and
the next wave starts only after it has. Where a contract store is connected (`services.contracts`),
a step that changes a contract is also checked against what its consumers use before its wave is
asked for; without one, the order is what keeps consumers safe.
"""

from __future__ import annotations

import re

_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")


class SequenceError(ValueError):
    """The steps can't be ordered: an unknown need, a cycle, a duplicate id or an unknown domain."""


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:48] or "step"


def _exceptions(change: dict, consumers: list[str]) -> dict[str, str]:
    reasons = change.get("unaffected", {})
    if not isinstance(reasons, dict) or (reasons and not change.get("breaking")):
        raise SequenceError("unaffected must map consumer domains to reasons on a breaking change")
    for domain, reason in reasons.items():
        if not isinstance(domain, str) or not _ID.fullmatch(domain) or domain == change["provider"]:
            raise SequenceError("unaffected requires a consumer domain")
        if domain in consumers:
            raise SequenceError(f"{domain} cannot be both unaffected and migrating")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
            raise SequenceError(f"{domain} needs a reason of 1 to 500 characters")
    return {domain: " ".join(reason.split()) for domain, reason in reasons.items()}


def steps_from(changes: list[dict], contracts: list[dict]) -> list[dict]:
    """Steps from a program's plain domain changes ({domain, what, needs?: [domain, ...]}) and its
    contract changes ({contract, provider, consumers: [...], breaking: bool, what})."""
    steps: list[dict] = []
    ids: set[str] = set()

    def add(sid: str, domain: str, kind: str, what: str, contract: str = "", needs=()) -> str:
        base, n = sid, 2
        while sid in ids:
            sid, n = f"{base}-{n}", n + 1
        ids.add(sid)
        steps.append({"id": sid, "domain": domain, "kind": kind, "what": what, "contract": contract,
                      "needs": list(needs)})
        return sid

    by_domain: dict[str, str] = {}
    for c in changes:
        d = str(c["domain"])
        by_domain[d] = add(d, d, "change", str(c.get("what") or ""))
    for c in changes:  # a plain change may need another domain's plain change
        sid = by_domain[str(c["domain"])]
        step = next(s for s in steps if s["id"] == sid)
        for other in c.get("needs") or []:
            if other not in by_domain:
                raise SequenceError(f"{c['domain']} needs {other}, which has no change in this program")
            step["needs"].append(by_domain[other])
    for c in contracts:
        name, prov = str(c["contract"]), str(c["provider"])
        consumers = [str(x) for x in c.get("consumers") or []]
        unaffected = _exceptions(c, consumers)
        what = str(c.get("what") or name)
        tag = _slug(name)
        if c.get("breaking"):
            exp = add(f"{prov}-expand-{tag}", prov, "expand", f"Serve {what} beside the old {name}", name)
            migs = [add(f"{d}-migrate-{tag}", d, "migrate", f"Move to the new {name}", name, [exp]) for d in consumers]
            add(f"{prov}-contract-{tag}", prov, "contract", f"Remove the old {name}", name, migs or [exp])
            steps[-1].update({"unaffected": unaffected} if unaffected else {})
        else:
            first = add(f"{prov}-{tag}", prov, "change", what, name)
            for d in consumers:
                add(f"{d}-use-{tag}", d, "change", f"Use {what}", name, [first])
    return steps


def steps_from_plan(domain: str, plan: dict) -> list[dict]:
    """Steps from Estate Mapper's draft plan for one domain: each fully specified package is a step in that
    domain, needing the packages it depends on. Outline packages wait for a later plan (the rolling
    horizon), so they and anything that needs them are left out."""
    firm = [p for p in plan.get("packages") or [] if p.get("status") != "outline"]
    ids = {p["id"]: _slug(p["id"])[:48] for p in firm}
    if len(set(ids.values())) != len(ids):
        raise SequenceError("Two of the plan's packages have the same id once shortened")
    steps: list[dict] = [{"id": ids[p["id"]], "domain": domain, "kind": "change", "contract": "",
              "what": f"{p['id']}: {', '.join(p.get('capabilities') or []) or 'see the package'}",
              "needs": [ids[d] for d in p.get("depends_on") or [] if d in ids]} for p in firm]
    left_out = {p["id"] for p in firm for d in p.get("depends_on") or [] if d not in ids}
    brief = plan.get("brief") or {}
    for step, package in zip(steps, firm, strict=True):
        step["migration"] = {
            "program": brief.get("program"), "revision": brief.get("mapping_revision"), "package": package,
        }
    return without(steps, {ids[i] for i in left_out})


def waves(steps: list[dict], done: set[str] | None = None) -> list[list[str]]:
    """The steps in waves: each wave's steps need only steps of earlier waves, or steps already
    shipped (`done`, left out of the waves)."""
    done = set(done or ())
    by_id = {}
    for s in steps:
        if not _ID.match(s["id"]):
            raise SequenceError(f"Step id {s['id']!r}: lower-case letters, digits and dashes")
        if s["id"] in by_id:
            raise SequenceError(f"Step {s['id']} appears twice")
        by_id[s["id"]] = s
    for s in steps:
        for n in s.get("needs") or []:
            if n not in by_id and n not in done:
                raise SequenceError(f"Step {s['id']} needs {n}, which isn't a step of this program")
    placed: dict[str, int] = dict.fromkeys(done, -1)
    out: list[list[str]] = []
    todo = [s for s in steps if s["id"] not in done]
    while len(placed) < len(todo) + len(done):
        wave = [s["id"] for s in todo if s["id"] not in placed and all(n in placed for n in s.get("needs") or [])]
        if not wave:
            stuck = sorted(s["id"] for s in todo if s["id"] not in placed)
            raise SequenceError(f"These steps need each other, so none can go first: {', '.join(stuck)}")
        for sid in wave:
            placed[sid] = len(out)
        out.append(wave)
    return out


def without(steps: list[dict], dropped: set[str]) -> list[dict]:
    """The steps left when some are dropped: with every step that needs a dropped one, transitively."""
    gone = set(dropped)
    changed = True
    while changed:
        changed = False
        for s in steps:
            if s["id"] not in gone and any(n in gone for n in s.get("needs") or []):
                gone.add(s["id"])
                changed = True
    return [s for s in steps if s["id"] not in gone]


def check_wave(services, steps: list[dict]) -> list[str]:
    """Findings from the contract store for a wave's contract steps, or [] (none connected: the order
    alone keeps consumers safe)."""
    store = getattr(services, "contracts", None)
    if store is None or not callable(getattr(store, "check_step", None)):
        return []
    out = []
    for s in steps:
        if s.get("contract"):
            out += [f"{s['id']}: {f}" for f in store.check_step(s) or []]
    return out
