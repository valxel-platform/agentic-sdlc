"""External waits: the pipeline pauses on CI, OpenChoreo builds and deployments the way it
pauses on people, with an interrupt. These carry `type: "external"`; no person decides them.
The engine checks them right after a run (stubs resolve at once), on a timer (the watcher),
and when a GitHub webhook says something changed.

  wait       target fields                       done when
  ci         repo, number, sha                   every check on the PR head is green
  build      component, run_id, project, ...     the OpenChoreo WorkflowRun succeeded
  change_set component, env, project, ...        the change set's own environment is ready (changeset_env.py)
  dev        component, env, project, ...        the ReleaseBinding in that env is ready
  staging    (same)
  production (same)
  (store apps, role mobile: repo, sha, kind=store; done when the repo posts "release / <stage>")
  rollout    repo, sha, fraction, not_before, context: the repo posted <context> (valxel_sdlc.store)
  connection workspace, orgs, repos               the workspace's GitHub App reaches them (connections.py)
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

LABELS = {"today_screens": "Today's screens", "ci": "CI checks", "build": "OpenChoreo builds", "change_set": "Change set's own environment", "dev": "Deploy to dev",
          "staging": "Deploy to staging", "production": "Deploy to production", "rollout": "Staged rollout"}
# Store builds and Maestro runs take longer than a deployment; a rollout step waits on a day of vitals.
TIMEOUT_S = {"ci": 3 * 3600, "build": 3600, "change_set": 1800, "dev": 1800, "staging": 1800, "production": 1800,
             "rollout": 96 * 3600}
STORE_TIMEOUT_S = {"dev": 3 * 3600, "staging": 4 * 3600, "production": 4 * 3600}


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


class WaitChecker:
    def __init__(self, services, cluster=None) -> None:
        from .cluster import MemoryCluster

        self.services = services
        # What was asked of GitHub, claimed across replicas so only one asks (cluster.py).
        self.cluster = cluster or MemoryCluster()

    @staticmethod
    def _key(key: tuple) -> str:
        return "dispatch:" + "|".join(str(k) for k in key)

    def _claim(self, key: tuple) -> bool:
        return self.cluster.claim(self._key(key))

    def _unclaim(self, key: tuple) -> None:
        self.cluster.unclaim(self._key(key))

    def _start_post_deploy(self, packet: dict, results: list[dict]) -> None:
        """Once a stage's deployment is ready, ask each repo to run its post-deploy suite
        (integration in dev, e2e in staging, smoke in production) against it. Once per wait;
        a repeat after a restart is harmless (the workflow cancels duplicates)."""
        q = packet.get("quality") or {}
        own = ("acceptance", "screens")  # runs the tool asks for, not a component's own suite
        shas = {t["repo"]: t.get("sha", "") for t in q.get("targets") or [] if t.get("kind") not in own}
        perf = {t["repo"]: t.get("perf", "none") for t in q.get("targets") or [] if t.get("kind") not in own}
        # Components only: a managed service (resource:<name>) has no URL to test against.
        urls = {r["repo"].split("/", 1)[-1]: r.get("url", "") for r in results
                if not str(r.get("repo", "")).startswith("resource:")}
        for t in q.get("targets") or []:
            if t.get("kind") != "screens":
                continue
            # The built screens: each route opened, scanned with axe, screenshotted (valxel_sdlc.screens).
            from .screens import check_name as screens_check

            key = (packet.get("feature_id"), packet["wait"], packet.get("since"), t["repo"], "screens")
            if not self._claim(key):
                continue
            try:
                self.services.github.dispatch(repo=t["repo"], event_type="valxel-screens", payload={
                    "stage": packet["wait"], "sha": t["sha"], "feature_id": t["feature_id"], "flag": t.get("flag", ""),
                    "check": screens_check(t["feature_id"], packet["wait"]), "env": urls, "screens": t["screens"]})
            except Exception:
                self._unclaim(key)
        for t in q.get("targets") or []:
            if t.get("kind") != "acceptance":
                continue
            # The product's acceptance run: every component's URL in this environment, the
            # selected tests, and the feature's flag on for the test users.
            from .acceptance import check_name

            key = (packet.get("feature_id"), packet["wait"], packet.get("since"), t["repo"])
            if not self._claim(key):
                continue
            try:
                self.services.github.dispatch(repo=t["repo"], event_type="valxel-acceptance", payload={
                    "stage": packet["wait"], "sha": t["sha"], "feature_id": t["feature_id"],
                    "check": check_name(t["feature_id"], packet["wait"]), "grep": t["grep"],
                    "projects": ",".join(t["projects"]), "flag": t.get("flag", ""),
                    "env": urls, "criteria": ",".join(t.get("acs") or []),
                    # A change set that needs a staging load test also loads the product's journeys.
                    **({"perf_settings": (packet.get("performance") or {})["perf_settings"]}
                       if packet["wait"] == "staging" and "full" in perf.values()
                       and (packet.get("performance") or {}).get("perf_settings") else {})})
            except Exception:
                self._unclaim(key)
        # A web app is reached only through the product's BFF (VX-17): its own post-deploy tests run
        # against the BFF's public URL when the change set deploys one.
        roles = {t["repo"]: t.get("role", "") for t in q.get("targets") or []}
        public = next((r.get("url", "") for r in results if roles.get(r["repo"]) == "bff"), "")
        for r in results:
            if r.get("kind") in ("store", "resource"):
                continue  # store apps test themselves in their release workflow; resources have no tests
            key = (packet.get("feature_id"), packet["wait"], packet.get("since"), r["repo"])
            if not shas.get(r["repo"]) or not self._claim(key):
                continue
            try:
                if packet["wait"] == "staging" and perf.get(r["repo"]) == "full":
                    self.services.github.set_status(repo=r["repo"], sha=shas[r["repo"]], context="performance / report",
                                                    state="pending", description="Staging load test owed")
                self.services.github.dispatch(repo=r["repo"], event_type="valxel-deployed", payload={
                    "stage": packet["wait"], "sha": shas[r["repo"]],
                    "base_url": public if roles.get(r["repo"]) == "consumer" and public else r.get("url", ""),
                    "feature_id": packet.get("feature_id", ""),
                    # The repo's post-deploy workflow runs its staging load test when this is "full".
                    "performance": perf.get(r["repo"], "none"),
                    **(packet.get("performance") or {})})
            except Exception:
                self._unclaim(key)  # try again on the next check

    def _today(self, packet: dict) -> dict | None:
        """Ask the product's scan for today's screens once, then wait for its report. However it
        ends (a failing scan of today's app is still its screenshots), the prototype is drawn next."""
        from .current_screens import STAGE, WAIT_S

        t = packet["scan"]
        key = (packet.get("feature_id"), "today_screens", packet.get("since"), t["repo"])
        if self._claim(key):
            try:
                self.services.github.dispatch(repo=t["repo"], event_type="valxel-screens", payload={
                    "stage": STAGE, "sha": t["sha"], "feature_id": t["feature_id"], "flag": "", "check": t["check"],
                    "env": t["env"], "screens": t["screens"]})
            except Exception as exc:  # noqa: BLE001 - try again on the next check
                self._unclaim(key)
                return self._today_late(packet, f"{type(exc).__name__}: {exc}")
        status = self._status(t, t["check"])
        if status and status["state"] in ("success", "failure"):
            return {"status": "success", "wait": "today_screens", "summary": status.get("summary", ""),
                    "url": status.get("url", ""), "at": now()}
        return self._today_late(packet, "", WAIT_S)

    def _today_late(self, packet: dict, why: str, limit: float | None = None) -> dict | None:
        from .current_screens import WAIT_S

        since = packet.get("since")
        limit = limit or WAIT_S
        if since and (datetime.now(timezone.utc) - datetime.fromisoformat(since)).total_seconds() > limit:
            return {"status": "failure", "wait": "today_screens", "at": now(),
                    "reason": f"Today's screens weren't reported within {int(limit // 60)} minutes"
                              + (f" ({why})" if why else "")}
        return None

    def _status(self, t: dict, context: str) -> dict | None:
        res = self.services.github.checks(repo=t["repo"], sha=t["sha"])
        return next((c for c in res.get("checks", []) if c.get("name") == context), None)

    def _rollout(self, t: dict) -> dict:
        """A rollout step: not before its time; then ask the repo to check health and widen, again
        every few hours while it has too little data to judge."""
        from .store import DEFAULT_ROLLOUT

        when = datetime.fromisoformat(t["not_before"]) if t.get("not_before") else None
        if when and datetime.now(timezone.utc) < when:
            return {"state": "pending", "message": f"next step after {when.isoformat(timespec='minutes')}"}
        status = self._status(t, t["context"])
        if status and status["state"] in ("success", "failure"):
            return {"state": status["state"], "message": status.get("summary", ""), "url": status.get("url", "")}
        key = f"rollout_asked:{t['repo']}|{t['sha']}|{t['context']}"
        last = self.cluster.get(key)
        recheck = timedelta(hours=float(t.get("recheck_hours") or DEFAULT_ROLLOUT["recheck_hours"]))
        now_ = datetime.now(timezone.utc)
        if last is None or now_ - datetime.fromisoformat(last) > recheck:
            # Claimed per recheck window, so two replicas checking at once ask once.
            window = int(now_.timestamp() // max(recheck.total_seconds(), 1))
            if self.cluster.claim(f"{key}|{window}"):
                self.services.github.dispatch(repo=t["repo"], event_type="valxel-rollout", payload={
                    "sha": t["sha"], "fraction": str(t["fraction"]), "context": t["context"],
                    "feature_id": t.get("feature_id", "")})
                self.cluster.put(key, now_.isoformat())
        return {"state": "pending", "message": (status or {}).get("summary", "") or "checking the release's health"}

    def _one(self, wait: str, t: dict) -> dict:
        if wait == "rollout":
            return self._rollout(t)
        if t.get("kind") == "resource":
            r = self.services.openchoreo.resource_status(name=t["component"], env=t["env"], project=t.get("project"),
                                                         namespace=t.get("namespace"))
            state = {"ready": "success", "failed": "failure"}.get(r.get("state", ""), "pending")
            return {"state": state, "message": r.get("message", "") if state == "failure" else ""}
        if t.get("kind") == "store":
            from .store import release_context

            status = self._status(t, release_context(wait))
            state = (status or {}).get("state", "pending")
            return {"state": state, "url": (status or {}).get("url", ""),
                    "message": (status or {}).get("summary", "") if state == "failure" else ""}
        if wait == "ci":
            res = self.services.github.checks(repo=t["repo"], sha=t["sha"])
            failing = [c["name"] for c in res.get("checks", []) if c["state"] == "failure"]
            return {"state": res["state"], "checks": res.get("checks", []),
                    "message": f"failing: {', '.join(failing)}" if failing else ""}
        oc = self.services.openchoreo
        scope = {"project": t.get("project"), "namespace": t.get("namespace")}
        if wait == "build":
            res = oc.run_status(run_id=t["run_id"], component=t["component"], **scope)
            state = {"succeeded": "success", "failed": "failure"}.get(res["status"], "pending")
            return {"state": state, "message": res.get("message", "")}
        res = oc.deployment(component=t["component"], env=t["env"], **scope)
        state = {"ready": "success", "failed": "failure"}.get(res["state"], "pending")
        return {"state": state, "release": res.get("release", ""), "url": res.get("url", ""),
                "message": "" if state != "failure" else f"{t['component']} failed in {t['env']}"}

    def check(self, packet: dict) -> dict | None:
        """The resume value once the wait is over (success or failure), else None."""
        wait = packet["wait"]
        if wait in ("release_ready", "release_train", "incident_recovery", "analysis_report", "flag_step",
                    "fix_window", "corroboration", "dependencies",  # resolved from the engine's own threads
                    "program_children", "program_ready", "program_release", "program_launched",  # programs (ADR 0016)
                    "mapper_job"):  # a mapping's Estate Mapper job
            fn = getattr(self.services, "release_waits", None)
            return fn(packet) if callable(fn) else None
        if wait == "cloud_access":  # a design's AWS actions, approved in GitHub (valxel_sdlc.cloud_access_flow)
            from .cloud_access_flow import check as cloud_access

            return cloud_access(self.services, packet)
        if wait == "today_screens":  # today's screens for the G3 prototype (valxel_sdlc.current_screens)
            return self._today(packet)
        if wait == "provisioning":  # repos the provisioning worker is creating (security S4)
            prov = getattr(self.services, "provisioner", None)
            done = getattr(prov, "done", None)
            return {"status": "success", "wait": wait, "at": now()} if callable(done) and done(
                packet.get("request_ids") or []) else None
        if wait == "connection":  # a self-serve workspace's GitHub connection (valxel_sdlc.connections)
            conns = getattr(self.services, "connections", None)
            if conns is None:
                return None
            missing = conns.github_missing(packet["workspace"], packet.get("orgs") or [], packet.get("repos") or [])
            return None if missing else {"status": "success", "wait": wait, "at": now()}
        if wait == "go_live":  # a hosted lite product's G6: over once product.yaml says it is live
            from .environments import hosted

            try:
                runtime = self.services.snapshot(packet["product_id"]).product.runtime
            except Exception:
                return None  # governance unreadable for now: keep waiting
            return None if hosted(runtime) else {"status": "success", "wait": wait, "at": now()}
        results = []
        for t in packet.get("targets", []):
            try:
                results.append({**t, **self._one(wait, t)})
            except Exception as exc:  # a flaky API is not a failed build: keep waiting, report it
                results.append({**t, "state": "pending", "message": f"{type(exc).__name__}: {exc}"})
        states = {r["state"] for r in results}
        if "failure" in states:
            failed = [r for r in results if r["state"] == "failure"]
            reason = f"{LABELS.get(wait, wait)} failed: " + "; ".join(
                f"{r.get('repo') or r.get('component')}{': ' + r['message'] if r.get('message') else ''}" for r in failed)
            failure = {"status": "failure", "wait": wait, "results": results, "reason": reason, "at": now()}
            if wait == "ci" and packet.get("quality"):
                # A red check may be a scanner or a test suite: let the policy say which, so security
                # findings reach security approvers and test failures go back to the build.
                q = self._quality(packet, {"wait": wait, "results": results, "at": now()})
                if q is not None and q["status"] in ("security", "failure"):
                    return q if q["status"] == "security" or not q.get("reason") else {**failure, **q}
                return {**failure, "quality": (q or {}).get("quality")}
            return failure
        if "pending" in states:
            since = packet.get("since")
            limit = packet.get("timeout_s") or TIMEOUT_S.get(wait, 3600)
            if since and (datetime.now(timezone.utc) - datetime.fromisoformat(since)).total_seconds() > limit:
                return {"status": "failure", "wait": wait, "results": results, "at": now(),
                        "reason": f"{LABELS.get(wait, wait)} still not done after {int(limit // 60)} minutes"}
            return None
        base = {"wait": wait, "results": results, "at": now()}
        if wait in ("change_set", "dev", "staging", "production"):
            self._start_post_deploy(packet, results)
        return self._quality(packet, base)

    def _quality(self, packet: dict, base: dict) -> dict | None:
        """Once CI, the build or the rollout is done, check the stage's test and security suites.
        Tests that fail send work back; blocking findings go to security approvers."""
        q = packet.get("quality")
        quality = getattr(self.services, "quality", None)
        if not q or not q.get("policy") or quality is None:
            return {"status": "success", **base}
        res = quality.check(q["stage"], q["policy"], q["targets"], q.get("waivers") or [])
        if res["status"] == "pending":
            since = packet.get("since")
            limit = packet.get("timeout_s") or TIMEOUT_S.get(packet["wait"], 3600)
            if since and (datetime.now(timezone.utc) - datetime.fromisoformat(since)).total_seconds() > limit:
                return {"status": "failure", **base, "quality": res,
                        "reason": f"Still waiting for {', '.join(res['pending'])} after {int(limit // 60)} minutes"}
            return None
        if res["status"] == "failed":
            return {"status": "failure", **base, "quality": res, "reason": "; ".join(res["test_failures"])}
        if res["status"] == "blocked":
            n = len(res["blocking"])
            return {"status": "security", **base, "quality": res,
                    "reason": f"{n} security finding{'s' if n != 1 else ''} at or above the blocking severity"}
        return {"status": "success", **base, "quality": res}
