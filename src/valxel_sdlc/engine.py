"""FeatureEngine: start features, list the gate inbox, record human decisions, resume threads."""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from langgraph.types import Command

from . import trace_links
from .cluster import Busy, Cluster, LeaseLost, MemoryCluster, Notes
from .engine_parts.base import (  # noqa: F401 - importable from valxel_sdlc.engine as before
    EXPEDITED,
    KINDS,
    RAIL,
    WAIT_STATION,
    FeatureIndex,
    InMemoryIndex,
    PostgresIndex,
    kind_of,
    openchoreo_auth,
    rail,
)
from .engine_parts.costs import CostsMixin
from .engine_parts.operations import OperationsMixin
from .engine_parts.recovery import RecoveryMixin
from .engine_parts.roadmap import RoadmapMixin
from .engine_parts.watching import WatchingMixin
from .events import EventBus
from .gateway import summarize
from .graph import build_pipeline
from .graph.pipeline import normalize
from .knowledge import proposals
from .services import Services
from .waits import WaitChecker
from .worksync import InMemoryLinkStore, WorkSync

log = logging.getLogger(__name__)
APPROVERS_S = 300  # how long the approvers read for a page hold; a decision always reads them again


def _taken(claim, feature_id: str) -> bool:
    """A queued run that's no longer this worker's (run_queue.Claim): another ran it meanwhile."""
    if claim is None or claim.still_ours():
        return False
    log.warning("%s: a queued run another worker finished was skipped", feature_id)
    return True


def _finish(claim, feature_id: str, lease) -> None:
    """Take a queued run that ended off the queue (run_queue.Claim), while this replica still holds
    the thread's lock. Lost it (LeaseLost): the run goes back for another worker instead."""
    if claim is None or not lease.alive():
        return
    try:
        claim.finished()
    except Exception:  # the worker's own done() tries again
        log.exception("%s: couldn't take the finished run off the queue", feature_id)


class FeatureEngine(WatchingMixin, RoadmapMixin, OperationsMixin, CostsMixin, RecoveryMixin):
    def __init__(self, services: Services, checkpointer, index: FeatureIndex | None = None,
                 bus: EventBus | None = None, workers: int = 4, work: WorkSync | None = None,
                 cluster: Cluster | None = None, queue=None) -> None:
        self.services = services
        # With a run queue (run_queue.py), work is queued here and run by `valxel worker`.
        self.queue = queue
        # Several replicas: thread locks, the watcher's leadership and shared notes (cluster.py).
        self.cluster: Cluster = cluster or MemoryCluster()
        from .inception.graph import build_inception_graph
        from .ops.incident import build_incident_graph
        from .ops.signals import InMemorySignalStore
        from .outcomes.review import build_review_graph
        from .roadmap.estate_mapping import build_mapping_graph
        from .roadmap.graphs import build_initiative_graph, build_release_graph
        from .roadmap.programs import build_program_graph
        from .tenancy import thread_bound

        # Writes LangGraph commits from its own worker threads carry no scope: they belong to the
        # thread's own workspace (valxel_sdlc.tenancy). Looked up once per thread.
        self._thread_ws: dict[str, str] = {}
        checkpointer = thread_bound(checkpointer, self._cached_workspace) if checkpointer is not None else None
        self.checkpointer = checkpointer
        self.graph = build_pipeline(services, checkpointer=checkpointer)
        self.graphs = {"feature": self.graph,
                       "initiative": build_initiative_graph(services, checkpointer=checkpointer),
                       "release": build_release_graph(services, checkpointer=checkpointer),
                       "incident": build_incident_graph(services, checkpointer=checkpointer),
                       "inception": build_inception_graph(services, checkpointer=checkpointer),
                       "review": build_review_graph(services, checkpointer=checkpointer),
                       "program": build_program_graph(services, checkpointer=checkpointer),
                       "mapping": build_mapping_graph(services, checkpointer=checkpointer)}
        if getattr(services, "signals", None) is None:
            services.signals = InMemorySignalStore()
        if getattr(services, "readings", None) is None:
            from .outcomes.store import InMemoryReadingStore

            services.readings = InMemoryReadingStore()
        if getattr(services, "effort", None) is None:
            from .pilot import InMemoryEffortStore

            services.effort = InMemoryEffortStore()
        if getattr(services, "gate_outcomes", None) is None:
            from .confidence import InMemoryOutcomeStore

            services.gate_outcomes = InMemoryOutcomeStore()
        if getattr(services, "knowledge_selections", None) is None:
            from .knowledge.selector import InMemorySelectionStore

            services.knowledge_selections = InMemorySelectionStore()
        if getattr(services, "knowledge_links", None) is None:
            from .knowledge.links import InMemoryRecordLinks

            services.knowledge_links = InMemoryRecordLinks()
        if getattr(services, "provision_queue", None) is None:
            from .provision_queue import InMemoryProvisionQueue

            services.provision_queue = InMemoryProvisionQueue()
        if getattr(services, "lessons", None) is None:
            from .lessons import InMemoryLessonStore

            services.lessons = InMemoryLessonStore()
        from .ops import cost

        if getattr(services, "costs", None) is None:
            services.costs = cost.default_sources(services.settings)
        if getattr(services, "cost_reviews", None) is None:
            services.cost_reviews = cost.InMemoryCostReviews()
        if getattr(services, "alarms", None) is None:
            from .ops.alarms import InMemoryAlarmBoard

            services.alarms = InMemoryAlarmBoard()
        if getattr(services, "cost_ledger", None) is None:
            from .finops.ledger import InMemoryCostLedger

            services.cost_ledger = InMemoryCostLedger()
        # Days after release when each feature's cost is reviewed against its plan.
        self.cost_review_days = tuple(float(d) for d in (os.environ.get("VALXEL_COST_REVIEW_DAYS") or "7,30").split(",")
                                      if d.strip())
        self.cost_tolerance = float(os.environ.get("VALXEL_COST_TOLERANCE") or 0.2)
        self.index = index or InMemoryIndex()
        self._create_lock = threading.Lock()
        # Each mapping's repos from its start, before its state is written.
        self._mapping_repos: dict[str, list[str]] = {}
        services.features = self.feature_summaries  # what the product has built, for agents and G4
        services.initiatives = self.initiative_summaries
        # A program asks a domain through its intake (ADR 0016): the child initiative runs on its own.
        services.program_ask = lambda **kw: self.create_initiative(**kw, background=True)
        services.program_roll_back = self.program_roll_back
        services.feature_titles = lambda ids: {i: (self._state(i).get("title") or i) for i in ids}
        services.release_waits = self._release_waits
        services.release_for = self.release_for
        services.open_releases = self.open_releases  # G1: the releases a feature could join (T-96)
        services.release_readiness = self.release_readiness  # the release gate's summary (T-99)
        services.release_leave = self.release_leave  # late features on a release's date (T-98)
        services.design_facts = self.design_facts  # what other features introduced (T-105)
        services.planned_needs = self.planned_needs  # what G0 planned a feature to build on (T-106)
        services.dependencies_unmet = self.dependencies_unmet  # held before release until they're live (T-107)
        services.roadmap_fit = self.roadmap_fit
        services.incident_signals = lambda iid: services.signals.for_incident(iid)
        services.suspects = self.suspects
        services.built_by = lambda product_id, version: trace_links.built_by(self, product_id, version)
        services.undo_plan = self.undo_plan  # the smallest undo first (ops/undo.py, T-104)
        services.feature_state = self._state
        services.flag_of = lambda fid: (self._state(fid).get("release") or {}).get("flag", "")
        services.start_hotfix = self.start_hotfix
        services.create_feature = self.create  # an initiative review opens intents (outcomes/review.py)
        services.start_intent_change = self.start_intent_change
        services.close_incident = lambda iid: services.signals.close(iid)
        self.merged: dict[str, str] = {}  # incident -> the one it was merged into
        services.merged_into = self.merged.get
        services.incidents = self.incident_summaries
        if getattr(services, "changes", None) is None:
            from .ops.changes import InMemoryChangeLog

            services.changes = InMemoryChangeLog()
        from .ops.servicenow import InMemoryReceipts, ServiceNowReceipts, WithReceipts

        if getattr(services, "change_receipts", None) is None:
            services.change_receipts = InMemoryReceipts()
        if not isinstance(services.changes, WithReceipts):
            services.changes = WithReceipts(services.changes, ServiceNowReceipts(
                lambda pid: (services.snapshot(pid).product.tools or {}).get("change_management"),
                services.change_receipts))
        # The tool's own audit trail, to the audit sink (valxel_sdlc.audit_events).
        if getattr(services, "audit", None) is None:
            from .audit_events import Auditor, InMemoryOutbox, sink_from_env

            services.audit = Auditor(InMemoryOutbox(), sink_from_env())
        services.changes.on_record = self._audit_change
        if getattr(services, "workspaces", None) is not None:
            services.workspaces.store.on_audit = services.audit.from_workspace
        if getattr(services, "inventory_snapshots", None) is None:
            from .ops.inventory import InMemorySnapshots

            services.inventory_snapshots = InMemorySnapshots()
        if getattr(services, "aws_tags", None) is None:
            from .ops.inventory import aws_tags_from_env

            ws = services.workspaces
            services.aws_tags = aws_tags_from_env(getattr(ws, "workspace_of", None))
        # Scan upkeep: security findings on products' default branches (valxel_sdlc.upkeep).
        from .upkeep.service import Upkeep

        self.upkeep = Upkeep(self)
        if getattr(services, "agents", None) is None:
            from .integrations.openchoreo_agents import from_env as agents_from_env

            services.agents = agents_from_env(services.settings, openchoreo_auth())
        services.remediation_record = self.remediation_record
        services.shadow_record = self.shadow_record
        services.feature_info = self.feature_info
        # Asked once, across replicas and repeated steps (cluster.py): what a graph step asks another
        # system to start, so a step run again after a crash doesn't ask twice.
        services.ask_once, services.unask = self.cluster.claim, self.cluster.unclaim
        if (notifier := getattr(services, "notifier", None)) is not None:
            notifier.cluster = self.cluster  # what a channel didn't take, for any replica to retry
        services.cluster = self.cluster  # shared notes the pipeline reads (safe mode: valxel_sdlc.safe_mode)
        if getattr(services, "cohort_logs", None) is None:
            from .ops.cohorts import from_env as cohorts_from_env

            services.cohort_logs = cohorts_from_env(openchoreo_auth())
        if getattr(services, "pager", None) is None:
            from .ops.paging import from_env

            services.pager = from_env(os.environ.get("VALXEL_PUBLIC_URL") or "http://localhost:8080")
        self.bus = bus or EventBus()
        from . import (
            agent_steps,  # what agents are doing, live on the feature's page (T-112)
        )

        agent_steps.configure(self.bus.publish, keep=lambda fid, steps: self.cluster.put(f"steps:{fid}", steps),
                              audit=self._audit_agent_action)
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="feature")
        self.running: set[str] = set()  # queued or running on this replica
        self.errors = Notes(self.cluster, "error")  # a thread's last error, whichever replica ran it
        from .watcher_jobs import Jobs

        self.jobs = Jobs(self.cluster)  # the watcher's housekeeping and its health (watcher_jobs.py)
        from .checkpoint_archive import Archive

        # Regulated lanes' checkpoint history, archived before it's pruned (checkpoint_archive.py).
        self.checkpoint_archive = Archive.from_env()
        # Crash recovery (engine_parts/recovery.py): work queued on some replica and not yet started,
        # and how often the reaper has restarted a thread from the same checkpoint.
        self.queued = Notes(self.cluster, "queued")
        self.recoveries = Notes(self.cluster, "recovery")
        self.work = work or WorkSync(services, InMemoryLinkStore(),
                                     os.environ.get("VALXEL_PUBLIC_URL") or "http://localhost:8080")
        self.sync_errors = Notes(self.cluster, "sync_error")
        services.work_sync = self.work  # G6 reconciles the tracker with the traceability matrix
        self.waits = WaitChecker(services, self.cluster)
        self._governance_now: dict[str, tuple[float, Any]] = {}  # what with_approvers read, and until when
        self._watcher: threading.Thread | None = None
        self._stop = threading.Event()

    def _g(self, thread_id: str):
        return self.graphs[kind_of(thread_id)]

    @staticmethod
    def _config(feature_id: str) -> dict:
        return {"configurable": {"thread_id": feature_id}, "recursion_limit": 200}

    def is_running(self, thread_id: str) -> bool:
        """Running (or queued) here, queued for a worker, or running on another replica."""
        return (thread_id in self.running or self.cluster.busy(thread_id)
                or (self.queue is not None and bool(self.queue.queued_among([thread_id]))))

    def saved(self, thread_id: str) -> bool:
        """Whether the thread has a first checkpoint: a stop no longer loses it."""
        return bool(self._state(thread_id))

    def started(self, thread_id: str) -> bool:
        """Whether the thread is saved or about to be, so it isn't started twice."""
        return self.saved(thread_id) or self.is_running(thread_id)

    def busy_among(self, threads: list[str]) -> set[str]:
        out = (self.running & set(threads)) | self.cluster.busy_among(threads)
        return out | (self.queue.queued_among(threads) if self.queue is not None else set())

    def run_job(self, thread_id: str, payload, claim=None) -> None:
        """A worker's run of a queued job (run_queue.Worker). `claim` fences it: once this replica
        holds the thread's lock, a job that's no longer the worker's (another ran it) is skipped, and
        a run that ends takes its job off the queue before the lock is let go."""
        self._execute(thread_id, payload, claim)

    def _run(self, thread_id: str, payload) -> None:
        """Run it now, here, or with a run queue, queue it for a worker: an API process runs no agents."""
        if self.queue is not None:
            self._submit(thread_id, payload)
        else:
            self._execute(thread_id, payload)

    def _execute(self, feature_id: str, payload, claim=None) -> None:
        """Run the thread until it finishes or waits on a human, publishing each node as it ends.
        Only one replica runs a thread at a time: the one holding its lock. It runs in its own
        workspace's scope, whoever started it (valxel_sdlc.tenancy); a thread of the platform's own,
        such as the product council's inception, in the platform's."""
        from .tenancy import PLATFORM, bound

        with bound(self.workspace_of(feature_id) or PLATFORM):
            return self._execute_scoped(feature_id, payload, claim)

    def _execute_scoped(self, feature_id: str, payload, claim=None) -> None:
        lease = self.cluster.lock(feature_id)
        self.queued.pop(feature_id, None)  # started, or refused: either way no longer waiting here
        if lease is None:
            self.running.discard(feature_id)
            raise Busy(f"{feature_id} is running on another replica")
        if _taken(claim, feature_id):
            lease.release()  # its claim ran out and another worker already ran it: don't run it twice
            return
        try:
            self.running.add(feature_id)
            self.errors.pop(feature_id, None)
            self.bus.publish({"type": "feature.running", "feature_id": feature_id})
            try:
                first = True  # None as the first payload: carry on from the checkpoint (a resume)
                while first or payload is not None:
                    first = False
                    for chunk in self._g(feature_id).stream(payload, self._config(feature_id), stream_mode="updates"):
                        for node in chunk:
                            if node != "__interrupt__":
                                self.bus.publish({"type": "feature.node", "feature_id": feature_id, "node": node})
                        if not lease.alive():  # another replica may carry it on from the last checkpoint
                            raise LeaseLost(f"{feature_id}: this replica lost the thread's lock")
                    payload = self._ready_wait(feature_id)  # CI or a deploy already done: carry on
                self.recoveries.pop(feature_id, None)  # ran through: a later restart counts from one
                self._prune(feature_id)
            except LeaseLost:
                raise
            except Exception as exc:  # surfaced on the feature page; the checkpoint keeps the last good step
                self.errors[feature_id] = f"{type(exc).__name__}: {exc}"
                raise
            finally:
                _finish(claim, feature_id, lease)  # off the queue while the lock still holds others out
                self.running.discard(feature_id)
                lease.release()
                self._note_asked(feature_id)
                self.sync_work(feature_id)
                self.bus.publish({"type": "feature.updated", "feature_id": feature_id,
                                  "pending": len(self.pending(feature_id))})
        finally:
            lease.release()
        self._wake_release_waits(feature_id)
        self._promote_patterns(feature_id)

    def _promote_patterns(self, feature_id: str) -> None:
        """A design whose new kinds repeat often enough: file their templates in the platform's product."""
        try:
            requests = (self._state(feature_id) or {}).get("template_requests") or []
            if requests:
                from . import patterns

                patterns.promote(self, requests)
        except Exception as exc:  # noqa: BLE001 - the feature's run is done; this is asked again on the next
            log.warning("template requests for %s: %s", feature_id, exc)

    def _prune(self, thread_id: str) -> None:
        """Keep only the thread's latest checkpoint. The tool never goes back to an earlier one, and
        without this every step's copy of the state stays in Postgres: about 95% of what a finished
        feature stored. Runs while this replica holds the thread's lock, so no run of it is under
        way; a run that ended in an error keeps its history until the next one succeeds."""
        from langgraph.checkpoint.memory import InMemorySaver

        prune = getattr(self.checkpointer, "prune", None)
        if prune is None or isinstance(self.checkpointer, InMemorySaver):
            return  # in memory: nothing piles up past the process
        if not self._archive_before_prune(thread_id):
            return
        try:
            prune([thread_id], strategy="keep_latest")
        except NotImplementedError:  # the in-memory saver: nothing piles up past the process
            return
        except Exception as exc:  # noqa: BLE001 - pruning is housekeeping: the next run tries again
            log.warning("could not prune %s's checkpoints: %s", thread_id, exc)

    def _archive_before_prune(self, thread_id: str) -> bool:
        """A regulated lane's history goes to the archive before it's pruned, or isn't pruned
        (checkpoint_archive.py). Other lanes prune without one."""
        from . import checkpoint_archive

        try:
            product_id = self._state(thread_id).get("product_id") or thread_id.split("-", 1)[0]
        except Exception:  # noqa: BLE001 - no state to read: treat as regulated below
            product_id = thread_id.split("-", 1)[0]
        if not checkpoint_archive.regulated(self.services, product_id):
            return True
        if self.checkpoint_archive is None:
            log.warning("%s is regulated and VALXEL_CHECKPOINT_ARCHIVE_BUCKET isn't set: its checkpoints "
                        "are kept, not pruned", thread_id)
            return False
        try:
            entry = self.services.settings.registry.get(product_id)
            self.checkpoint_archive.put(self.checkpointer, product_id, thread_id,
                                        workspace=getattr(entry, "workspace", "") or "")
            return True
        except checkpoint_archive.NotArchived as exc:
            log.error("%s's checkpoints not archived, so not pruned: %s", thread_id, exc)
            return False

    def _flag_on(self, s: dict) -> bool | None:
        """Whether the feature is visible to users: its flag as the flag service has it now."""
        rel = s.get("release") or {}
        if not rel.get("flag"):
            return None
        on = self.services.flags.get(s["product_id"], rel["flag"])
        return rel.get("flag_on") if on is None else on

    def trace_link(self, trace_id: str) -> str:
        tel = getattr(self.services, "telemetry", None)
        return tel.cfg.link(trace_id) if tel is not None else ""

    def sync_work(self, feature_id: str) -> dict:
        """Bring the product's work tracker up to date. Errors are recorded, never raised: the
        next run of the feature, or POST /api/features/{id}/sync, catches up."""
        try:
            s = self._state(feature_id)
            kind = kind_of(feature_id)
            result = ({} if not s or kind in ("program", "mapping") else self.work.sync(s) if kind == "feature" else
                      self.work.sync_initiative(s) if kind == "initiative" else
                      self.work.sync_incident(s) if kind == "incident" else self.work.sync_release(s))
            self.sync_errors.pop(feature_id, None)
            return result
        except Exception as exc:
            self.sync_errors[feature_id] = f"{type(exc).__name__}: {exc}"
            return {"error": self.sync_errors[feature_id]}

    def _submit(self, feature_id: str, payload) -> None:
        from .cluster import stamp

        # Running from the moment the work is queued, not when a worker picks it up: otherwise a
        # caller (or a second decision) can see the old state between the two.
        if self.queue is None:
            self.running.add(feature_id)
        try:
            if isinstance(payload, dict) and not self._state(feature_id):
                # A new thread: its first state is its first checkpoint, so its page shows it while it
                # waits, a stop before it runs doesn't lose it (engine_parts/recovery.py), and whoever
                # runs it carries on from there.
                self._g(feature_id).update_state(self._config(feature_id), payload, as_node="__start__")
                payload = None
        except Exception:
            self.running.discard(feature_id)
            raise
        if self.queue is not None:  # a worker runs it; the queue's row says it's running meanwhile
            self.queue.enqueue(feature_id, payload, workspace=self.workspace_of(feature_id) or "")
            self.queued[feature_id] = stamp()
            self.bus.publish({"type": "feature.running", "feature_id": feature_id})
            return
        self.queued[feature_id] = stamp()  # other replicas see it's queued (engine_parts/recovery.py)

        def run():
            try:
                self._execute(feature_id, payload)
            except Exception:
                pass  # recorded in self.errors by _execute
        self._pool.submit(run)

    def feature_summaries(self, product_id: str) -> list[dict]:
        """Every feature of a product the pipeline has run, with where it got to: released, in
        progress (and at which station), or stopped. Read from the durable index and checkpoints,
        so it survives restarts."""
        out = []
        rows = [r for r in self.index.all() if r["product_id"] == product_id and r.get("kind", "feature") == "feature"]
        busy = self.busy_among([r["feature_id"] for r in rows])
        for row in rows:
            snap = self.graph.get_state(self._config(row["feature_id"]))
            s = snap.values or {}
            pending = [{"interrupt_id": i.id, **i.value} for i in snap.interrupts]
            stations = rail(s, pending, running=row["feature_id"] in busy) if s else []
            stage = next((x["key"] for x in stations if x["state"] in ("waiting", "current", "stopped")), "")
            status = ("stopped" if s.get("status") == "aborted" else
                      "released" if s.get("status") == "done" or (s.get("release") or {}).get("production") else
                      "in_progress")
            out.append({"feature_id": row["feature_id"], "title": s.get("title") or row["title"],
                        "description": s.get("description", ""), "status": status,
                        "initiative_id": s.get("initiative_id", ""), "cost_usd": float(s.get("cost_usd", 0.0)),
                        "flag_on": self._flag_on(s), "profile": s.get("profile", "feature"),
                        "stage": "" if status != "in_progress" else stage.upper() if stage.startswith("g") else stage})
        return out

    # --- roadmap: initiatives and releases ------------------------------------------------
    def _state(self, thread_id: str) -> dict:
        return self._g(thread_id).get_state(self._config(thread_id)).values or {}

    def _rows(self, product_id: str, kind: str) -> list[dict]:
        return [r for r in self.index.all() if r["product_id"] == product_id and r.get("kind", "feature") == kind]

    def _new_id(self, product_id: str, kind: str, title: str, workspace: str | None = None) -> str:
        with self._create_lock:
            return self._new_id_locked(product_id, kind, title, workspace)

    def _new_id_locked(self, product_id: str, kind: str, title: str, workspace: str | None = None) -> str:
        tag = {v: k for k, v in KINDS.items()}[kind]
        seq = self.index.next_number(product_id, kind)
        thread_id = f"{product_id}-{tag}-{seq}"
        self.index.add(thread_id, product_id, title, seq, kind, self.workspace_of_product(product_id)
                       if workspace is None else workspace)
        return thread_id

    def workspace_of_product(self, product_id: str) -> str:
        entry = self.services.settings.registry.get(product_id)
        return getattr(entry, "workspace", "") or ""

    def _cached_workspace(self, thread_id: str) -> str:
        ws = self._thread_ws.get(thread_id)
        if ws is None:
            ws = self._thread_ws[thread_id] = self.workspace_of(thread_id)
        return ws

    def workspace_of(self, thread_id: str) -> str:
        """The workspace a thread belongs to, from the index ('' for the platform's own threads)."""
        from .tenancy import PLATFORM, bound

        with bound(PLATFORM):
            row = next((r for r in self.index.all() if r["feature_id"] == thread_id), None)
        if row is None:
            return self.workspace_of_product(thread_id.rsplit("-", 2)[0])
        return row.get("workspace") or self.workspace_of_product(row["product_id"])

    def similar(self, product_id: str, title: str, description: str = "", exclude: str = "") -> list[dict]:
        from .duplicates import find_similar

        return find_similar(title, description, self.feature_summaries(product_id),
                            self.services.catalog.lookup(product_id), exclude=exclude)

    def create(self, *, product_id: str, title: str, description: str = "", created_by: str = "",
               simulate_faults: dict[str, int] | None = None, budget_usd: float | None = None,
               background: bool = False, not_duplicate_reason: str = "", initiative_id: str = "",
               track: str = "standard", hotfix: dict | None = None, pilot: bool = False,
               profile: str = "", attachments: tuple[str, list[dict]] | None = None, ui: bool | None = None,
               eval_seed: dict | None = None, enhances: dict | None = None) -> str:
        from . import profiles
        from .duplicates import DuplicateIntent

        if enhances and enhances.get("product_id") != product_id:
            raise ValueError(f"{enhances.get('id')} isn't in {product_id}")
        seeded = _seed(eval_seed)  # an eval install's seeded case only (ADR 0018); the seed node checks again

        # Read and validate the product's governance from its own org, and pin the commits.
        snap = self.services.snapshot(product_id)
        workflow = getattr(snap.product, "workflow", {}) or {}
        profile = "feature" if track == "hotfix" else (profile or profiles.default(workflow))
        if track != "hotfix" and profile not in profiles.allowed(workflow, snap.product.data_class):
            raise ValueError(f"{product_id} doesn't allow the {profile} profile "
                             f"(allowed: {', '.join(profiles.allowed(workflow, snap.product.data_class))})")
        from . import safe_mode

        safe_note = ""
        if profile == "express" and safe_mode.get(self.cluster, product_id):
            profile, safe_note = "feature", "Safe mode is on for this product: express runs as a feature, every gate to a person"
        if initiative_id and not self.approved_initiative(product_id, initiative_id):
            raise ValueError(f"{initiative_id} is not an approved initiative of {product_id}")
        # How it ships, until G1 confirms or changes it: with its initiative's release, or on its own.
        ship = self.default_ship(initiative_id) if initiative_id else {"own": True, "why": "No initiative: on its own"}
        with self._create_lock:  # two identical requests at once must not both pass the check
            similar = self.similar(product_id, title, description)
            if track == "hotfix":  # a fix for an incident, decided by on-call: not a new intent
                not_duplicate_reason = not_duplicate_reason or f"Hotfix for {(hotfix or {}).get('incident_id', 'an incident')}"
            if any(m["duplicate"] for m in similar) and not not_duplicate_reason.strip():
                raise DuplicateIntent(similar)
            seq = self.index.next_number(product_id)
            feature_id = f"{product_id}-FEAT-{seq}"
            self.index.add(feature_id, product_id, title, seq, workspace=self.workspace_of_product(product_id))
        gov_variant, pins = self._governance_pins(feature_id, product_id, track, snap.pins)
        inp = {"feature_id": feature_id, "product_id": product_id, "title": title, "description": description,
               "created_by": created_by, "simulate_faults": dict(simulate_faults or {}), "governance": pins,
               # A share of a product's new features pins its merged governance change first (canary_ref).
               "governance_variant": gov_variant,
               "related_features": similar, "not_duplicate_reason": not_duplicate_reason.strip(),
               "enhances": dict(enhances or {}),
               "initiative_id": initiative_id, "track": track, "hotfix": dict(hotfix or {}), "pilot": bool(pilot),
               "profile": profile, "profile_note": safe_note, "ship": ship,
               # Whether it changes what people see (UX design and G3 run only then); G2 can change it.
               **self._ui(product_id, title, description, ui),
               # A share of new features runs on the candidate config, when one is set (VALXEL_CANARY_*).
               "config_variant": self.services.canary_variant(feature_id, snap.product.data_class, track)}
        inp |= seeded
        if budget_usd:
            inp["token_budget_usd"] = float(budget_usd)
        if attachments and attachments[1]:  # (intake conversation, files): moved under the feature first
            inp["attachments"] = self.services.attachments.to_feature(attachments[0], feature_id, attachments[1])
        self.bus.publish({"type": "feature.created", "feature_id": feature_id, "product_id": product_id})
        if background:
            self._submit(feature_id, inp)
        else:
            self._run(feature_id, inp)
        return feature_id

    def path(self, product_id: str, stations: list[dict]) -> dict:
        from . import progress

        cached = self._path_history.get(product_id) if hasattr(self, "_path_history") else None
        if cached is None or time.monotonic() - cached[0] > 600:
            states = []
            for row in self.index.all():
                if row["product_id"] == product_id and kind_of(row["feature_id"]) == "feature":
                    try:
                        states.append(self._state(row["feature_id"]))
                    except Exception:
                        continue
            if not hasattr(self, "_path_history"):
                self._path_history = {}
            cached = self._path_history[product_id] = (time.monotonic(), progress.history(states, RAIL))
        return progress.estimate(stations, cached[1])

    def _ui(self, product_id: str, title: str, description: str, said: bool | None) -> dict:
        """Whether UX design runs. The intake's judgement when there was one; otherwise only a product
        with no web or mobile app skips it (a guess from words alone is too often wrong). G2 can change it."""
        if said is not None:
            return {"ui": bool(said), "ui_why": "The intake conversation found " + (
                "something people see changes" if said else "nothing people see changes")}
        from .intake import UI_ROLES

        try:
            apps = any(r.role in UI_ROLES for r in self.services.snapshot(product_id).product.repos)
        except Exception:
            apps = True
        return {"ui": apps, "ui_why": "" if apps else "The product has no web or mobile app"}

    def _note_asked(self, feature_id: str) -> None:
        """When each question to a person was first asked, so its wait can be measured."""
        try:
            pending = self.pending(feature_id)
        except Exception:
            return
        for p in pending:
            if p.get("type") != "external":
                self.services.effort.add({"feature_id": feature_id, "product_id": p.get("product_id", ""),
                                          "kind": "asked", "ref": p["interrupt_id"],
                                          "detail": {"type": p.get("type"), "gate": p.get("gate", ""),
                                                     "phase": p.get("phase", "")}})
        try:  # an initiative's features started in order: the next one, once this reached everyone
            if kind_of(feature_id) == "feature":
                self._start_next_in_order(feature_id)
                if self.past_design(feature_id):  # what waited on its design starts now (T-106)
                    self._start_unblocked(feature_id)
        except Exception:
            log.warning("starting the next feature after %s failed", feature_id, exc_info=True)
        notifier = getattr(self.services, "notifier", None)
        if notifier is None:
            return
        try:  # tell the people who are needed, and the watchers when it reaches staging (valxel_sdlc.notify)
            s = self._state(feature_id)
            for p in pending:
                if p.get("type") != "external":
                    notifier.needed({**p, "feature_id": feature_id}, s.get("title", ""))
            if any(e.get("node") == "staging_wait" and e.get("kind") == "passed" for e in s.get("events") or []):
                notifier.reached(feature_id, s.get("title", ""), "staging")
        except Exception:  # never stops the work
            log.warning("notifying about %s failed", feature_id, exc_info=True)

    def start(self, **kwargs) -> dict:
        """Create a feature and run it until its first human gate (synchronous)."""
        return self.view(self.create(**kwargs))

    def agent_steps(self, feature_id: str) -> list[dict]:
        """The last steps an agent took on this feature, from whichever process ran it (T-112)."""
        from . import agent_steps

        return list(self.cluster.get(f"steps:{feature_id}") or []) or agent_steps.recent(feature_id)

    def pending(self, feature_id: str) -> list[dict]:
        snap = self._g(feature_id).get_state(self._config(feature_id))
        out = [{"interrupt_id": i.id, **i.value} for i in snap.interrupts]
        out = self.with_approvers(feature_id, out, snap.values)
        for p in out:  # a release's date decision shows where its features are now, not when it opened
            if p.get("gate") == "release_date":
                p.update(self._date_choices(feature_id))
        return out

    def _date_choices(self, release_id: str) -> dict:
        r = self.release_readiness(release_id)
        can_ship = bool(r.get("ready")) and not r["must"]["missing"]
        return {"readiness": r, "can_ship": can_ship, "allowed": (["ship_ready"] if can_ship else []) + ["move_date"]}

    def with_approvers(self, thread_id: str, items: list[dict], state: dict, *, fresh: bool = False) -> list[dict]:
        """The open questions with today's approvers (engine_parts/approvers.py). To show them, governance
        read in the last APPROVERS_S will do, and one that can't be read leaves the names it opened with.
        `fresh`, to decide: governance is read now, and GovernanceError when it can't be."""
        from .engine_parts import approvers
        from .governance.errors import GovernanceError

        def read(key: str, load: Callable[[], Any]) -> Any:
            until, got = self._governance_now.get(key, (0.0, None))
            if fresh or until <= time.monotonic():
                self._governance_now[key] = (time.monotonic() + APPROVERS_S, None)  # down: not asked per question
                got = load()
                self._governance_now[key] = (time.monotonic() + APPROVERS_S, got)
            if got is None:
                raise GovernanceError(f"{key}'s governance couldn't be read a moment ago")
            return got

        out = []
        for p in items:
            try:
                out.append(p if p.get("type") == "external" else approvers.today(self.services, state, p, read))
            except Exception as exc:
                if fresh:
                    raise GovernanceError(f"{thread_id}: who decides this can't be read: {exc}") from exc
                log.warning("%s: today's approvers can't be read, showing the earlier ones: %s", thread_id, exc)
                out.append(p)
        return out

    def item(self, feature_id: str, interrupt_id: str, *, fresh: bool = False) -> dict:
        """One open question. `fresh` before a person decides it: see `with_approvers`."""
        for p in self.pending(feature_id):
            if p["interrupt_id"] == interrupt_id:
                return self.with_approvers(feature_id, [p], self._state(feature_id), fresh=True)[0] if fresh else p
        raise KeyError(f"No pending interrupt {interrupt_id} on {feature_id}")

    def _oncall_reachable(self, product_id: str) -> None:
        """Nothing reaches production that nobody would be paged for (T-198): the product needs its
        PagerDuty service (ops/paging.py). Offline stand-ins page nobody, so only once paging is set
        up, or the tool runs live, does a product without one stop at G6."""
        keys = getattr(getattr(self.services, "pager", None), "routing_keys", None) or {}
        if product_id not in keys and (keys or self.services.settings.mode == "live"):
            from .graph import InvalidDecision

            raise InvalidDecision(f"{product_id} has no on-call to page for its incidents: add its PagerDuty "
                                  "service's Events API v2 key to VALXEL_PAGERDUTY_ROUTING_KEYS, then approve G6")

    def _governance_pins(self, feature_id: str, product_id: str, track: str, pins: dict) -> tuple[str, dict]:
        """("canary", the canary commit's pins) for the product's canary share (ADR 0018); ("", pins) else."""
        if self.services.governance_variant(feature_id, product_id, track) != "canary":
            return "", pins
        canary = self.services.governance.current_pins(product_id, canary=True)
        return "canary", self.services.snapshot(product_id, canary).pins

    def decide(self, feature_id: str, interrupt_id: str, decision: dict, *, background: bool = False,
               update: dict | None = None) -> dict:
        if self.is_running(feature_id):
            raise RuntimeError(f"{feature_id} is still running; decide once it is waiting")
        ws = self.services.workspaces
        paused, workspace_of = getattr(ws, "paused", None), getattr(ws, "workspace_of", None)
        held = paused(workspace_of(self.view(feature_id)["product_id"])) if paused and workspace_of else None
        if held:  # the kill switch (fix 8): decisions wait until it's resumed
            from .pause import WorkspacePaused

            raise WorkspacePaused(f"the workspace is paused ({held.get('reason', '')}): decisions wait until it's "
                                  "resumed")
        item = self.item(feature_id, interrupt_id)
        if item["type"] == "external":
            raise RuntimeError(f"{feature_id} is waiting on {item.get('label', 'an external system')}, not a person")
        d = normalize(decision, tuple(item["allowed"]))  # validate before resuming
        if item.get("gate") == "g6" and d["decision"] == "approve":
            self._oncall_reachable(self.view(feature_id)["product_id"])
        if d["decision"] == "merge" and (not d.get("into") or d["into"] == feature_id):
            from .graph import InvalidDecision

            raise InvalidDecision("Merging needs another incident to merge into")
        if d["decision"] == "accept_risk" and not d["feedback"].strip():
            from .graph import InvalidDecision

            raise InvalidDecision("Accepting a security risk needs a reason")
        self._unread(item, d)
        proposals.check(item, d)
        asked = self.services.effort.asked_at(feature_id, interrupt_id)
        if asked:  # how long the question waited for a person
            from .pilot import minutes_between
            from .pilot import now as _now

            d["waited_minutes"] = round(minutes_between(asked, _now()), 2)
        if kind_of(feature_id) == "incident":  # on-call's work counts in the product's pilot totals
            self.services.effort.add({"feature_id": feature_id, "product_id": item.get("product_id", ""),
                                      "kind": "incident_decision", "who": d.get("approver", ""),
                                      "ref": interrupt_id, "minutes": d["active_minutes"]})
        self._separation(feature_id, item, d)
        self._audit_decision(feature_id, interrupt_id, item, d)
        cmd = Command(resume={interrupt_id: d}, update=update) if update else Command(resume={interrupt_id: d})
        if background:
            self._submit(feature_id, cmd)
            return {"feature_id": feature_id, "accepted": True}
        self._run(feature_id, cmd)
        return self.view(feature_id)

    def _unread(self, item: dict, d: dict) -> None:
        """Approving work done without the rules, decisions or contracts that bind it takes saying so (ADR 0019)."""
        missing = sorted({s for k in ("knowledge", "rules") for s in (item.get(k) or {}).get("must_accept") or []})
        accepted = d.pop("accept_unread", False)
        if d["decision"] != "approve" or not missing:
            return
        if not accepted:
            from .graph import InvalidDecision

            raise InvalidDecision(f"The agents worked without {', '.join(missing)}: it couldn't be read. Accept that "
                                  "(accept_unread) to approve, or send it back to be done again")
        d["accept_unread"] = missing

    def _separation(self, feature_id: str, item: dict, d: dict) -> None:
        """Whoever wrote the work doesn't approve it (valxel_sdlc.separation): every way a decision
        arrives comes through here. Recorded on the decision when the rule applied."""
        kind = kind_of(feature_id)
        if item.get("type") not in ("gate", "handback") or kind not in ("feature", "mapping"):
            d.pop("waiver_reason", None)
            return
        from . import separation

        state = self._state(feature_id)
        data_class = self.services.feature_snapshot(state).product.data_class if kind == "feature" else ""
        result = separation.check(state, item, d, data_class, self.services.settings.limits)
        if result:
            d["separation"] = result
        if result == "waived":
            d["waiver_reason"] = str(d["waiver_reason"]).strip()[:1000]
        else:  # a reason with nothing waived would read as an exception that never happened
            d.pop("waiver_reason", None)
        if item.get("rewritten_by"):
            d["rewritten_by"] = item["rewritten_by"]

    def label_independent_reviews(self) -> dict:
        """The watcher's daily labels for the independent reviewer's eval cases (T-145)."""
        from .independent_review import label_outcomes

        return label_outcomes(self.services)

    def separation_for(self, feature_id: str, item: dict, who: str) -> str:
        """Why `who` may not approve this item (separation of duties), or '' when they may: so the
        inbox says so before they try, rather than only refusing the decision."""
        if item.get("type") not in ("gate", "handback") or kind_of(feature_id) != "feature":
            return ""
        from . import separation

        state = self._state(feature_id)
        data_class = self.services.feature_snapshot(state).product.data_class
        try:
            separation.check(state, item, {"decision": "approve", "approver": who}, data_class,
                             self.services.settings.limits)
        except separation.SeparationOfDuties as e:
            return str(e)
        return ""

    def waivers(self, since: str = "") -> list[dict]:
        """Approvals where the author waived separation of duties (valxel_sdlc.separation), newest
        first, for someone to review afterwards. `since`: an ISO date; earlier ones are left out."""
        out = []
        for r in self.index.all():
            if r.get("kind", "feature") != "feature":
                continue
            try:
                state = self._state(r["feature_id"])
            except KeyError:
                continue
            for g in state.get("gate_decisions") or []:
                if g.get("separation") == "waived" and str(g.get("at", "")) >= since:
                    out.append({"feature_id": r["feature_id"], "product_id": r.get("product_id", ""),
                                "title": r.get("title", ""), "gate": g.get("gate", ""),
                                "approver": g.get("approver", ""),
                                "at": g.get("at", ""), "reason": g.get("waiver_reason", "")})
        return sorted(out, key=lambda w: str(w["at"]), reverse=True)

    def _audit_decision(self, feature_id: str, interrupt_id: str, item: dict, d: dict) -> None:
        """A person's answer, before it takes effect: if it can't be recorded, it doesn't happen."""
        gate = str(item.get("gate") or item.get("kind") or item.get("type") or "")
        details = {"decision": d["decision"], "gate": gate, "question": interrupt_id,
                   "budget_usd": d.get("budget_usd"), "override": bool(d.get("override_reason")),
                   "accepted_risk": d["decision"] == "accept_risk", "via": d.get("via"),
                   "separation": d.get("separation"), "rewritten_by": d.get("rewritten_by"),
                   "waiver_reason": d.get("waiver_reason"), "accepted_unread": d.get("accept_unread") or [],
                   "rule_answers": {k: a["answer"] for k, a in (d.get("rule_answers") or {}).items()},
                   "active_minutes": d.get("active_minutes")}
        self.services.audit.record("gate.decide", actor=str(d.get("approver") or "unknown"),
                                   resource=(kind_of(feature_id), [feature_id]), workspace=self._cached_workspace(feature_id),
                                   product=str(item.get("product_id") or ""), reason=str(d.get("reason") or ""),
                                   details=details)

    def _audit_agent_action(self, feature_id: str, phase: str, role: str, repo: str, act: dict) -> None:
        """What an agent session did (valxel_sdlc.agent_steps.action), as the agent, for the feature."""
        outcome = "denied" if act.get("kind") == "egress.refused" else "success"
        self.services.audit.record(
            f"agent.{act.get('kind') or 'action'}", actor=f"agent:{role or 'unknown'}", actor_type="agent",
            resource=(kind_of(feature_id), [feature_id]), outcome=outcome,
            workspace=self._cached_workspace(feature_id), product=feature_id.rsplit("-", 2)[0],
            details={"phase": phase, "role": role, "repo": repo.rsplit("/", 1)[-1], "tool": act.get("tool"),
                     "target": act.get("target"), "count": act.get("count"), "port": act.get("port")})

    def _audit_change(self, rec: dict) -> None:
        self.services.audit.record(
            "change.recorded", actor=str(rec.get("requested_by") or "valxel"),
            actor_type="user" if rec.get("requested_by") else "service",
            resource=("change", [rec.get("id", ""), *(x for x in (rec.get("feature_id"), rec.get("release_id"),
                                                                    rec.get("incident_id")) if x)]),
            product=str(rec.get("product_id") or ""), workspace=self.workspace_of_product(rec.get("product_id") or ""),
            details={"kind": rec.get("kind"), "type": rec.get("type"), "action": rec.get("action"),
                     "env": rec.get("env"), "outcome": rec.get("outcome"), "approved_by": rec.get("approved_by")})

    def view(self, feature_id: str) -> dict:
        if kind_of(feature_id) != "feature":
            from .roadmap.views import thread_view

            v = thread_view(self, feature_id)
            if kind_of(feature_id) == "incident":
                v["paging"] = self.services.pager.history(feature_id)
            return v
        snap = self.graph.get_state(self._config(feature_id))
        s = snap.values
        if not s:
            raise KeyError(f"Unknown feature {feature_id}")
        records = self.services.ledger.records(feature_id)
        human = sum(g.get("active_minutes", 0.0) for g in s.get("gate_decisions", []))
        from .independent_review import for_feature as independent_reviews
        from .telemetry import sessions as agent_sessions
        pending = [{"interrupt_id": i.id, **i.value} for i in snap.interrupts]
        pending = self.with_approvers(feature_id, pending, s)
        return {
            "feature_id": feature_id,
            "product_id": s.get("product_id"),
            "title": s.get("title"),
            "description": s.get("description", ""),
            "created_by": s.get("created_by", ""),
            "status": s.get("status"),
            "profile": s.get("profile", "feature"),
            "profile_note": s.get("profile_note", ""),
            "ship": s.get("ship") or {},
            # What it could join instead, while how it ships can still change (before G6).
            "ship_releases": self._ship_releases(s),
            # The change set's environment to try the change in, until it merges (valxel_sdlc.preview).
            "try_it": _preview(self.services, s),
            # Safe mode now, whatever it was when the gate opened (valxel_sdlc.safe_mode).
            "safe_mode": _safe_banner(self.cluster, s.get("product_id") or ""),
            "config_variant": s.get("config_variant", ""),
            "track": s.get("track", "standard"),
            "running": (running := self.is_running(feature_id)),
            "error": self.errors.get(feature_id),
            "rail": (stations := rail(s, pending, running=running)),
            # How long each step usually takes in this product, and when it should be done (valxel_sdlc.progress).
            "path": self.path(s.get("product_id", ""), stations),
            # Each agent session: what it was for, its cost, and a link to its trace (valxel_sdlc.telemetry).
            "agent_sessions": agent_sessions(records, self.trace_link),
            "constitution_version": s.get("constitution_version"),
            "governance": s.get("governance"),
            "phase_status": s.get("phase_status", {}),
            "scores": s.get("scores", {}),
            "loop_count": s.get("loop_count", {}),
            "risk_tier": s.get("risk_tier"),
            "lanes_touched": s.get("lanes_touched", []),
            "artifacts": {k: v["id"] for k, v in s.get("artifacts", {}).items()},
            "pull_requests": s.get("pull_requests", {}),
            # Each PR's independent review: an agent with none of the feature's context (T-144).
            "independent_reviews": independent_reviews(self.services, feature_id),
            "change_set": s.get("change_set", {}),
            "release": {**(s.get("release") or {}),
                        **({"flag_on": self._flag_on(s)} if (s.get("release") or {}).get("flag") else {}),
                        "release_id": (s.get("release") or {}).get("release_id")
                        or (self.release_for(feature_id, active=True) or {}).get("id", "")},
            "initiative_id": s.get("initiative_id", ""),
            "flag": s.get("flag", ""),
            "gate_decisions": s.get("gate_decisions", []),
            "pending": pending,
            "cost_usd": round(float(s.get("cost_usd", 0.0)), 4),
            "budget_usd": s.get("token_budget_usd"),
            "tokens_used": s.get("tokens_used", 0),
            "human_active_minutes": human,
            "usage": summarize(records),
            "run_cost": self._run_cost(feature_id, s),
            "events": s.get("events", []),
            "diagrams": s.get("diagrams", []),
            "delivery": s.get("delivery", {}),
            "deployments": s.get("deployments", {}),
            "runs": (s.get("change_set") or {}).get("runs", {}),
            "quality": s.get("quality", {}),
            "new_repos": s.get("new_repos", []),
            "waivers": s.get("waivers", []),
            "attachments": [{k: a.get(k) for k in ("id", "name", "kind", "size", "read_by_agents")}
                            for a in s.get("attachments") or []],
            "work_tracking": self._work_view(s),
        }

    def _work_view(self, s: dict) -> dict | None:
        try:
            cfg, _ = self.work.config(s)
        except Exception:
            return None
        if not cfg:
            return None
        fid = s["feature_id"]
        return {"provider": cfg["provider"], "project": cfg.get("project"),
                "items": self.work.items(fid), "error": self.sync_errors.get(fid)}

    def summary(self, feature_id: str) -> dict:
        """The board's light view of a feature."""
        v = self.view(feature_id)
        keep = ("feature_id", "product_id", "title", "created_by", "status", "running", "error", "rail",
                "risk_tier", "lanes_touched", "cost_usd", "budget_usd")
        out = {k: v[k] for k in keep}
        out["pending"] = [{k: p.get(k) for k in ("interrupt_id", "type", "gate", "phase", "lane", "approvers",
                                                 "wait", "label")}
                          for p in v["pending"]]
        out["updated_at"] = v["events"][-1]["at"] if v["events"] else None
        return out

    def _ship_releases(self, s: dict) -> list[dict] | None:
        """Open releases a feature could ship with, or None once it's settled (G6 or finished)."""
        if not s or s.get("status") in ("done", "aborted") or (s.get("approvals") or {}).get("g6"):
            return None
        try:
            return self.open_releases(s["product_id"])
        except Exception:  # noqa: BLE001 - a view never fails over the list
            return []

    def artifact(self, feature_id: str, kind: str) -> dict:
        s = self.graph.get_state(self._config(feature_id)).values
        from .drafts import load

        ref = (s.get("artifacts") or {}).get(kind)
        if not ref:
            raise KeyError(f"{feature_id} has no {kind} artifact")
        return {**ref, "content": load(self.services, {**s, "feature_id": feature_id}, kind)}

    def inbox(self, product_id: str | None = None) -> list[dict]:
        out = []
        for row in self.index.all():
            if product_id and row["product_id"] != product_id:
                continue
            for p in self.pending(row["feature_id"]):
                if p["type"] != "external":  # the inbox is for people
                    out.append({"feature_id": row["feature_id"], "title": row["title"],
                                "kind": row.get("kind", "feature"), **p})
        return out

    def auto_drive(self, feature_id: str, *, approver: str = "auto-approver", decisions: dict | None = None,
                   max_steps: int = 50) -> dict:
        """Demo and test helper: answer every pending interrupt until the thread stops.
        `decisions` maps a gate or 'escalation:<phase>' to a decision dict used once."""
        scripted = {k: list(v) if isinstance(v, list) else [v] for k, v in (decisions or {}).items()}
        for _ in range(max_steps):
            pending = [p for p in self.pending(feature_id) if p["type"] != "external"]
            if not pending:
                break  # done, or waiting on CI or OpenChoreo
            p = pending[0]
            key = p.get("gate") if p["type"] in ("gate", "handback") else f"escalation:{p['phase']}"
            if p["type"] == "handback":
                d = {"decision": "handback"}
            elif scripted.get(key):
                d = scripted[key].pop(0)
            elif p["type"] == "gate":
                d = {"decision": "approve"}
                if (p.get("traceability") or {}).get("blocks"):  # the helper has no one to ask: say so on the record
                    d["override_reason"] = "Overridden by the auto-drive helper (demo or test run)"
            else:
                d = {"decision": "resolved", "feedback": "resolved by a human"}
            self.decide(feature_id, p["interrupt_id"], {"approver": approver, "active_minutes": 5, **d})
        return self.view(feature_id)


def _seed(eval_seed: dict | None) -> dict:
    """{'eval_seed': ...} for a seeded case in an eval install, {} for any other feature; refused elsewhere."""
    from . import eval_install

    why = eval_install.why_not() if eval_seed else ""
    if why:
        raise PermissionError(f"A feature can't be seeded here: {why}")
    return {"eval_seed": dict(eval_seed)} if eval_seed else {}


def _safe_banner(cluster, product_id: str) -> dict | None:
    from . import safe_mode

    sm = safe_mode.get(cluster, product_id)
    return safe_mode.banner(sm) if sm else None


def _preview(services, state: dict) -> dict | None:
    from . import preview

    try:
        return preview.for_feature(services, state) if state else None
    except Exception:  # noqa: BLE001 - a view never fails over the link
        return None
