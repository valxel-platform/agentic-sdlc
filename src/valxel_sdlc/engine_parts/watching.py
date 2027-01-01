"""Waiting on the outside world: the watcher, external waits, release waits and connections."""

from __future__ import annotations

import logging
import threading
import time

from datetime import UTC, datetime, timedelta, timezone

from langgraph.types import Command

from .base import kind_of

log = logging.getLogger(__name__)


class WatchingMixin:
    """FeatureEngine's watching methods (valxel_sdlc.engine)."""

    def _wake_release_waits(self, thread_id: str) -> None:
        """A feature reaching its train or production, or a release being approved, can end another
        thread's release wait in the same product: check those now instead of on the watcher's tick."""
        self._wake_program_waits(thread_id)
        product_id = thread_id.split("-", 1)[0]
        for row in self.index.all():
            other = row["feature_id"]
            if row["product_id"] != product_id or other == thread_id or self.is_running(other):
                continue
            if kind_of(thread_id) == "feature" and row.get("kind") != "release":
                continue  # a feature's progress only matters to releases
            try:
                waiting = any(p.get("wait") in ("release_ready", "release_train") for p in self.pending(other))
                cmd = self._ready_wait(other) if waiting else None
            except Exception:
                continue
            if cmd is not None:
                try:
                    self._run(other, cmd)
                except Exception:
                    pass  # recorded in self.errors

    def _wake_program_waits(self, thread_id: str) -> None:
        """A program and its domains' threads wait on each other (roadmap.programs): a child initiative
        answering at G0 or its release moving wakes the program; the program's portfolio release, or
        it stopping, wakes its releases."""
        try:
            kind = kind_of(thread_id)
            s = self._state(thread_id) or {}
            if kind == "program":
                others = list((s.get("releases") or {}).values())
            elif kind == "release" and s.get("program"):
                others = [s["program"]]
            elif kind == "initiative" and s.get("program_id"):
                others = [s["program_id"]]
            else:
                return
        except Exception:  # noqa: BLE001 - the watcher's tick catches up
            return
        for other in others:
            if other != thread_id:
                self.poke_now(other)

    # --- external waits (CI, OpenChoreo builds and deployments) ---
    def _ready_wait(self, feature_id: str) -> Command | None:
        for p in self.pending(feature_id):
            if p["type"] == "external":
                res = self.waits.check(p)
                if res is not None:
                    return Command(resume={p["interrupt_id"]: res})
        return None

    def poke(self, feature_id: str) -> bool:
        """Check a feature's external wait now (the watcher's tick, or a GitHub webhook). Resumes
        in the background when the wait is over; returns whether it did."""
        if self.is_running(feature_id):
            return False
        try:
            cmd = self._ready_wait(feature_id)
        except Exception:
            return False
        if cmd is None:
            return False
        self._submit(feature_id, cmd)
        return True

    def waiting_on_external(self) -> list[str]:
        out = []
        for row in self.index.all():
            try:
                if any(p["type"] == "external" for p in self.pending(row["feature_id"])):
                    out.append(row["feature_id"])
            except Exception:
                continue
        return out

    def retry_notifications(self) -> int:
        """Messages a channel didn't take, sent again; not about a decision someone has made since."""
        def wanted(m: dict) -> bool:
            if m["kind"] != "needed":
                return True
            fid, _, interrupt_id = m["ref"].rpartition(":")
            try:
                return any(p["interrupt_id"] == interrupt_id for p in self.pending(fid))
            except KeyError:
                return False
        return self.services.notifier.retry(wanted)

    def check_connections(self) -> int:
        """Each workspace's connections, one cheap read each (valxel_sdlc.connections)."""
        conns = getattr(self.services, "connections", None)
        return conns.check_all() if conns is not None else 0

    def expire_transcripts(self) -> int:
        """Delete agent session transcripts older than a day (valxel_sdlc.sessions): resuming needs
        them only that long; the handoffs and session records stay."""
        from ..sessions import TranscriptStore

        gone = TranscriptStore(self.services.settings.artifact_dir).expire()
        if gone:
            log.info("Deleted %d session transcripts older than a day", gone)
        return gone

    def sweep_sandboxes(self) -> int:
        """Session folders and checkouts left behind: customer code nothing will use again."""
        from ..sandbox import sweep

        gone = sweep()
        if gone:
            log.info("Deleted %d session folders and checkouts left behind", gone)
        return gone

    def reload_registry(self) -> bool:
        """The registry, if it changed: in these settings, and the product-to-workspace map that row-level
        security reads (tenancy.refresh), so a new product's rows are its workspace's from the start."""
        from .. import registry_reload, tenancy

        services = getattr(self, "services")  # noqa: B009 - the engine's, as prune_eval_cases reads it
        settings = services.settings
        if not registry_reload.reload(settings):
            return False
        pool = getattr(services, "db_pool", None)
        if pool is not None:
            with tenancy.bound(tenancy.PLATFORM), pool.connection() as conn:
                tenancy.refresh(conn, settings.registry)
        return True

    def prune_eval_cases(self) -> int:
        """Eval cases keep agents' output (documents, a PR's title and body): kept for their window only."""
        store = getattr(getattr(self, "services", None), "evals", None)
        gone = store.prune() if store is not None and hasattr(store, "prune") else 0
        if gone:
            log.info("Deleted %d eval cases past their retention", gone)
        return gone

    def check_backups(self, now: float | None = None) -> str:
        """The VM tier's nightly backup (VALXEL_BACKUP_MARKER, written by the bundle's backup service)
        happened in the last 26 hours. Nothing to check where it isn't set."""
        import os
        import time as _time
        from pathlib import Path

        marker = os.environ.get("VALXEL_BACKUP_MARKER", "")
        if not marker:
            return "no backups to check here"
        p = Path(marker)
        if not p.exists():
            raise RuntimeError(f"No backup has finished yet ({marker} is missing)")
        last = datetime.strptime(p.read_text().strip(), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        age_h = ((now or _time.time()) - last.timestamp()) / 3600
        if age_h > 26:
            raise RuntimeError(f"The last backup finished {age_h:.0f} hours ago ({last.isoformat()})")
        return f"last backup {age_h:.1f} hours ago"

    def remove_drafts(self) -> int:
        """Finished features' working copies of their documents, once the product's repo holds the
        record and the retention time has passed (valxel_sdlc.drafts)."""
        from .. import drafts

        n = 0
        for row in self.index.all():
            try:
                state = self._state(row["feature_id"])
                if drafts.remove(self.services, self.cluster, {**state, "feature_id": row["feature_id"]}):
                    n += 1
            except Exception:
                log.exception("drafts of %s not removed", row.get("feature_id"))
        return n

    def catch_up_receipts(self) -> int:
        """ServiceNow receipts that never went (valxel_sdlc.ops.servicenow)."""
        catch = getattr(getattr(self.services, "changes", None), "catch_up", None)
        sent = catch() if catch is not None else 0
        if sent:
            log.info("Queued %d ServiceNow receipts that hadn't gone", sent)
        return sent

    def start_watcher(self, interval_s: float = 30.0) -> None:
        """Poll features that wait on CI or OpenChoreo. Every replica starts it; only the one that
        holds the watcher's lock polls (cluster.py)."""
        if self._watcher is not None:
            return

        def loop():
            from ..tenancy import PLATFORM, bound

            with bound(PLATFORM):  # the platform's own work, across workspaces (valxel_sdlc.tenancy)
                watch()

        def watch():
            from .. import metrics

            published = 0.0
            while not self._stop.wait(interval_s):
                if time.monotonic() - published >= 60:  # every replica: its counters, for the whole picture
                    published = time.monotonic()
                    try:
                        metrics.publish(self.cluster)
                    except Exception:  # the next minute tries again
                        log.warning("metrics not published", exc_info=True)
                if not self.cluster.leader("watcher"):
                    continue  # another replica watches; this one takes over if that one goes
                for fid in self.waiting_on_external():
                    self.poke(fid)
                self.jobs.tick(self.watcher_jobs())

        self._watcher = threading.Thread(target=loop, name="valxel-watcher", daemon=True)
        self._watcher.start()

    def ask_standards(self, repo: str, *, trigger: str, key: str) -> dict:
        """Ask for a repo to be put back on config/repos.yaml (standards_upkeep): ops' gates-rule check
        hands a drifted repo over through here."""
        from .. import standards_upkeep

        return standards_upkeep.request(self, repo, trigger=trigger, key=key)

    def count_run_deadlines(self) -> int:
        """Queued runs whose 5-minute start deadline passed before they started: late, counted once."""
        from .. import metrics
        from ..tenancy import PLATFORM, bound

        queue = getattr(self, "queue", None)
        if queue is None:
            return 0
        with bound(PLATFORM):
            n = queue.late()
        metrics.runs_late(n)
        return n

    def watcher_jobs(self) -> list:
        """The watcher's housekeeping, and how often each runs (watcher_jobs.py records how it goes)."""
        from .. import standards_upkeep
        from ..ops import alarm_queues, catch_up
        from ..ops.signals import retry_unplaced
        from ..watcher_jobs import DAILY, Job

        return [
            Job("recover_stranded", self.recover_stranded, 60),  # threads a replica dropped (recovery.py)
            Job("reload_registry", self.reload_registry, 60),  # a merged registration, live (registry_reload.py)
            Job("scale_estate_mapper", self.scale_estate_mapper, 300, stale_hours=1),  # type: ignore[attr-defined]  # (roadmap.py)
            Job("retry_notifications", self.retry_notifications, 60, stale_hours=1),  # (notify.py)
            Job("publish_audit", self.services.audit.relay, 0, stale_hours=1),  # the outbox, to the audit sink
            Job("check_tool_metrics", self._metrics_checker().run, 300, stale_hours=1),  # alerts (metrics.py)
            Job("count_run_deadlines", self.count_run_deadlines, 60, stale_hours=1),  # late starts (ADR 0013)
            # Alerts sent while the tool couldn't receive them, and resolutions it missed (T-196).
            Job("catch_up_signals", lambda: catch_up.run(self), 300, stale_hours=2),
            # Each data plane's cloud alarms, from the queue in its own account (T-199).
            Job("read_alarm_queues", lambda: alarm_queues.run(self), 30, stale_hours=1),
            Job("retry_unplaced", lambda: retry_unplaced(self), 300, stale_hours=1),  # (ops/signals.py)
            Job("anchor_audit_chains", self._audit_anchorer().run, 3600, stale_hours=3),  # (audit_anchors.py)
            Job("snapshot_inventories", self.snapshot_inventories, DAILY),  # one inventory snapshot a day
            Job("collect_outcomes", self.collect_outcomes, DAILY),  # readouts and goal trends move daily
            # The independent reviewer's eval cases: incidents and settled merges label them (T-145).
            Job("label_independent_reviews", self.label_independent_reviews, DAILY),  # type: ignore[attr-defined]
            Job("sweep_change_set_envs", self.sweep_change_set_envs, 900),  # environments left behind
            Job("upkeep_sweep", self.upkeep.sweep, DAILY),  # every repo's alerts, for missed webhooks
            Job("check_gates_rules", self.upkeep.gates_rules, DAILY),  # type: ignore[attr-defined]
            # Every managed repo back on config/repos.yaml, by the provisioning side (standards_upkeep).
            Job("standards_sweep", lambda: standards_upkeep.sweep(self), DAILY),
            # The managed-files pull requests those open: exactly the platform's copy merges by itself.
            Job("managed_files", lambda: standards_upkeep.managed_prs(self), 900),
            Job("upkeep_tick", self.upkeep.tick, 900),  # deadlines, fixes, Dependabot updates
            Job("prune_cluster_notes", lambda: self.cluster.prune(30), 3600),
            Job("collect_costs", self.collect_costs, 3600),  # cost data moves daily; hourly is plenty
            Job("review_costs", self.review_costs, 3600),
            # Targets and alerts against production: monthly, sooner after a postmortem's verdicts (ADR 0013).
            Job("review_observability", self.review_observability, DAILY),  # type: ignore[attr-defined]
            Job("review_agent_evals", self.review_agent_evals, DAILY),  # type: ignore[attr-defined]  # monthly per product
            Job("expire_transcripts", self.expire_transcripts, 3600),
            Job("sweep_sandboxes", self.sweep_sandboxes, 3600),  # folders a crashed worker left (T-121)
            Job("prune_eval_cases", self.prune_eval_cases, DAILY),  # past their retention (T-121)
            Job("remove_drafts", self.remove_drafts, DAILY),  # finished features' drafts (drafts.py)
            Job("warn_release_dates", self.warn_release_dates, DAILY),  # a week before a release's date
            Job("check_estates", self.check_estates, DAILY),  # domain maps against the registry (ADR 0016)
            Job("rebuild_links", self.rebuild_links, DAILY),  # what depends on what, from the record (ADR 0019)
            Job("refresh_mappings", self.refresh_mappings, DAILY),  # repos with new commits (ADR 0016)
            # VM tier: fails while the last backup is over 26 hours old, so it alerts within two (T-69).
            Job("check_backups", self.check_backups, 3600, stale_hours=2),
            Job("check_connections", self.check_connections, 3600),
            Job("catch_up_receipts", self.catch_up_receipts, 3600),
            Job("tool_health", self.tool_health, 3600),  # the tool's own agents against their baseline
        ]

    def rebuild_links(self) -> dict[str, str]:
        from ..knowledge.links import rebuild

        return rebuild(self.services)

    ESTATES_NOTE = "estate-check"

    def check_estates(self) -> list[dict]:
        """Every estate's domain map against the registry (valxel_sdlc.estate.check): the operators
        are told when they start to disagree, and again when they agree once more."""
        from .. import estate
        from ..notify import say

        findings = estate.check(self.services)
        before = bool(self.cluster.get(self.ESTATES_NOTE))
        if findings:
            say(self.jobs.alert, "The estates' domain maps and the registry disagree:\n" + estate.describe(findings),
                key=self.ESTATES_NOTE, severity="warning")
        elif before:
            say(self.jobs.alert, "The estates' domain maps agree with the registry again.", key=self.ESTATES_NOTE,
                resolved=True, severity="warning")
        self.cluster.put(self.ESTATES_NOTE, len(findings))
        return findings

    def _audit_anchorer(self):
        if getattr(self, "_anchorer", None) is None:
            from ..audit_anchors import Anchorer, ObjectAnchors

            self._anchorer = Anchorer(ObjectAnchors.from_env(), getattr(self.services, "workspaces", None),
                                      self.services.changes, self.services.audit)
        return self._anchorer

    def _metrics_checker(self):
        if getattr(self, "_metrics_check", None) is None:
            from ..metrics import Checker

            self._metrics_check = Checker(self, alert=self.jobs.alert)
        return self._metrics_check

    def tool_health(self) -> dict:
        """The tool's own health against its baseline, with alerts (valxel_sdlc.health)."""
        from .. import health

        return health.run(self)

    def sweep_change_set_envs(self) -> list[str]:
        """Delete change-set environments whose feature stopped, finished or outlived the product's
        time to live (valxel_sdlc.changeset_env). The merge train deletes them in the normal case."""
        from .. import changeset_env

        namespaces, ttl = set(), {}
        for pid in self.services.settings.registry:
            try:
                rt = self.services.snapshot(pid).product.runtime
            except Exception:
                continue
            if rt:
                namespaces.add(rt.get("namespace"))
                ttl[pid] = changeset_env.config(rt)["ttl_hours"]

        def is_active(fid: str):
            pid = fid.rsplit("-FEAT-", 1)[0]
            try:
                st = self._state(fid)
            except Exception:
                return False, ttl.get(pid, changeset_env.DEFAULTS["ttl_hours"])
            env = (st.get("change_set") or {}).get("env") or {}
            active = bool(st) and st.get("status") not in ("done", "aborted") and not env.get("deleted")
            return active, ttl.get(pid, changeset_env.DEFAULTS["ttl_hours"])

        return changeset_env.sweep(self.services, is_active, sorted(namespaces, key=str))

    def stop_watcher(self) -> None:
        self._stop.set()

    def poke_now(self, thread_id: str) -> None:
        if self.is_running(thread_id):
            return
        try:
            cmd = self._ready_wait(thread_id)
        except Exception:
            return
        if cmd is not None:
            try:
                self._run(thread_id, cmd)
            except Exception:
                pass

    def _release_waits(self, packet: dict) -> dict | None:
        if str(packet.get("wait", "")).startswith("program_"):  # programs and their releases (ADR 0016)
            return self._program_waits(packet)  # type: ignore[attr-defined]
        if packet.get("wait") == "mapper_job":
            return self._wait_mapper_job(packet)  # type: ignore[attr-defined]
        if packet["wait"] == "flag_step":
            from ..ops import rollout as ro

            pid, key = packet["product_id"], packet["flag"]
            touching = self._touching(pid, packet.get("components") or [])
            keys = list(packet.get("flags") or [key])
            off = [k for k in keys if self.services.flags.get(pid, k) is False or self.services.flags.percent(pid, k) == 0]
            if off:
                return {"status": "failure", "reason": f"{', '.join(off)} {'was' if len(off) == 1 else 'were'} turned off"}
            cohorts = self._cohorts(pid, keys, packet)
            goal = cohorts.pop("__goal__", None)
            # Any one component (or app) where its users fail more stops the step: the worst one per flag.
            worse = {}
            for k, groups in cohorts.items():
                bad = [r for r in groups.values() if r["verdict"] == "regression"]
                if bad:
                    worse[k] = max(bad, key=lambda r: (r["on_rate"] - r["off_rate"]) + ((r.get("slow") or {}).get("on_rate", 0) - (r.get("slow") or {}).get("off_rate", 0)))
            if worse:
                from ..ops.cohorts import describe

                return {"status": "failure", "regression": worse, "cohorts": cohorts,
                        "reason": ("users with it on fail more: " if any("errors" in r.get("worse", ["errors"]) for r in worse.values())
                                   else "users with it on are slower: ") + "; ".join(describe(k, r) for k, r in worse.items())}
            res = ro.check(on=self.services.flags.get(pid, key), percent=self.services.flags.percent(pid, key),
                           since=packet["since"], bake_minutes=int(packet.get("bake_minutes") or 60), incidents=touching,
                           stub=self.services.settings.mode == "stub")
            if res and res.get("status") == "success":
                res["cohorts"] = cohorts
                if goal:
                    res["goal_cohorts"] = goal
            return res
        if packet["wait"] == "analysis_report":
            agents = self.services.agents
            got = None
            if agents is not None:
                got = (agents.rca_report if packet.get("kind") == "rca" else agents.cost_report)(packet["report_id"])
            status = (got or {}).get("status")
            if status in ("completed", "failed"):
                return {"status": "success" if status == "completed" else "failure", "report_status": status,
                        "report": got.get("report"), "reason": "" if status == "completed" else "the analysis failed"}
            started = datetime.fromisoformat(str(packet["since"]).replace("Z", "+00:00"))
            if datetime.now(timezone.utc) - started > timedelta(minutes=float(packet.get("minutes") or 10)):
                return {"status": "failure", "report_status": "timed_out",
                        "reason": f"no report after {packet.get('minutes')} minutes"}
            return None
        if packet["wait"] == "corroboration":  # a second independent sender (ops/remediation.py min_sources)
            from ..ops.remediation import sources

            seen = sources(self.services.incident_signals(packet["feature_id"]))
            if len(seen) >= int(packet.get("need") or 2):
                return {"status": "success", "sources": seen}
            started = datetime.fromisoformat(str(packet["since"]).replace("Z", "+00:00"))
            if datetime.now(timezone.utc) - started > timedelta(minutes=float(packet.get("minutes") or 10)):
                return {"status": "failure", "sources": seen}
            return None
        if packet["wait"] == "incident_recovery":
            from ..ops.incident import recovery

            comp, pid = packet.get("component") or "", packet.get("product_id") or ""
            return recovery(self.services.signals.for_incident(packet["feature_id"]), packet["since"],
                            int(packet.get("minutes") or 240), quiet_minutes=int(packet.get("quiet") or 0),
                            errors=(lambda: self.error_lines(pid, comp)) if comp else None)
        if packet["wait"] == "fix_window":  # a held security fix before G6 (valxel_sdlc.upkeep)
            return self.upkeep.fix_window(packet)
        if packet["wait"] == "dependencies":  # what it depends on isn't live yet (T-107)
            unmet = self.dependencies_unmet(packet["feature_id"])
            return None if unmet else {"status": "success", "at": datetime.now(UTC).isoformat()}
        if packet["wait"] == "release_train":  # a feature waiting for its train's approval
            s = self._state(packet["release_id"])
            if packet["feature_id"] not in (s.get("features") or []) and s.get("status") not in ("", "planned"):
                # A security fix that joined but wasn't ready when the release closed its list: it
                # wasn't approved with it, so it goes to its own G6.
                self.services.findings.unjoin(packet["feature_id"])
                return {"status": "failure", "reason": f"it wasn't ready when {packet['release_id']} closed its list"}
            if s.get("status") in ("approved", "shipped"):
                return {"status": "success", "approver": s.get("approved_by", ""), "release_id": packet["release_id"]}
            if s.get("status") == "cancelled":
                return {"status": "failure", "reason": f"{packet['release_id']} was cancelled"}
            # A security fix riding along leaves a release that's late for its deadline: its own G6.
            late = self.upkeep.past_release_by(packet["feature_id"])
            if late:
                return {"status": "failure", "reason": late}
            return None
        # release_ready: every member is ready (launch: in production, flag off; train: waiting at
        # its train after staging) or was stopped.
        ready, dropped, lanes, flags, evidence = [], [], set(), {}, []
        # Security fixes that joined after the release was planned ride along when they're ready;
        # one that isn't yet doesn't hold the release up (valxel_sdlc.upkeep).
        joined = [f for f in (self.services.findings.joined(packet["release_id"]) if packet.get("release_id") else [])
                  if f not in packet["features"]]
        riding = [f for f in joined if any(p.get("wait") == "release_train" and p.get("release_id") == packet["release_id"]
                                          for p in self.pending(f))]
        # Who's in it now: features join and leave until they reach G6 (their own choice, `ship`).
        members = self.release_members(packet["release_id"]) if packet.get("release_id") else list(packet["features"])
        due = bool(packet.get("target_date")) and datetime.now(UTC).date().isoformat() >= packet["target_date"]
        if self.release_readiness(packet["release_id"])["not_started"] if packet.get("release_id") else False:
            # Planned features of its initiative haven't started: the list isn't complete. On its
            # date, its people decide: ship what's ready, or move the date (roadmap.graphs).
            return {"status": "due", "at": datetime.now(UTC).isoformat()} if due else None
        for fid in [*members, *riding]:
            s = self._state(fid)
            if s.get("status") == "aborted":
                dropped.append(fid)
                continue
            waiting = any(p.get("wait") == "release_train" for p in self.pending(fid))
            if packet["model"] == "launch":
                # In production with its flag off, or (no flag) held after staging like a train.
                ok = bool((s.get("release") or {}).get("production")) or waiting
            else:
                ok = waiting
            if not ok:
                return {"status": "due", "at": datetime.now(UTC).isoformat()} if due else None
            ready.append(fid)
            lanes |= set(s.get("lanes_touched") or [])
            if (s.get("release") or {}).get("flag"):
                flags[fid] = s["release"]["flag"]
            suites = [r for q in (s.get("quality") or {}).values() for r in q.get("suites", [])]
            passed = sum(1 for r in suites if r.get("state") == "passed")
            evidence.append(f"- {fid} {s.get('title', '')}: {len(s.get('pull_requests') or {})} pull requests, "
                            f"{passed}/{len(suites)} suites passed, {len(s.get('waivers') or [])} accepted risks, "
                            + (f"G5 by {g5}" if (g5 := ', '.join(g['approver'] for g in s.get('gate_decisions', []) if g['gate'] == 'g5'))
                               else f"no G5 needed (risk tier {s.get('risk_tier') or 'low'})"))
        return {"status": "success", "dropped": dropped, "lanes": sorted(lanes), "flags": flags,
                "evidence": "\n".join(evidence), "joined": [f for f in riding if f in ready],
                "members": [f for f in members if f not in dropped]}
