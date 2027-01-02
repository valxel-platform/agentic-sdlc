"""Initiatives, inceptions, releases, outcome reviews and change requests."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timezone
from typing import ClassVar

from langgraph.types import Command

from .base import kind_of

log = logging.getLogger(__name__)


class RoadmapMixin:
    """FeatureEngine's roadmap methods (valxel_sdlc.engine)."""

    def collect_outcomes(self, product_id: str | None = None) -> list[dict]:
        """Readouts that are due, each goal's weekly trend reading (valxel_sdlc.outcomes.readouts),
        then the initiative reviews that are due (outcomes/review.py)."""
        from ..outcomes import readouts

        taken = readouts.run(self, product_id)
        self.record_outcomes(taken)
        for pid in [product_id] if product_id else sorted({r["product_id"] for r in self.index.all()}):
            try:
                self.start_due_reviews(pid)
            except Exception:
                continue
        return taken

    def record_outcomes(self, taken: list[dict]) -> int:
        """Each feature with a readout whose number is in: its outcome.md in the product's governance
        repo, from all its readouts so far (valxel_sdlc.records.record_outcome). Never raises: the
        readouts are in the tool's database either way."""
        from .. import records
        from ..outcomes.readouts import final

        n = 0
        for fid in sorted({r["feature_id"] for r in taken if final(r)}):
            try:
                state = {**self._state(fid), "feature_id": fid}
                rows = [r for r in self.services.readings.readouts(state["product_id"]) if r["feature_id"] == fid]
                if records.record_outcome(self.services, state, rows).get("status") in ("merged", "open"):
                    n += 1
            except Exception:
                log.exception("outcome of %s not recorded", fid)
        return n

    def review_summaries(self, product_id: str) -> list[dict]:
        out = []
        for row in self._rows(product_id, "review"):
            s = self._state(row["feature_id"])
            out.append({"id": row["feature_id"], "initiative_id": s.get("initiative_id", ""), "title": s.get("title") or row["title"],
                        "status": s.get("status", "preparing"), "why": s.get("why", ""), "opened": s.get("opened") or []})
        return out

    def create_review(self, *, product_id: str, initiative_id: str, why: str, created_by: str = "valxel",
                      background: bool = False) -> str:
        """Ask the product council whether an initiative should continue, change course or stop."""
        open_ = [r["id"] for r in self.review_summaries(product_id)
                 if r["initiative_id"] == initiative_id and r["status"] in ("preparing", "waiting")]
        if open_:
            return open_[0]
        from ..outcomes.review import initiative_of

        i = initiative_of(self.services, product_id, initiative_id)
        tid = self._new_id(product_id, "review", f"Review: {i['title']}")
        inp = {"review_id": tid, "product_id": product_id, "initiative_id": initiative_id,
               "title": f"Review: {i['title']}", "why": why, "created_by": created_by, "status": "preparing"}
        self.bus.publish({"type": "feature.created", "feature_id": tid, "product_id": product_id})
        (self._submit if background else self._execute)(tid, inp)
        return tid

    def start_due_reviews(self, product_id: str, today=None) -> list[str]:
        from ..outcomes import review
        from ..outcomes.readouts import product_outcomes
        from ..roadmap import read_roadmap

        road = read_roadmap(self.services, product_id)
        outcomes = product_outcomes(self, product_id, road)
        return [self.create_review(product_id=product_id, initiative_id=i["id"], why=why, background=True)
                for i, why in review.due(self.services, product_id, road, outcomes, today)]

    def initiative_summaries(self, product_id: str) -> list[dict]:
        out = []
        for row in self._rows(product_id, "initiative"):
            s = self._state(row["feature_id"])
            d = s.get("draft") or {}
            out.append({"id": row["feature_id"], "title": s.get("title") or row["title"],
                        "status": s.get("status", "drafting"), "outcome": d.get("outcome", s.get("request", "")),
                        "goal": d.get("goal") or ((d.get("new_goal") or {}).get("title", "")), "horizon": d.get("horizon", ""),
                        "budget_usd": d.get("budget_usd", 0.0), "lanes": d.get("lanes", []),
                        "release_model": d.get("release_model", "launch"), "candidates": d.get("candidates", []),
                        "record_pr": (s.get("record_pr") or {}).get("url", ""), "program": s.get("program_id", "")})
        return out

    def create_initiative(self, *, product_id: str, title: str, request: str, created_by: str = "",
                          measure: str = "", horizon: str = "", background: bool = False,
                          research: str = "quick", program_id: str = "") -> str:
        self.services.snapshot(product_id)  # validates the product's governance
        iid = self._new_id(product_id, "initiative", title)
        inp = {"initiative_id": iid, "product_id": product_id, "title": title, "request": request,
               "created_by": created_by, "measure_hint": measure, "horizon_hint": horizon, "attempt": 0,
               "research_depth": research, "program_id": program_id}
        self.bus.publish({"type": "feature.created", "feature_id": iid, "product_id": product_id})
        (self._submit if background else self._execute)(iid, inp)
        return iid

    def resize(self, thread_id: str, *, by: str, background: bool = False) -> str:
        """A feature still at its first gate becomes an initiative, or an initiative not yet approved
        becomes one feature. What was written carries over; the old thread stops, saying where it went."""
        state = self._state(thread_id)
        kind = kind_of(thread_id)
        gate = {"feature": "g1", "initiative": "g0"}.get(kind)
        if gate is None:
            raise ValueError("Only a feature or an initiative can change size")
        waiting = [p for p in self.pending(thread_id) if p.get("gate") == gate]
        if not waiting:
            raise ValueError(f"{thread_id} can change size only while it waits at {gate.upper()}, before it's approved")
        if kind == "feature":
            new = self.create_initiative(product_id=state["product_id"], title=state["title"],
                                         request=state.get("description") or state["title"], created_by=by,
                                         background=background, research="quick")
        else:
            new = self.create(product_id=state["product_id"], title=state["title"], description=state.get("request", ""),
                              created_by=by, background=background,
                              not_duplicate_reason=f"Was initiative {thread_id}")
        self.decide(thread_id, waiting[0]["interrupt_id"],
                    {"decision": "abort", "approver": by,
                     "feedback": f"Became {'initiative' if kind == 'feature' else 'feature'} {new}"},
                    background=background)
        return new

    def change_request(self, feature_id: str, description: str, *, by: str) -> dict:
        """The person who asked changes what they asked for, before the build starts. The new request
        replaces the old; a gate waiting now goes back to its agents with the change as feedback."""
        import difflib as _difflib

        s = self._state(feature_id)
        if (s.get("approvals") or {}).get("g4"):
            raise ValueError("The build has started: start a follow-up feature for the change instead")
        if s.get("status") in ("done", "aborted"):
            raise ValueError("This feature has finished")
        old = s.get("description", "")
        if description.strip() == old.strip():
            raise ValueError("Nothing changed")
        if self.is_running(feature_id):
            raise RuntimeError("Agents are working on it right now: try again when it's waiting")
        added = [ln[2:] for ln in _difflib.ndiff(old.splitlines(), description.splitlines()) if ln.startswith("+ ")]
        removed = [ln[2:] for ln in _difflib.ndiff(old.splitlines(), description.splitlines()) if ln.startswith("- ")]
        note = ("The person who asked for this changed the request."
                + (" Added: " + " / ".join(added) if added else "") + (" Removed: " + " / ".join(removed) if removed else ""))
        _now = lambda: datetime.now(timezone.utc).isoformat()  # noqa: E731

        change = {"description": description.strip(),
                  "events": [{"at": _now(), "node": "request", "kind": "changed", "detail": note[:500], "by": by}]}
        gate = next((p for p in self.pending(feature_id) if p.get("type") == "gate" and "revise" in (p.get("allowed") or [])), None)
        if gate:  # the new request and the send-back in one step, so the agents revise against it
            self.decide(feature_id, gate["interrupt_id"], {"decision": "revise", "approver": by, "feedback": note,
                                                           "reason": "wrong_scope"}, background=True, update=change)
        else:
            self._g(feature_id).update_state(self._config(feature_id), change)
        return {"feature_id": feature_id, "sent_back": gate.get("gate") if gate else "", "note": note}

    # ------------------------------------------------------------------ no dead ends after approval

    def record_prs(self, thread_id: str) -> list[dict]:
        """The governance pull requests an approval opened, and whether each is merged yet."""
        import re as _re

        s = self._state(thread_id)
        out = []
        if s.get("record_pr", {}).get("url"):
            pr = s["record_pr"]
            out.append({"key": "record", "label": "Roadmap record", "url": pr["url"], "merged": bool(pr.get("merged")),
                        "repo": self.services.settings.entry(s["product_id"]).governance.full_name,
                        "number": pr.get("number") or int(_re.search(r"/pull/(\d+)", pr["url"]).group(1))})
        for st in (s.get("setup") or {}).get("steps") or []:
            if st.get("url") and st["step"] in ("governance_pr", "registry_pr"):
                out.append({"key": st["step"], "url": st["url"], "merged": bool(st.get("merged")), "repo": st["repo"],
                            "label": "Governance" if st["step"] == "governance_pr" else "Registry",
                            "number": int(_re.search(r"/pull/(\d+)", st["url"]).group(1))})
        return out

    def merge_record(self, thread_id: str, key: str, *, by: str) -> dict:
        """Merge one of those pull requests from the tool: the person approved it already, so no second
        click on GitHub. Branch protection still applies; GitHub's refusal is passed on."""
        pr = next((p for p in self.record_prs(thread_id) if p["key"] == key), None)
        if pr is None:
            raise KeyError(f"{thread_id} has no {key} pull request")
        if not pr["merged"]:
            res = self.services.github.merge(repo=pr["repo"], number=pr["number"], actor=by)
            if res.get("state") != "merged":
                raise RuntimeError(f"GitHub didn't merge {pr['url']}")
        s = self._state(thread_id)
        if key == "record":
            update = {"record_pr": {**s["record_pr"], "merged": True, "merged_by": by}}
        else:
            setup = dict(s.get("setup") or {})
            setup["steps"] = [{**st, "merged": True, "merged_by": by} if st["step"] == key else st
                              for st in setup.get("steps") or []]
            update = {"setup": setup}
        self._g(thread_id).update_state(self._config(thread_id), update)
        self.bus.publish({"type": "feature.updated", "feature_id": thread_id})
        return {**pr, "merged": True}

    def _queue(self) -> dict:
        import json as _json
        from pathlib import Path as _P

        p = _P(self.services.settings.artifact_dir) / "start-queues.json"
        try:
            return _json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
        except ValueError:
            return {}

    def _save_queue(self, q: dict) -> None:
        import json as _json
        from pathlib import Path as _P

        (_P(self.services.settings.artifact_dir) / "start-queues.json").write_text(_json.dumps(q), encoding="utf-8")

    # ------------------------------------------------------------------ feature order (T-105..T-107)

    _order_lock = __import__("threading").Lock()

    def past_design(self, feature_id: str) -> bool:
        """Its design is settled: G4 approved (or a later gate, where G4 was skipped), or it shipped."""
        s = self._state(feature_id)
        if s.get("status") == "done" or (s.get("release") or {}).get("production"):
            return True
        return any(g.get("gate") in ("g4", "g5", "g6") and g.get("decision") == "approve"
                   for g in s.get("gate_decisions") or [])

    def _started_candidates(self, initiative_id: str) -> dict[str, str]:
        """The initiative's started features by title (lower case) -> feature id; stopped ones left out."""
        pid = initiative_id.split("-", 1)[0]
        return {f["title"].lower(): f["feature_id"] for f in self.feature_summaries(pid)
                if f.get("initiative_id") == initiative_id and f.get("status") != "stopped"}

    def candidate_order(self, initiative_id: str, cands: list[dict]) -> list[dict]:
        """Each candidate with what it waits on: the candidates it needs that haven't passed G4 (T-106)."""
        started = self._started_candidates(initiative_id)
        out = []
        for c in cands:
            waiting = [n for n in c.get("needs") or []
                       if not (started.get(n.lower()) and self.past_design(started[n.lower()]))]
            out.append({**c, "needs": list(c.get("needs") or []), "waiting_on": waiting})
        return out

    def _initiative_candidates(self, initiative_id: str) -> list[dict]:
        s = self._state(initiative_id)
        if s.get("status") == "approved":
            return list((s.get("draft") or {}).get("candidates") or [])
        return list(self._merged_initiative(initiative_id.split("-", 1)[0], initiative_id).get("candidates") or [])

    def planned_needs(self, feature_id: str) -> dict[str, str]:
        """The started features G0 planned this one to build on: feature id -> title."""
        s = self._state(feature_id)
        iid = s.get("initiative_id") or ""
        if not iid:
            return {}
        me = next((c for c in self._initiative_candidates(iid) if c["title"].lower() == s.get("title", "").lower()), None)
        started = self._started_candidates(iid)
        return {started[n.lower()]: n for n in (me or {}).get("needs") or [] if n.lower() in started}

    def fully_on(self, s: dict) -> bool:
        """In production for everyone: no flag, or its flag on at 100%. Until then a feature using
        what it introduced depends on it (T-110)."""
        rel = s.get("release") or {}
        if not rel.get("production"):
            return False
        if not rel.get("flag"):
            return True
        if self._flag_on(s) is False:
            return False
        pct = rel.get("flag_percent")
        return pct is None or float(pct) >= 100

    def design_facts(self, product_id: str, exclude: str = "", *, include_full: bool = False) -> list[dict]:
        """What each of the product's designed features introduced (undo.introduces), for working
        out what a new design depends on. A feature on for everyone (fully_on) is part of the product
        by then, unless include_full. Features designed before this was kept get it once, from their
        approved HLD."""
        from .. import drafts
        from ..graph.phase import released_events
        from ..undo import facts

        out, released = [], None
        for row in self._rows(product_id, "feature"):
            fid = row["feature_id"]
            s = self._state(fid)
            if fid == exclude or s.get("status") in ("aborted", "stopped") or not self.past_design(fid):
                continue
            u = s.get("undo") or {}
            if ("introduces" not in u or "uses" not in u) and (s.get("artifacts") or {}).get("HLD"):
                try:
                    if released is None:
                        released = released_events(self.services, product_id)
                    u = {**facts(drafts.load(self.services, s, "HLD"), released), **{k: v for k, v in u.items()
                                                                          if k == "depends_on" and v}}
                    self._g(fid).update_state(self._config(fid), {"undo": u})
                except Exception:
                    log.info("%s: no design to read what it introduced", fid, exc_info=True)
                    continue
            if u.get("introduces") and (include_full or not self.fully_on(s)):
                out.append({"feature_id": fid, "title": s.get("title", ""), "introduces": u["introduces"]})
        return out

    def dependencies_unmet(self, feature_id: str) -> list[dict]:
        """What the feature depends on (its G4 list) that isn't live yet and doesn't ship in the same
        release (T-107): it can't reach production before them."""
        from ..undo import derived_from

        s = self._state(feature_id)
        u = s.get("undo") or {}
        mine = self.release_for(feature_id, active=True)
        # What it listed, and what its design uses from a feature not yet on for everyone: a
        # rollout dialled back after this one's G4 counts again (T-110).
        deps = list(dict.fromkeys([*(u.get("depends_on") or []), *derived_from(
            u.get("uses") or {}, self.design_facts(s.get("product_id", ""), exclude=feature_id))]))
        out = []
        for d in deps:
            ds = self._state(d)
            if not ds:
                continue  # not a feature the tool knows: nothing to wait for
            if self.fully_on(ds):
                continue
            other = self.release_for(d, active=True)
            if mine and other and other["id"] == mine["id"]:
                continue
            stopped = ds.get("status") in ("aborted", "stopped")
            rel = ds.get("release") or {}
            out.append({"feature_id": d, "title": ds.get("title", ""),
                        "where": "stopped: change this design, or stop this feature" if stopped
                        else "in production with its flag off" if rel.get("production") and self._flag_on(ds) is False
                        else f"on for {float(rel.get('flag_percent') or 0):g}% of users, not everyone"
                        if rel.get("production") else "not in production yet"})
        return out

    def _start_unblocked(self, feature_id: str) -> list[str]:
        """A feature passed G4: start its initiative's waiting candidates whose needs are all past G4."""
        started = []
        with self._order_lock:
            q = self._queue()
            due = []
            for key in [k for k in q if k.startswith("needs:")]:
                iid, e = key[len("needs:"):], q[key]
                try:
                    v = self.view(iid)
                except Exception:
                    log.warning("reading %s's waiting features failed", iid, exc_info=True)
                    continue
                cands = v["candidates"]
                for i in list(e["waiting"]):
                    c = cands[i] if i < len(cands) else None
                    if c is None or c["started"]:
                        e["waiting"].remove(i)
                    elif not c["waiting_on"]:
                        e["waiting"].remove(i)
                        due.append((iid, v["product_id"], c, e.get("by", "")))
                if e["waiting"]:
                    q[key] = e
                else:
                    q.pop(key)
            self._save_queue(q)  # claimed before starting: a step of the new feature doesn't start it twice
        for iid, pid, c, by in due:
            try:
                started.append(self.create(
                    product_id=pid, title=c["title"], description=c["description"], created_by=by, background=True,
                    initiative_id=iid, not_duplicate_reason=f"A candidate feature of {iid}, started once what it "
                                                            "needs passed G4"))
            except Exception:
                log.warning("starting %s of %s failed", c["title"], iid, exc_info=True)
        return started

    def start_candidates(self, initiative_id: str, indexes: list[int], *, order: str, by: str) -> dict:
        """Start an approved initiative's candidate features: together, or in order (the next starts
        when the one before reaches everyone). One that needs another candidate whose design isn't
        settled (G4) waits, and starts by itself once it is (T-106)."""
        v = self.view(initiative_id)
        if v["status"] != "approved":
            raise ValueError("Only an approved initiative's features can be started")
        cands = v["candidates"]
        chosen = [i for i in dict.fromkeys(indexes) if 0 <= i < len(cands) and not cands[i]["started"]]
        if not chosen:
            raise ValueError("Nothing to start: those features have started already")
        waiting = [i for i in chosen if cands[i].get("waiting_on")]
        picked = [i for i in chosen if i not in waiting]
        q = self._queue()
        if waiting:
            key = f"needs:{initiative_id}"
            q[key] = {"waiting": sorted(set((q.get(key) or {}).get("waiting", [])) | set(waiting)), "by": by}
            self._save_queue(q)
        if not picked:
            return {"started": [], "queued": [], "waiting": [
                {"title": cands[i]["title"], "on": cands[i]["waiting_on"]} for i in waiting]}
        first = picked if order == "together" else picked[:1]
        started = [self.create(product_id=v["product_id"], title=cands[i]["title"], description=cands[i]["description"],
                               created_by=by, background=True, initiative_id=initiative_id,
                               not_duplicate_reason=f"A candidate feature of {initiative_id}") for i in first]
        q = self._queue()
        if order == "sequence" and len(picked) > 1:
            q[initiative_id] = {"after": started[-1], "next": picked[1:], "by": by}
        else:
            q.pop(initiative_id, None)
        self._save_queue(q)
        return {"started": started, "queued": [cands[i]["title"] for i in picked[1:]] if order == "sequence" else [],
                "waiting": [{"title": cands[i]["title"], "on": cands[i]["waiting_on"]} for i in waiting]}

    def _start_next_in_order(self, feature_id: str) -> str | None:
        """A feature that reached everyone: start the next one its initiative queued after it."""
        q = self._queue()
        hit = next(((iid, e) for iid, e in q.items() if e.get("after") == feature_id), None)
        if hit is None:
            return None
        iid, e = hit
        s = self._state(feature_id)
        if s.get("status") != "done":
            return None
        try:
            v = self.view(iid)
            nxt = next((i for i in e["next"] if i < len(v["candidates"]) and not v["candidates"][i]["started"]), None)
            if nxt is None:
                q.pop(iid)
                self._save_queue(q)
                return None
            c = v["candidates"][nxt]
            if c.get("waiting_on"):  # it needs a candidate whose design isn't settled: it waits for that
                key = f"needs:{iid}"
                q[key] = {"waiting": sorted(set((q.get(key) or {}).get("waiting", [])) | {nxt}), "by": e.get("by", "")}
                rest = [i for i in e["next"] if i != nxt]
                if rest:
                    q[iid] = {**e, "next": rest}
                else:
                    q.pop(iid)
                self._save_queue(q)
                return None
            fid = self.create(product_id=v["product_id"], title=c["title"], description=c["description"],
                              created_by=e.get("by", ""), background=True, initiative_id=iid,
                              not_duplicate_reason=f"A candidate feature of {iid}, started in order")
        except Exception:
            log.warning("starting the next feature of %s failed", iid, exc_info=True)
            return None
        rest = [i for i in e["next"] if i != nxt]
        if rest:
            q[iid] = {**e, "after": fid, "next": rest}
        else:
            q.pop(iid)
        self._save_queue(q)
        return fid

    def start_first_feature(self, inception_id: str, *, by: str) -> str:
        """After inception: the first initiative's first feature, once the product is registered."""
        from ..inception import formats
        from ..inception.setup import ids

        s = self._state(inception_id)
        if s.get("status") != "set_up":
            raise ValueError("The product isn't set up yet: approve the product gate first")
        pid = ids(s["brief"])["product_id"]
        if pid not in self.services.settings.registry:
            raise ValueError(f"{pid} isn't registered yet: merge the governance and registry pull requests, then "
                             "reload the config")
        inis = [i for i in formats.initiatives(s.get("roadmap", "")) if i.get("id")]
        if not inis or not inis[0]["features"]:
            raise ValueError("The roadmap has no first feature to start")
        f = inis[0]["features"][0]
        return self.create(product_id=pid, title=f["title"], description=f.get("does", ""), created_by=by,
                           background=True, initiative_id=f"{pid}-INI-1")

    def create_inception(self, vision, *, created_by: str = "", background: bool = False) -> str:
        """Start a product inception: the brief first, then the product council's brief gate."""
        from dataclasses import asdict

        from .. import estate
        from ..inception.graph import PRODUCT_ID

        if not vision.existing and vision.workspace:  # a workspace's second domain needs its estate first (ADR 0016)
            estate.require_for_new_domain(self.services.settings, vision.workspace, vision.estate_org)
        tid = self._new_id(PRODUCT_ID, "inception", vision.name, workspace=vision.workspace or "")
        inp = {
            "inception_id": tid,
            "product_id": PRODUCT_ID,
            "title": vision.name,
            "vision": asdict(vision),
            "created_by": created_by,
            "status": "researching",
        }
        self.bus.publish({"type": "feature.created", "feature_id": tid, "product_id": PRODUCT_ID})
        (self._submit if background else self._execute)(tid, inp)
        return tid

    def inception_summaries(self) -> list[dict]:
        from ..inception.graph import PRODUCT_ID

        out = []
        for row in self._rows(PRODUCT_ID, "inception"):
            s = self._state(row["feature_id"])
            v = s.get("vision") or {}
            out.append({"id": row["feature_id"], "title": s.get("title") or row["title"], "org": v.get("org", ""),
                        "existing": bool(v.get("existing")), "product_id": v.get("product_id", ""),
                        "status": s.get("status", "drafting_brief"), "created_by": s.get("created_by", ""),
                        "cost_usd": round(float(s.get("cost_usd", 0.0)), 4),
                        "running": self.is_running(row["feature_id"])})
        return out

    def approved_initiative(self, product_id: str, initiative_id: str) -> dict | None:
        """An initiative features may link to: approved at G0 (record merged or still a PR)."""
        for i in self.initiative_summaries(product_id):
            if i["id"] == initiative_id:
                return i if i["status"] == "approved" else None
        from ..roadmap import read_roadmap

        try:
            for i in read_roadmap(self.services, product_id)["initiatives"]:
                if i["id"] == initiative_id and i["status"] in ("approved", "active"):
                    return i
        except Exception:
            return None
        return None

    def roadmap_fit(self, state: dict) -> dict:
        """For G1: the initiative a feature serves and what is left of its envelope, or 'unplanned'."""
        iid = state.get("initiative_id")
        if not iid:
            return {"unplanned": True}
        i = self.approved_initiative(state["product_id"], iid) or {"id": iid, "title": iid}
        spent = sum(f["cost_usd"] for f in self.feature_summaries(state["product_id"]) if f.get("initiative_id") == iid)
        envelope = float(i.get("budget_usd") or 0)
        return {"initiative": {k: i.get(k) for k in ("id", "title", "goal", "horizon", "release_model")},
                "budget_usd": envelope, "spent_usd": round(spent, 2), "remaining_usd": round(envelope - spent, 2),
                "over": bool(envelope) and spent > envelope}

    # ------------------------------------------------------------------ how a feature ships

    def initiative_release(self, initiative_id: str, *, create: bool = True) -> dict | None:
        """The release planned with an approved initiative (its release model launch or train, its
        date, its must-have features), created the first time it's needed. None for 'each'."""
        pid = initiative_id.split("-", 1)[0]
        for row in self._rows(pid, "release"):
            s = self._state(row["feature_id"])
            if s.get("initiative") == initiative_id and s.get("status") != "cancelled":
                return {"id": row["feature_id"], "model": s.get("model", "launch"), "status": s.get("status", ""),
                        "open": s.get("status", "") in ("", "planned")}
        if not create:
            return None
        s = self._state(initiative_id)
        d = s.get("draft") or {}
        if s.get("status") != "approved":  # not approved here: a merged record (an inception's initiatives)
            d = self._merged_initiative(pid, initiative_id)
            s = {"title": d.get("title", ""), "created_by": d.get("approved_by", ""),
                 "program_id": d.get("program", "")} if d else {}
            if not d or d.get("status") not in ("approved", "active"):
                return None
        program = s.get("program_id") or d.get("program", "")
        model = "launch" if program else d.get("release_model")  # a program's share launches with the program
        if model not in ("launch", "train"):
            return None
        rid = self.create_release(product_id=pid, title=s.get("title") or initiative_id, model=model,
                                  features=[], target_date=d.get("target_date", ""), initiative=initiative_id,
                                  candidates=d.get("candidates") or [], created_by=s.get("created_by", ""),
                                  program=program)
        return {"id": rid, "model": model, "status": "planned", "open": True}

    def _merged_initiative(self, product_id: str, initiative_id: str) -> dict:
        from ..roadmap import read_roadmap

        try:
            inis = read_roadmap(self.services, product_id)["initiatives"]
        except Exception:  # noqa: BLE001 - no readable record: ships on its own, as before
            return {}
        return next((i for i in inis if i["id"] == initiative_id), {})

    def default_ship(self, initiative_id: str) -> dict:
        rel = self.initiative_release(initiative_id)
        if rel and rel["open"]:
            return {"release_id": rel["id"], "why": f"With {initiative_id}'s release ({rel['model']})"}
        if rel:
            return {"own": True, "why": f"{initiative_id}'s release {rel['id']} has closed its list: on its own"}
        return {"own": True, "why": f"{initiative_id} ships each feature on its own"}

    def open_releases(self, product_id: str) -> list[dict]:
        """Releases a feature can still join: planned, list not closed."""
        out = []
        for row in self._rows(product_id, "release"):
            s = self._state(row["feature_id"])
            if s.get("status", "") in ("", "planned"):
                out.append({"id": row["feature_id"], "title": s.get("title", ""), "model": s.get("model", "launch"),
                            "target_date": s.get("target_date", ""), "initiative": s.get("initiative", "")})
        return out

    def set_ship(self, feature_id: str, release_id: str, *, by: str) -> dict:
        """Change how a feature ships until G6: join an open release, or ship on its own ("")."""
        s = self._state(feature_id)
        if not s:
            raise KeyError(f"Unknown feature {feature_id}")
        if s.get("status") in ("done", "aborted") or (s.get("approvals") or {}).get("g6") or any(
                p.get("gate") == "g6" or p.get("wait") == "release_train" for p in self.pending(feature_id)):
            raise ValueError(f"{feature_id} has reached G6: how it ships is decided")
        if release_id:
            rel = next((r for r in self.open_releases(s["product_id"]) if r["id"] == release_id), None)
            if rel is None:
                raise ValueError(f"{release_id} isn't an open release of {s['product_id']}")
            ship = {"release_id": release_id, "chosen": True, "why": f"Joined by {by}"}
        else:
            ship = {"own": True, "chosen": True, "why": f"On its own, by {by}"}
        _at = datetime.now(UTC).isoformat()
        self._g(feature_id).update_state(self._config(feature_id), {"ship": ship, "events": [
            {"at": _at, "node": "ship", "kind": "changed", "by": by,
             "detail": f"Ships with {release_id}" if release_id else "Ships on its own"}]})
        return ship

    def release_leave(self, release_id: str, feature_ids: list[str], why: str) -> None:
        """Features that weren't ready on their release's date ship on their own (T-98)."""
        for fid in feature_ids:
            try:
                _at = datetime.now(UTC).isoformat()
                self._g(fid).update_state(self._config(fid), {
                    "ship": {"own": True, "chosen": True, "why": why},
                    "events": [{"at": _at, "node": "ship", "kind": "left_release", "detail": f"{why}: ships on its own",
                                "release_id": release_id}]})
            except Exception:
                log.exception("%s didn't leave %s", fid, release_id)

    WARN_DAYS = 7

    def warn_release_dates(self, today: str | None = None) -> list[str]:
        """A week before a release's date (VALXEL_RELEASE_WARN_DAYS), tell its people which features
        aren't on track (not yet ready, or not started). Once per release and date."""
        import os
        from datetime import date, timedelta

        today = today or datetime.now(UTC).date().isoformat()
        days = int(os.environ.get("VALXEL_RELEASE_WARN_DAYS") or self.WARN_DAYS)
        horizon = (date.fromisoformat(today) + timedelta(days=days)).isoformat()
        warned = []
        for row in self.index.all():
            if row.get("kind") != "release":
                continue
            s = self._state(row["feature_id"])
            when = s.get("target_date") or ""
            if s.get("status", "") not in ("", "planned") or not when or not (today <= when <= horizon):
                continue
            r = self.release_readiness(row["feature_id"])
            behind = [f"{f['feature_id']} {f['title']} ({dict(self.READINESS)[f['group']].lower()})"
                      for f in r["features"] if f["group"] not in ("ready", "stopped")]
            behind += [f"{c['title']} (not started)" for c in r["not_started"]]
            if not behind:
                continue
            try:
                approvers = self.services.snapshot(s["product_id"]).product.approvers.get("release", [])
            except Exception:
                approvers = []
            text = (f"{r['says']}, with {when} {(date.fromisoformat(when) - date.fromisoformat(today)).days} days away."
                    "\nNot on track: " + "; ".join(behind))
            ref = f"{row['feature_id']}:date:{when}"
            self.services.notifier.notice(row["feature_id"], s.get("title", ""), text, approvers, ref)
            if ref in self.services.notifier.announced:  # told now, or earlier
                warned.append(row["feature_id"])
        return warned

    def release_members(self, release_id: str) -> list[str]:
        """A release's features: the ones it was created with, and the ones whose own choice points at
        it (G1, or a change before G6); a feature that chose otherwise since isn't one."""
        s = self._state(release_id)
        pid = s.get("product_id") or release_id.split("-", 1)[0]
        out = []
        for fid in s.get("features") or []:
            ship = (self._state(fid) or {}).get("ship") or {}
            # Listed when the release was made, unless it has since chosen otherwise.
            if ship.get("release_id") == release_id or not (ship.get("chosen") or ship.get("release_id")):
                out.append(fid)
        for row in self.index.all():
            if row["product_id"] != pid or row.get("kind", "feature") != "feature" or row["feature_id"] in out:
                continue
            if ((self._state(row["feature_id"]) or {}).get("ship") or {}).get("release_id") == release_id:
                out.append(row["feature_id"])
        return out

    # Where each member is, for the release page and its gate (T-99), in the order shown.
    READINESS = (("ready", "Ready"), ("checking", "Being checked"), ("building", "Building"),
                 ("design", "In design"), ("not_started", "Not started"), ("stopped", "Stopped"))
    _STAGE_GROUP: ClassVar[dict[str, str]] = {**dict.fromkeys(("discovery", "g1", "spec", "g2", "design", "g3", "architecture", "g4"), "design"),
                    **dict.fromkeys(("plan", "build", "g5"), "building"), **dict.fromkeys(("release", "g6"), "checking")}

    def release_readiness(self, release_id: str) -> dict:
        """How many of a release's features are ready, and where the others are: being checked
        (staging), building (plan to G5), in design (discovery to G4), not started (its initiative's
        planned features nobody has started), or stopped. Must-haves marked."""
        s = self._state(release_id)
        pid = s.get("product_id") or release_id.split("-", 1)[0]
        model = s.get("model", "launch")
        members = self.release_members(release_id)
        summaries = {f["feature_id"]: f for f in self.feature_summaries(pid)}
        cands = s.get("candidates") or []
        must_titles = {c["title"].lower() for c in cands if c.get("must")}
        initiative_titles = {f["title"].lower() for f in summaries.values()
                             if s.get("initiative") and f.get("initiative_id") == s.get("initiative")}
        rows = []
        for fid in members:
            f = summaries.get(fid) or {"feature_id": fid, "title": fid, "status": "unknown", "stage": ""}
            st = self._state(fid) or {}
            waiting = any(p.get("wait") == "release_train" for p in self.pending(fid))
            if f["status"] == "stopped":
                group = "stopped"
            elif waiting or f["status"] == "released" or (model == "launch" and (st.get("release") or {}).get("production")):
                group = "ready"  # train: held after staging; launch: in production with its flag off
            else:
                group = self._STAGE_GROUP.get((f.get("stage") or "").lower(), "building")  # "G1" or "spec"
            rows.append({"feature_id": fid, "title": f["title"], "group": group, "stage": f.get("stage", ""),
                         "must": f["title"].lower() in must_titles})
        not_started = [{"title": c["title"], "must": bool(c.get("must"))} for c in cands
                       if c["title"].lower() not in initiative_titles]
        counts = {k: 0 for k, _ in self.READINESS}
        for r in rows:
            counts[r["group"]] += 1
        counts["not_started"] = len(not_started)
        musts = [r for r in rows if r["must"]] + [c for c in not_started if c["must"]]
        missing = [r.get("feature_id") or r["title"] for r in musts if r.get("group") != "ready"]
        return {"release_id": release_id, "model": model, "target_date": s.get("target_date", ""),
                "status": s.get("status", ""), "counts": counts,
                "total": len(rows) - counts["stopped"] + len(not_started), "ready": counts["ready"],
                "features": rows, "not_started": not_started,
                "must": {"total": len(musts), "ready": len(musts) - len(missing), "missing": missing},
                "says": summary_line(counts, len(rows) - counts["stopped"] + len(not_started), musts, missing)}

    def release_for(self, feature_id: str, *, active: bool = False) -> dict | None:
        """The latest release a feature was put in. Cancelled ones count (a feature's G6 replays the
        same steps on resume), unless `active` asks for releases still under way."""
        product_id = feature_id.split("-", 1)[0]
        ship = (self._state(feature_id) or {}).get("ship") or {}
        if ship.get("release_id"):  # its own choice (G1, or a change before G6) comes first
            s = self._state(ship["release_id"])
            if s and not (active and s.get("status") == "cancelled"):
                return {"id": ship["release_id"], "model": s.get("model", "launch"), "status": s.get("status", "")}
        if ship.get("own") and ship.get("chosen"):
            return None  # it chose to ship on its own, whatever release listed it before
        found = None
        for row in self._rows(product_id, "release"):
            s = self._state(row["feature_id"])
            if feature_id in (s.get("features") or []) and not (active and s.get("status") == "cancelled"):
                found = {"id": row["feature_id"], "model": s.get("model", "launch"), "status": s.get("status", "")}
        if found is None:  # a security fix that joined a release after it was planned (valxel_sdlc.upkeep)
            rid = self.services.findings.release_of(feature_id) if getattr(self.services, "findings", None) else None
            if rid:
                s = self._state(rid)
                if not (active and s.get("status") == "cancelled"):
                    found = {"id": rid, "model": s.get("model", "launch"), "status": s.get("status", "")}
        return found

    def create_release(self, *, product_id: str, title: str, model: str, features: list[str], target_date: str = "",
                       initiative: str = "", created_by: str = "", background: bool = False,
                       candidates: list[dict] | None = None, program: str = "") -> str:
        if model not in ("launch", "train"):
            raise ValueError("model must be launch (default) or train")
        if not features and not initiative:
            raise ValueError("A release needs at least one feature, or an initiative whose features it gathers")
        known = {f["feature_id"]: f for f in self.feature_summaries(product_id)}
        for fid in features:  # a planned release from an initiative may start empty: its features join as they start
            f = known.get(fid)
            if not f:
                raise ValueError(f"{fid} is not a feature of {product_id}")
            if f["status"] != "in_progress":
                raise ValueError(f"{fid} is {f['status']}; only features still in progress can join a release")
            if (self._state(fid).get("approvals") or {}).get("g6"):
                raise ValueError(f"{fid} has already passed G6")
            other = self.release_for(fid, active=True)
            if other:
                raise ValueError(f"{fid} is already in {other['id']}")
        rid = self._new_id(product_id, "release", title)
        inp = {"release_id": rid, "product_id": product_id, "title": title, "model": model,
               "features": list(dict.fromkeys(features)), "target_date": target_date, "initiative": initiative,
               "created_by": created_by, "program": program,
               # The initiative's planned features ({title, must}): the ones not started yet keep it waiting.
               "candidates": [{"title": c["title"], "must": bool(c.get("must"))} for c in candidates or []]}
        self.bus.publish({"type": "feature.created", "feature_id": rid, "product_id": product_id})
        (self._submit if background else self._execute)(rid, inp)
        return rid


    # ------------------------------------------------------------------ programs (ADR 0016)

    def create_program(
        self,
        *,
        workspace: str,
        title: str,
        request: str,
        changes: list[dict] | None = None,
        contracts: list[dict] | None = None,
        created_by: str = "",
        background: bool = False,
        plans: list[dict] | None = None,
    ) -> str:
        """Start a program across a workspace's domains: its steps from plain changes and contract
        changes (roadmap.sequence), then G1-P. Needs the workspace's estate."""
        from .. import estate
        from ..roadmap import sequence
        from ..roadmap.programs import PRODUCT_ID

        if estate.estate_of(self.services.settings, workspace) is None:
            raise estate.EstateError(
                f"{workspace} has no estate: a program runs across an estate's domains "
                f"(valxel estate create --workspace {workspace})"
            )
        steps = sequence.steps_from(list(changes or []), list(contracts or []))
        services = self.services
        approved = estate.read_estate(services, workspace) if plans else {}
        for ask in plans or []:  # Estate Mapper's draft plans ({domain, program}): their packages become steps
            if services.estate_mapper is None:
                raise estate.EstateError("Estate Mapper isn't set up here, so its plans can't be read")
            have = {st["id"] for st in steps}
            owners = estate.component_map(approved)
            domain, program = ask["domain"], ask["program"]
            if approved["workspace"] != workspace or domain not in owners.values():
                raise estate.EstateError(f"No approved component map for {domain} in {workspace}")
            draft = services.estate_mapper.plan(
                workspace, domain, program, components=owners, revision=approved["sha"]
            )
            brief = draft.get("brief") or {}
            if (brief.get("domain"), brief.get("program"), brief.get("mapping_revision")) != (
                domain, program, approved["sha"]
            ):
                raise estate.EstateError("The draft does not match the requested program and approved map")
            more = sequence.steps_from_plan(domain, draft)
            for step in more:
                migration = step["migration"]
                migration["domain"] = domain
                migration["map_id"] = estate.mapping_id(approved, domain, migration["package"])
                if not migration["map_id"]:
                    raise estate.EstateError(f"{step['id']} has no verified component scope in {domain}")
            if have & {st["id"] for st in more}:
                raise sequence.SequenceError(f"{ask['domain']}'s plan repeats a step id already in this program")
            steps += more
        if not steps:
            raise sequence.SequenceError("A program needs at least one domain change or contract change")
        sequence.waves(steps)  # refuses a cycle or an unknown need now, not at G1-P
        tid = self._new_id(PRODUCT_ID, "program", title, workspace=workspace)
        inp = {
            "program_id": tid,
            "product_id": PRODUCT_ID,
            "workspace": workspace,
            "title": title,
            "request": request,
            "created_by": created_by,
            "steps": steps,
            "status": "planning",
        }
        self.bus.publish({"type": "feature.created", "feature_id": tid, "product_id": PRODUCT_ID})
        (self._submit if background else self._execute)(tid, inp)
        return tid

    def program_summaries(self, workspaces: list[str] | None = None) -> list[dict]:
        from ..roadmap.programs import PRODUCT_ID

        out = []
        for row in self._rows(PRODUCT_ID, "program"):
            s = self._state(row["feature_id"])
            if workspaces is not None and s.get("workspace") not in workspaces:
                continue
            out.append({"id": row["feature_id"], "title": s.get("title") or row["title"],
                        "workspace": s.get("workspace", ""), "status": s.get("status", "planning"),
                        "steps": len(s.get("steps") or []), "waves_left": len(s.get("waves") or []),
                        "created_by": s.get("created_by", ""), "running": self.is_running(row["feature_id"])})
        return out

    def program_view(self, program_id: str) -> dict:
        """A program and where each domain's share is: its child initiative, that initiative's status,
        its release and the release's status; what's blocked and on whom."""
        s = self._state(program_id)
        if not s or s.get("product_id") != "ESTATE":
            raise KeyError(f"Unknown program {program_id}")
        children = s.get("children") or {}
        shipped = set(s.get("shipped") or [])
        current = set((s.get("waves") or [[]])[0]) if s.get("waves") else set()
        steps = []
        for st in s.get("steps") or []:
            iid = children.get(st["id"], "")
            cs = self._state(iid) if iid else {}
            rel = self.initiative_release(iid, create=False) if iid else None
            waiting = [p for p in self.pending(iid)] if iid else []
            steps.append({**st, "product_id": (s.get("domains") or {}).get(st["domain"], ""), "initiative": iid,
                          "initiative_status": cs.get("status", "") if cs else "",
                          "release": (rel or {}).get("id", ""), "release_status": (rel or {}).get("status", ""),
                          "where": ("shipped" if st["id"] in shipped else "this wave" if st["id"] in current
                                    else "later" if iid == "" else "asked"),
                          "blocked_on": [{"gate": p.get("gate", ""), "approvers": p.get("approvers") or []}
                                         for p in waiting if p.get("type") == "gate"]})
        return {"id": program_id, "title": s.get("title", ""), "workspace": s.get("workspace", ""),
                "status": s.get("status", "planning"), "request": s.get("request", ""),
                "waves": s.get("waves") or [], "shipped": sorted(shipped), "steps": steps,
                "releases": s.get("releases") or {}, "approved_by": s.get("approved_by", ""),
                "findings": s.get("findings") or [], "record_pr": (s.get("record_pr") or {}).get("url", ""),
                "pending": [{k: p.get(k) for k in ("interrupt_id", "type", "gate", "wait", "label", "approvers")}
                            for p in self.pending(program_id)],
                "events": (s.get("events") or [])[-30:]}

    def program_roll_back(self, program_id: str, releases: dict) -> list[str]:
        """Turn off every flag a program's wave turned on, in every domain, and record each change.
        Returns the flags turned off."""
        from ..ops.changes import new as new_change

        off = []
        for rid in releases.values():
            rs = self._state(rid) or {}
            pid = rs.get("product_id") or rid.split("-", 1)[0]
            for fid, key in (rs.get("flags") or {}).items():
                try:
                    self.services.flags.set(pid, key, False, actor=f"program {program_id}")
                    off.append(f"{pid}:{key}")
                except Exception:
                    log.warning("%s: couldn't turn off %s in %s", program_id, key, pid, exc_info=True)
                    continue
                if getattr(self.services, "changes", None) is not None:
                    try:
                        self.services.changes.record(new_change(
                            key=f"{program_id}:{rid}:rollback:{key}", product_id=pid, kind="flag", type="standard",
                            action="flag_off", summary=f"{program_id} rolled back together: {key} off",
                            targets=[{"kind": "flag", "name": key, "on": False, "feature_id": fid}], release_id=rid,
                            requested_by=f"program {program_id}", approved_by=[],
                            evidence={"why": "another domain's release in the same program wave stopped or failed"}))
                    except Exception:
                        log.warning("%s: rollback of %s not recorded", program_id, key, exc_info=True)
        return off

    def _accepted_mapping(self, workspace: str) -> dict:
        """Without an estate repo, only a recorded human approval can seed the next mapping."""
        from ..roadmap.estate_mapping import PRODUCT_ID

        for row in reversed(list(self._rows(PRODUCT_ID, "mapping"))):
            if row.get("workspace") and row["workspace"] != workspace:
                continue
            state = self._state(row["feature_id"])
            if (state.get("workspace") == workspace and state.get("status") == "recorded"
                    and state.get("record", {}).get("kept") and len(state.get("domains", {})) == 1):
                return {"domains": state["domains"], "catalogs": state.get("catalogs", {}),
                        "revision": row["feature_id"]}
        return {}

    def create_mapping(
        self,
        *,
        workspace: str,
        repos: list[str],
        prefix: str = "",
        estate_org: str = "",
        created_by: str = "",
        background: bool = False,
        mode: str = "",
        previous: dict | None = None,
    ) -> str:
        """Read a workspace's existing systems with Estate Mapper: a person approves the repos first. With no
        repos and an estate_org, it creates the workspace's estate from its registered products instead
        (mode "estate"); the refresh job passes mode "refresh" for repos an earlier mapping read."""
        import re

        from .. import estate
        from ..integrations.estate_mapper import EstateMapperError
        from ..roadmap.estate_mapping import PRODUCT_ID

        services = self.services
        settings = services.settings
        if not repos and estate_org:
            mode = "estate"
            if estate.estate_of(settings, workspace) is not None:
                raise ValueError(f"{workspace} already has an estate")
        elif services.estate_mapper is None:
            raise EstateMapperError("Estate Mapper isn't set up here (VALXEL_ESTATE_MAPPER_URL)")
        bad = [r for r in repos if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+", r)]
        if (not repos and mode != "estate") or bad:
            raise ValueError(f"Name repos as org/repo: {', '.join(bad) or 'none given'}")
        title = (
            f"Create {workspace}'s estate in {estate_org}"
            if mode == "estate"
            else f"{'Refresh' if mode == 'refresh' else 'Estate Mapper'} {len(repos)} repos in "
            f"{', '.join(sorted({r.split('/', 1)[0] for r in repos}))}"
        )
        with self._create_lock:  # the check and the new thread together: two starts can't both pass it
            if busy := self._estate_in_flight(workspace):
                raise ValueError(
                    f"{busy} may create {workspace}'s estate and its registry pull request isn't merged yet: "
                    "start the next batch once it is, so the workspace doesn't get two estates"
                )
            if dup := self._repos_in_flight(workspace, repos):
                busy, same = dup
                raise ValueError(
                    f"{busy} is already mapping {', '.join(same)} in {workspace}: leave them out of this "
                    "mapping, or start it once that one finishes, so the same code isn't read twice"
                )
            tid = self._new_id_locked(PRODUCT_ID, "mapping", title, workspace)
            self._mapping_repos[tid] = list(repos)
        inp = {
            "mapping_id": tid,
            "product_id": PRODUCT_ID,
            "workspace": workspace,
            "title": title,
            "created_by": created_by,
            "repos": list(dict.fromkeys(repos)),
            "prefix": prefix,
            "estate_org": estate_org,
            "estate_repo": f"{estate_org}/{estate.DEFAULT_REPO}" if mode == "estate" else "",
            "mode": mode,
            "previous": previous or {},
            "accepted": self._accepted_mapping(workspace) if not estate.estate_of(settings, workspace) else {},
            "status": "awaiting_scope",
        }
        self.bus.publish({"type": "feature.created", "feature_id": tid, "product_id": PRODUCT_ID})
        (self._submit if background else self._execute)(tid, inp)
        return tid

    def _estate_in_flight(self, workspace: str) -> str:
        """A mapping in a workspace with no estate yet that may still create one: unfinished, or
        recorded with an estate whose registry entry isn't merged. '' when there's none."""
        from .. import estate
        from ..roadmap.estate_mapping import PRODUCT_ID

        if estate.estate_of(self.services.settings, workspace) is not None:
            return ""
        for row in self._rows(PRODUCT_ID, "mapping"):
            s = self._state(row["feature_id"])
            if (s.get("workspace") or row.get("workspace")) != workspace:  # a just-created one has no state yet
                continue
            fid, status = row["feature_id"], s.get("status", "awaiting_scope")
            if status == "recorded" and s.get("estate_repo"):
                return fid
            if status == "failed" and (self.pending(fid) or self.is_running(fid)):  # its retry gate is open
                return fid
            if status not in ("recorded", "unchanged", "dropped", "failed"):
                return fid
        return ""

    def _repos_in_flight(self, workspace: str, repos: list[str]) -> tuple[str, list[str]] | None:
        """An unfinished mapping in this workspace that reads any of these repos, and which ones.
        Mappings with distinct repos run side by side; only their recording takes turns."""
        from ..roadmap.estate_mapping import PRODUCT_ID

        wanted = {r.lower() for r in repos}
        for row in self._rows(PRODUCT_ID, "mapping"):
            fid, s = row["feature_id"], self._state(row["feature_id"])
            if (s.get("workspace") or row.get("workspace")) != workspace:
                continue
            status = s.get("status", "awaiting_scope")
            open_retry = status == "failed" and (self.pending(fid) or self.is_running(fid))
            if status in ("recorded", "unchanged", "dropped", "failed") and not open_retry:
                continue
            theirs = s.get("repos") or self._mapping_repos.get(fid) or []
            if same := sorted(r for r in theirs if r.lower() in wanted):
                return fid, same
        return None

    def mapped_repos(self, workspace: str) -> list[dict]:
        """The repos a workspace's recorded mappings read, and which mapping read each last."""
        from ..roadmap.estate_mapping import PRODUCT_ID

        out: dict[str, str] = {}
        for row in self._rows(PRODUCT_ID, "mapping"):
            s = self._state(row["feature_id"])
            if s.get("workspace") == workspace and s.get("status") in ("recorded", "unchanged"):
                out |= dict.fromkeys(s.get("repos") or [], row["feature_id"])
        return [{"repo": r, "mapping": rid} for r, rid in sorted(out.items())]

    def scale_estate_mapper(self) -> int | None:
        """Estate Mapper's pods back to none once no mapping has been reading code for its idle time
        (integrations/estate_mapper.py). Only ever down to none: a pod taken away mid-job would interrupt it."""
        scale = getattr(self.services.estate_mapper, "scale", None)
        if scale is None:
            return None
        return scale.idle(sum(1 for r in self.mapping_summaries() if r["status"] == "mapping"))

    def refresh_mappings(self) -> list[str]:
        """Daily: re-read the repos recorded mappings cover that have new commits since. Their
        approvers already approved reading them; a person is asked only if the domain map changes."""
        from ..roadmap.estate_mapping import PRODUCT_ID

        last: dict[str, dict] = {}  # workspace -> repo -> the latest mapping that read it
        newest: dict[str, dict] = {}  # workspace -> its latest mapping (rows come oldest first)
        for row in self._rows(PRODUCT_ID, "mapping"):
            s = self._state(row["feature_id"])
            if s.get("status") in ("recorded", "unchanged") and s.get("mode") != "estate":
                newest[s["workspace"]] = s
                for r in s.get("repos") or []:
                    last.setdefault(s["workspace"], {})[r] = s
        started = []
        for ws, repos in sorted(last.items()):
            changed = [r for r, s in sorted(repos.items()) if self._moved(r, (s.get("heads") or {}).get(r, ""))]
            if not changed:
                continue
            try:
                started.append(
                    self.create_mapping(
                        workspace=ws,
                        repos=changed,
                        prefix=newest[ws].get("prefix", ""),
                        created_by="valxel (daily refresh)",
                        mode="refresh",
                        previous=newest[ws].get("domains") or {},
                        background=True,
                    )
                )
            except Exception as exc:  # noqa: BLE001 - one mapping still in flight there, or Estate Mapper down: tomorrow
                log.info("refresh of %s skipped: %s", ws, exc)
        return started

    def _moved(self, repo: str, sha: str) -> bool:
        try:
            now = self.services.github.head_sha(repo=repo) or ""
        except Exception:  # noqa: BLE001 - can't tell: leave it for tomorrow
            return False
        return bool(now) and now != sha

    def mapping_summaries(self, workspaces: list[str] | None = None) -> list[dict]:
        from ..roadmap.estate_mapping import PRODUCT_ID

        out = []
        for row in self._rows(PRODUCT_ID, "mapping"):
            s = self._state(row["feature_id"])
            ws = s.get("workspace") or row.get("workspace") or ""  # a just-created one has no state yet
            if workspaces is not None and ws not in workspaces:
                continue
            out.append(
                {
                    "id": row["feature_id"],
                    "title": s.get("title") or row["title"],
                    "workspace": ws,
                    "status": s.get("status", "awaiting_scope"),
                    "repos": len(s.get("repos") or []),
                    "domains": sorted(s.get("domains") or {}),
                    "created_by": s.get("created_by", ""),
                    "running": self.is_running(row["feature_id"]),
                }
            )
        return out

    def mapping_view(self, mapping_id: str) -> dict:
        s = self._state(mapping_id)
        if not s or "mapping_id" not in s:
            raise KeyError(f"Unknown mapping {mapping_id}")
        return {
            "id": mapping_id,
            "title": s.get("title", ""),
            "workspace": s.get("workspace", ""),
            "status": s.get("status", ""),
            "repos": s.get("repos") or [],
            "prefix": s.get("prefix", ""),
            "estate_org": s.get("estate_org", ""),
            "estate_repo": s.get("estate_repo", ""),
            "batch": s.get("batch") or 0,
            "delta": s.get("delta") or {},
            "job": s.get("job") or {},
            "record": s.get("record") or {},
            "domains": [
                {
                    "id": did,
                    "org": d.get("org") or "",
                    "repos": [r.get("repo") for r in d.get("repos") or []],
                    "depends_on": sorted(d.get("depends_on") or {}),
                    "level": d.get("level") or "L0",
                    "record_supports": d.get("record_supports") or "",
                }
                for did, d in sorted((s.get("domains") or {}).items())
            ],
            "pending": [
                {k: p.get(k) for k in _PENDING_KEYS}
                for p in self.pending(mapping_id)
            ],
            "events": (s.get("events") or [])[-30:],
        }

    def _wait_mapper_job(self, packet: dict) -> dict | None:
        """A mapping's Estate Mapper job: done, failed, or still reading. Its grant is withdrawn before the
        thread hears it's over, so a job that stalled or was paused can't go on reading."""
        from ..integrations.estate_mapper import JOB_GRANT_S, EstateMapperError

        mapper = self.services.estate_mapper
        if not packet["job_id"]:  # it may have started unconfirmed: over once its grant is withdrawn, or expired
            reason = "Estate Mapper didn't confirm the job, so its approval was withdrawn"
            try:
                mapper.withdraw(packet["workspace"], packet["grant_id"])
            except EstateMapperError as exc:
                if (datetime.now(UTC) - datetime.fromisoformat(packet["since"])).total_seconds() < JOB_GRANT_S:
                    log.warning("%s: a job may still be reading: %s", packet.get("feature_id"), exc)
                    return None
                reason = "Estate Mapper didn't confirm the job, and its approval has expired"
            return {"status": "failure", "job": {"stage": "failed", "error": reason}, "reason": reason}
        try:
            job = mapper.job(packet["workspace"], packet["job_id"])
            over = self._mapper_job_over(packet, job)
            if over and packet.get("grant_id"):
                mapper.withdraw(packet["workspace"], packet["grant_id"])
        except EstateMapperError as exc:
            log.warning("%s: Estate Mapper job %s: %s", packet.get("feature_id"), packet["job_id"], exc)
            return None  # unreachable for now: the watcher asks again
        return over

    def _mapper_job_over(self, packet: dict, job: dict) -> dict | None:
        from ..pause import why

        paused = why(packet["workspace"], getattr(self.services.workspaces, "paused", None))
        if paused and job.get("stage") == "done":
            return None  # the next batch waits until the workspace is resumed
        summary = {k: job.get(k) for k in ("stage", "repos", "error", "counts", "updated_at")}
        if job.get("stage") == "done":
            return {"status": "success", "job": summary}
        if job.get("stage") == "failed":
            return {"status": "failure", "job": summary, "reason": str(job.get("error") or "the job failed")}
        if paused:
            return {"status": "failure", "job": {**summary, "error": paused}, "reason": paused}
        if stalled := _stalled(job.get("updated_at")):
            return {"status": "failure", "job": summary, "reason": stalled}
        return None

    def stop_mapping(self, mapping_id: str, by: str) -> None:
        """Withdraw the running job's approval: Estate Mapper stops at its next check, and the mapping waits
        at its retry gate. Raises if Estate Mapper didn't take it, so nobody is told it stopped when it hasn't."""
        def reading() -> dict:
            wait = next((p for p in self.pending(mapping_id) if p.get("wait") == "mapper_job"), None)
            if wait is None or self.is_running(mapping_id):
                raise ValueError(f"{mapping_id} isn't reading code now")
            return wait

        wait = reading()
        self.services.estate_mapper.withdraw(wait["workspace"], wait["grant_id"])
        with self._create_lock:  # two people stopping it resume the thread once
            if reading()["interrupt_id"] == wait["interrupt_id"]:
                reason = f"stopped by {by}"
                self._submit(mapping_id, Command(resume={wait["interrupt_id"]: {
                    "status": "failure", "reason": reason, "job": {"stage": "failed", "error": reason}}}))

    def _program_waits(self, packet: dict) -> dict | None:
        """The program's waits and its releases' (roadmap.programs): domains answering at G0, their
        releases ready, the portfolio release decided, every release shipped."""
        handler = {"program_release": self._wait_program_release, "program_children": self._wait_program_children,
                   "program_ready": self._wait_program_ready,
                   "program_launched": self._wait_program_launched}.get(packet["wait"])
        return handler(packet) if handler else None

    def _wait_program_release(self, packet: dict) -> dict | None:
        """A child release waiting for its program's portfolio release."""
        p = self._state(packet["program_id"])
        if p.get("status") in ("dropped", "rolled_back"):
            return {"status": "failure", "reason": f"program {packet['program_id']} stopped"}
        if p.get("status") == "launching" and packet["release_id"] in (p.get("releases") or {}).values():
            return {"status": "success", "approver": p.get("approved_by", "")}
        return None

    def _wait_program_children(self, packet: dict) -> dict | None:
        """Every domain of the wave has accepted (G0 approved) or declined (dropped) its share."""
        children = packet.get("children") or {}
        statuses = {sid: (self._state(iid) or {}).get("status", "") for sid, iid in children.items()}
        if any(st not in ("approved", "dropped") for st in statuses.values()):
            return None
        return {"status": "success", "approved": [k for k, v in statuses.items() if v == "approved"],
                "declined": [k for k, v in statuses.items() if v == "dropped"]}

    def _wait_program_ready(self, packet: dict) -> dict | None:
        """Every child's release has its features in production, dark, and waits for the program."""
        releases: dict[str, str] = {}
        for iid in (packet.get("children") or {}).values():
            rel = self.initiative_release(iid, create=False)
            if rel is None:
                return None  # its features haven't started, so it has no release yet
            if rel["status"] == "cancelled":
                return {"status": "failure", "releases": releases, "reason": f"{rel['id']} ({iid}) was cancelled"}
            if not any(p.get("wait") == "program_release" for p in self.pending(rel["id"])):
                return None
            releases[iid] = rel["id"]
        return {"status": "success", "releases": releases}

    def _wait_program_launched(self, packet: dict) -> dict | None:
        """Every release of the wave has shipped, or one stopped."""
        for iid, rid in (packet.get("releases") or {}).items():
            st = (self._state(rid) or {}).get("status", "")
            if st == "cancelled":
                return {"status": "failure", "reason": f"{rid} ({iid}) stopped"}
            if st != "shipped":
                return None
        return {"status": "success"}

def summary_line(counts: dict, total: int, musts: list, missing: list) -> str:
    """'6 of 10 ready; 2 building; 1 in design; 1 not started; must-haves 4 of 5 ready'."""
    words = {"checking": "being checked", "building": "building", "design": "in design",
             "not_started": "not started", "stopped": "stopped"}
    parts = [f"{counts['ready']} of {total} ready"] + [f"{counts[k]} {w}" for k, w in words.items() if counts.get(k)]
    if musts:
        parts.append(f"must-haves {len(musts) - len(missing)} of {len(musts)} ready")
    return "; ".join(parts)


_PENDING_KEYS = ("interrupt_id", "type", "gate", "wait", "label", "approvers", "allowed", "needs")
MAPPER_STALL_S = 30 * 60  # Estate Mapper saves its job after every mapped unit: this long without one, it's stuck


def _stalled(updated_at, now=None) -> str:
    """Why an Estate Mapper job counts as stalled, or '' while it's still moving (or doesn't say)."""
    try:
        at = datetime.fromisoformat(str(updated_at).replace("Z", "+00:00"))
    except ValueError:
        return ""
    if at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    idle = ((now or datetime.now(UTC)) - at).total_seconds()
    return f"stalled: no progress from Estate Mapper for {int(idle // 60)} minutes" if idle > MAPPER_STALL_S else ""
