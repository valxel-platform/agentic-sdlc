"""What the web app and API show: one initiative or release, and a product's roadmap (the Git
record merged with the threads the engine is running, with progress computed from features)."""

from __future__ import annotations

from . import read_roadmap


def _live(f: dict) -> bool:
    """Released and visible: in production with its flag on (or released before flags)."""
    return f["status"] == "released" and f.get("flag_on") is not False


def _common(engine, thread_id: str, s: dict, kind: str) -> dict:
    snap = engine._g(thread_id).get_state(engine._config(thread_id))
    return {
        "feature_id": thread_id, "kind": kind, "product_id": s.get("product_id"), "title": s.get("title"),
        "created_by": s.get("created_by", ""), "status": s.get("status"), "running": engine.is_running(thread_id),
        "error": engine.errors.get(thread_id), "pending": engine.with_approvers(
            thread_id, [{"interrupt_id": i.id, **i.value} for i in snap.interrupts], s),
        "gate_decisions": s.get("gate_decisions", []), "events": s.get("events", []),
        "cost_usd": round(float(s.get("cost_usd", 0.0)), 4), "record_pr": s.get("record_pr") or {},
    }


def thread_view(engine, thread_id: str) -> dict:
    from ..thread_kinds import kind_of

    kind = kind_of(thread_id)
    s = engine._state(thread_id)
    if not s:
        raise KeyError(f"Unknown {kind} {thread_id}")
    out = _common(engine, thread_id, s, kind)
    if kind == "incident":
        from ..ops.firing import still_firing

        from ..ops.correlate import root

        signals = engine.services.signals.for_incident(thread_id)
        try:
            root_component, root_why = root(engine.services.snapshot(s["product_id"]), signals, s.get("component", ""))
        except Exception:
            root_component, root_why = s.get("component", ""), ""
        return out | {"root": {"component": root_component, "why": root_why},"severity": s.get("severity"), "component": s.get("component", ""),
                      "opened_at": s.get("opened_at", ""), "triage": s.get("triage", ""),
                      "actions": s.get("actions", []), "taken": s.get("taken", []), "links": s.get("links", {}),
                      "postmortem": s.get("postmortem", ""), "postmortem_review": s.get("postmortem_review") or {},
                      "product_cause": s.get("product_cause") or None,
                      "signals": signals, "firing": len(still_firing(signals)),
                      "suspects": engine.suspects(s["product_id"], s.get("component", ""))[:5],
                      "analysis": s.get("analysis") or {}, "escalated": bool(s.get("escalated"))}
    if kind == "inception":
        return out | {"vision": s.get("vision") or {}, "brief": s.get("brief", ""), "architecture": s.get("architecture", ""),
                      "roadmap": s.get("roadmap", ""), "reports": s.get("reports") or {}, "setup": s.get("setup") or {},
                      "research": s.get("research", ""), "diagrams": s.get("diagrams") or [],
                      "council": list((engine.services.settings.inception or {}).get("council") or [])}
    if kind == "review":
        return out | {"initiative_id": s.get("initiative_id", ""), "why": s.get("why", ""), "preview": s.get("preview", ""),
                      "evidence": s.get("evidence") or {}, "decision": s.get("decision") or {},
                      "opened": s.get("opened") or []}
    feats = engine.feature_summaries(s["product_id"])
    if kind == "initiative":
        d = s.get("draft") or {}
        linked = [f for f in feats if f.get("initiative_id") == thread_id]
        spent = sum(f["cost_usd"] for f in linked)
        started = {f["title"].lower() for f in linked}
        out |= {"request": s.get("request", ""), "content": s.get("content", ""), "draft": d,
                "research": s.get("research", ""), "research_report": s.get("research_report") or {},
                "findings": s.get("findings", []), "features": linked,
                "candidates": [{**c, "started": c["title"].lower() in started}
                               for c in engine.candidate_order(thread_id, d.get("candidates", []))],
                "budget_usd": d.get("budget_usd", 0.0), "spent_usd": round(spent, 2),
                "progress": {"released": sum(_live(f) for f in linked), "total": len(linked)}}
    else:
        by_id = {f["feature_id"]: f for f in feats}
        out |= {"model": s.get("model"), "target_date": s.get("target_date", ""), "initiative": s.get("initiative", ""),
                "notes": s.get("notes", ""), "evidence": s.get("evidence", ""), "approved_by": s.get("approved_by", ""),
                "dropped": s.get("dropped", []), "flags": s.get("flags", {}),
                "features": _members(engine, s, thread_id, by_id),
                # How many are ready and where the rest are (T-99).
                "readiness": engine.release_readiness(thread_id)}
    return out


def _members(engine, s: dict, release_id: str, by_id: dict) -> list[dict]:
    """The release's features; one turned off in production by an incident after the release shipped
    says so, with the incident (T-104): the rest of the release stays on."""
    off = engine.turned_off(s["product_id"]) if s.get("status") == "shipped" else {}
    out = []
    for fid in engine.release_members(release_id):
        f = dict(by_id.get(fid, {"feature_id": fid, "title": fid, "status": "unknown"}))
        if f.get("flag_on") is False and fid in off:
            f["turned_off_by"] = off[fid]
        out.append(f)
    return out


def product_roadmap(engine, product_id: str) -> dict:
    try:
        record = read_roadmap(engine.services, product_id)
        error = ""
    except Exception as exc:
        record, error = {"repo": "", "sha": "", "goals": [], "initiatives": [], "releases": []}, f"{type(exc).__name__}: {exc}"
    feats = engine.feature_summaries(product_id)
    running = {i["id"]: i for i in engine.initiative_summaries(product_id)}
    initiatives = []
    for i in record["initiatives"]:
        initiatives.append({**i, "record": "merged", **({"status": running[i["id"]]["status"]} if i["id"] in running
                                                         and running[i["id"]]["status"] == "dropped" else {})})
    for iid, i in running.items():
        if iid not in {x["id"] for x in initiatives}:
            initiatives.append({**i, "record": "pull request" if i["status"] == "approved" else "",
                                "measure": "", "scope": "product"})
    for i in initiatives:
        linked = [f for f in feats if f.get("initiative_id") == i["id"]]
        i["features"] = linked
        i["spent_usd"] = round(sum(f["cost_usd"] for f in linked), 2)
        i["progress"] = {"released": sum(_live(f) for f in linked), "total": len(linked),
                         "planned": len(i.get("candidates") or [])}
        started = {f["title"].lower() for f in linked}  # which planned features haven't started (T-100)
        i["candidates"] = [{**c, "started": c["title"].lower() in started}
                           for c in engine.candidate_order(i["id"], i.get("candidates") or [])]
    releases = {r["id"]: {**r, "record": "merged"} for r in record["releases"]}
    for row in engine._rows(product_id, "release"):
        v = thread_view(engine, row["feature_id"])
        releases[row["feature_id"]] = {**releases.get(row["feature_id"], {}), "id": row["feature_id"],
                                       "title": v["title"], "model": v["model"], "status": v["status"],
                                       "target_date": v["target_date"], "features": [f["feature_id"] for f in v["features"]],
                                       "initiative": v["initiative"],
                                       "record": releases.get(row["feature_id"], {}).get("record", "pull request")}
    from ..outcomes.readouts import product_outcomes

    outcomes = product_outcomes(engine, product_id, {"initiatives": initiatives})
    reviews = {}
    for r in engine.review_summaries(product_id):
        reviews.setdefault(r["initiative_id"], []).append(r)
    from ..outcomes.review import review_date

    for i in initiatives:
        i["outcome"] = outcomes["initiatives"].get(i["id"])
        when = review_date(i)
        i["review_by"] = when.isoformat() if when else ""
        i["reviews"] = reviews.get(i["id"], [])
    return {"product_id": product_id, "record": {"repo": record["repo"], "sha": record["sha"], "error": error},
            "goals": [{**g, "outcome": outcomes["goals"].get(g["id"])} for g in record["goals"]],
            "outcomes": {"wanted": outcomes["wanted"], "windows": outcomes["windows"],
                         "readouts": outcomes["features"], "min_cell": outcomes.get("min_cell")},
            "initiatives": initiatives, "releases": list(releases.values()),
            "unplanned": [f for f in feats if not f.get("initiative_id") and f["status"] == "in_progress"]}
