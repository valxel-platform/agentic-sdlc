"""The release rehearsal: a release against a copy of the tool's database, before it's deployed.

One pod, its steps in order (platform-foundation gitops/apps/release-rehearsal runs it):

  serve           (sidecar, new image) copies the database through the cloud's DatabaseCopies, sets
                  the copy's password, and hands the URL out on the pod's loopback only; when the pod
                  ends, deletes the copy and writes the report through ReportStore
  install         (new image) puts this file in the work directory, for the old image to run
  sql CURRENT|NEW the SQL each image runs, to report what changed
  copy            waits for the copy, and records it
  smoke current   the running release against the copy: the API starts (its schema steps), reads
                  every product and feature, then the worker runs the copy's queue
  smoke candidate the new release: its schema changes run here, on real data; its worker writes
  smoke current-again  the running release again, against what the new one left: the rollback
  fingerprint     (each image) the files that steer the models (config/evals.yaml's triggers)
  evals candidate|current  when the fingerprints differ: the newest labelled cases from the copy,
                  replayed by each image through the eval gateway (valxel_sdlc.release_evals)
  done            exits 0 if every step passed; the report carries the evals' verdict apart

The eval steps are the only ones that call a model, and only with REHEARSAL_EVAL_GATEWAY_URL and _KEY: the
eval gateway, a gateway of its own with its own provider account and cap, never the serving one. The
same steps run in the tools staging plane on the committed corpus (`evals candidate corpus`, then
`publish-evals`), with no copy and through staging's own gateway.

The old image predates whatever this file adds, so the steps it runs (sql, smoke) use only the
standard library and the tool's own API, imported when they run. Only `serve` reaches a cloud, in
the new image. Every image runs offline (VALXEL_MODE=stub, VALXEL_DELIVERY=stub, no keys); the
pod's network limits it to the copy and the cloud's APIs. No step writes a password down.

REHEARSAL_DATABASE_URL instead of a copy runs the steps against any Postgres (no cloud), and with
no REHEARSAL_BUCKET the report is written to the work directory: how to try it on a laptop.
"""

from __future__ import annotations

import ast
import hashlib
import http.server
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote

WORK = Path(os.environ.get("REHEARSAL_WORK", "/work"))
FILES = Path(os.environ.get("REHEARSAL_FILES", "/rehearsal"))
COPY = os.environ.get("REHEARSAL_COPY", "valxel-rehearsal-sdlc")
PORT = int(os.environ.get("REHEARSAL_PORT", "8711"))
STEPS = ["sql-current", "sql-candidate", "copy", "smoke-current", "smoke-candidate", "smoke-current-again"]
STATEMENT = re.compile(r"^(CREATE|ALTER|DROP|TRUNCATE)\s+(OR\s+REPLACE\s+)?(UNIQUE\s+)?"
                       r"(TABLE|INDEX|TRIGGER|FUNCTION|VIEW|TYPE|SCHEMA|EXTENSION|SEQUENCE)\b", re.I)


# ---------------------------------------------------------------- what is rehearsed


def images(text: str) -> dict[str, str]:
    """The `  key: value` lines under `data:` of a releases file."""
    values, in_data = {}, False
    for line in text.splitlines():
        if line.startswith("data:"):
            in_data = True
        elif in_data and re.match(r"^  [a-z_]+:", line):
            k, v = line.strip().split(":", 1)
            values[k] = v.strip()
        elif in_data and line and not line.startswith(" "):
            in_data = False
    return values


def key(current: str, candidate: str) -> str:
    """The report's name: the images running and the images proposed, whatever the files' comments."""
    def canon(text: str) -> str:
        return "\n".join(f"{k}={v}" for k, v in sorted(images(text).items()))

    return hashlib.sha256(f"{canon(current)}\n--\n{canon(candidate)}".encode()).hexdigest()[:32]


def release_id(text: str) -> str:
    """One release's name, from its images: where its eval scores are kept (scores/<id>.json)."""
    return hashlib.sha256("\n".join(f"{k}={v}" for k, v in sorted(images(text).items())).encode()).hexdigest()[:32]


# ---------------------------------------------------------------- steps


def record(step: str, ok: bool, started: float, **detail) -> None:
    WORK.mkdir(parents=True, exist_ok=True)
    row = {"step": step, "ok": ok, "seconds": round(time.time() - started, 1), **detail}
    with open(WORK / "steps.jsonl", "a") as f:
        f.write(json.dumps(row) + "\n")
    print(json.dumps(row), flush=True)


def statements(package: Path) -> list[str]:
    """Every DDL statement in an installed valxel_sdlc, one per line (ADR 0012's scan)."""
    out = set()
    for path in sorted(package.rglob("*.py")):
        try:
            tree = ast.parse(path.read_text(), str(path))
        except SyntaxError:
            continue
        parts = {id(v) for n in ast.walk(tree) if isinstance(n, ast.JoinedStr) for v in n.values}
        for node in ast.walk(tree):
            if id(node) in parts:  # a piece of an f-string, read with it
                continue
            if isinstance(node, ast.JoinedStr):
                text = "".join(str(v.value) if isinstance(v, ast.Constant) else "{}" for v in node.values)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                text = node.value
            else:
                continue
            for stmt in text.split(";"):
                flat = " ".join(stmt.split())
                if STATEMENT.match(flat) and len(flat) < 2000:
                    out.add(flat)
    return sorted(out)


def sql(label: str) -> int:
    started = time.time()
    import valxel_sdlc

    found = statements(Path(valxel_sdlc.__file__).parent)
    (WORK / f"sql-{label}.txt").write_text("\n".join(found) + "\n")
    record(f"sql-{label}", True, started, statements=len(found))
    return 0


def install() -> int:
    """This file into the work directory, where the old image runs it, with the candidate's eval
    settings (config/evals.yaml) as JSON, for both images' fingerprints."""
    WORK.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(__file__, WORK / "rehearsal.py")
    from valxel_sdlc import release_evals

    (WORK / "evals.json").write_text(json.dumps(release_evals.load(_roots()["config"][0])))
    return 0


# ---------------------------------------------------------------- evals (valxel_sdlc.release_evals)


def _roots() -> dict[str, list[Path]]:
    """Where an image's trigger files are; for config, the pinned config image's, else the pinned
    sdlc-config checkout, then the tool's own (the files that stayed with the code)."""
    import valxel_sdlc

    pkg = Path(valxel_sdlc.__file__).resolve().parent
    root = Path(os.environ.get("VALXEL_ROOT") or pkg.parents[1])
    over = [Path(os.environ["VALXEL_CONFIG_DIR"])] if os.environ.get("VALXEL_CONFIG_DIR") else []
    return {"config": [*over, root / "sdlc-config" / "config", root / "config"], "package": [pkg], "root": [root],
            "plugins": [Path(os.environ.get("VALXEL_SKILLS_DIR") or root / "plugins"), root / "plugins"]}


def fingerprint(triggers: list[str], roots: dict[str, list[Path]] | None = None) -> dict[str, str]:
    """Each trigger file's sha256, by <root>:<path>; the first root that has a path wins (an overlay)."""
    roots = roots or _roots()
    out: dict[str, str] = {}
    for t in triggers:
        kind, _, pattern = t.partition(":")
        for base in roots.get(kind, []):
            if not base.is_dir():
                continue
            for p in sorted(base.glob(pattern)):
                name = f"{kind}:{p.relative_to(base)}"
                if p.is_file() and "__pycache__" not in p.parts and name not in out:
                    out[name] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def fingerprint_step(label: str) -> int:
    started = time.time()
    triggers = json.loads((WORK / "evals.json").read_text()).get("triggers") or []
    found = fingerprint(triggers)
    (WORK / f"fingerprint-{label}.json").write_text(json.dumps(found, sort_keys=True))
    record(f"fingerprint-{label}", True, started, files=len(found))
    return 0


def changed() -> list[str]:
    """The trigger files that differ between the two images."""
    a, b = (json.loads((WORK / f"fingerprint-{x}.json").read_text()) for x in ("current", "candidate"))
    return sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))


KEEP = ("VALXEL_ROOT", "VALXEL_SKILLS_DIR", "VALXEL_PLUGIN_SRC", "VALXEL_CODEX_HOME", "VALXEL_CONFIG_DIR")


def _eval_env() -> dict[str, str]:
    """Live, but only through the eval gateway; stand-ins for every integration with side effects."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("VALXEL_", "REHEARSAL_EVAL_GATEWAY_KEY"))
           or k in KEEP}
    env.update({
        "VALXEL_MODE": "live", "VALXEL_DELIVERY": "stub", "VALXEL_STRICT": "0", "VALXEL_AUTH": "dev",
        "VALXEL_GOVERNANCE_SOURCE": "local", "VALXEL_TRACE_ENVIRONMENT": "test",
        "VALXEL_ARTIFACT_DIR": str(WORK / "artifacts"),
        "VALXEL_LLM_GATEWAY_URL": os.environ["REHEARSAL_EVAL_GATEWAY_URL"],
        "VALXEL_LLM_GATEWAY_API_KEY": os.environ["REHEARSAL_EVAL_GATEWAY_KEY"],
    })
    env.pop("DATABASE_URL", None)
    return env


def _sub(args: list[str], env: dict[str, str], timeout: int) -> None:
    out = subprocess.run([sys.executable, __file__, *args], env=env, capture_output=True, text=True,  # noqa: S603
                         timeout=timeout, check=False)
    if out.returncode != 0:
        raise AssertionError((out.stderr.strip().splitlines() or ["no output"])[-1][:400])


def evals_step(label: str, source: str = "production") -> int:
    """One image's run. The candidate picks the cases (production: the copy's newest labelled ones;
    corpus: the committed ones in its own evals/cases) and runs first; the running image replays the
    same file."""
    started, step = time.time(), f"evals-{label}"
    try:
        if not (os.environ.get("REHEARSAL_EVAL_GATEWAY_URL") and os.environ.get("REHEARSAL_EVAL_GATEWAY_KEY")):
            record(step, True, started, skipped="no eval gateway (REHEARSAL_EVAL_GATEWAY_URL and _KEY)")
            return 0
        diff = changed()
        if not diff:
            record(step, True, started, skipped="nothing that steers the models changed")
            return 0
        env = _eval_env()
        if label == "candidate":
            pick = dict(env)
            if source == "production":
                pick["DATABASE_URL"] = _env()["DATABASE_URL"]
            _sub(["eval-cases", source], pick, 900)
        _sub(["eval-run", label], env, int(os.environ.get("REHEARSAL_EVAL_TIMEOUT_S", "3600")))
        record(step, True, started, source=source, changed=diff[:30])
        return 0
    except Exception as e:  # noqa: BLE001 - a failed eval run is the evals' verdict, not the rehearsal's
        record(step, True, started, error=f"{type(e).__name__}: {e}"[:500])
        return 0


def eval_cases(source: str) -> int:
    """The cases both images replay, written to the work directory (the candidate's code)."""
    from valxel_sdlc import evals, release_evals

    s = json.loads((WORK / "evals.json").read_text())
    if source == "corpus":
        cases = release_evals.corpus(_roots()["root"][0])
    else:
        from psycopg.rows import dict_row

        from valxel_sdlc.secret_ring import get
        from valxel_sdlc.tenancy import PLATFORM, bound, make_pool

        pool = make_pool(get("DATABASE_URL"), max_size=2, kwargs={"autocommit": True, "row_factory": dict_row})
        with bound(PLATFORM):  # cases from every product
            cases = evals.PostgresEvalStore(pool).cases(data_classes=tuple(s.get("data_classes") or ("general",)),
                                                        limit_per_phase=int(s.get("cases_per_phase") or 5))
    evals.dump_jsonl(cases + evals.injection_cases(), WORK / "eval-cases.jsonl")
    return 0


def eval_run(label: str) -> int:
    """This image's replay of the cases, under its own config (only its long-standing evals API)."""
    from valxel_sdlc import evals
    from valxel_sdlc.config import load_settings

    s = json.loads((WORK / "evals.json").read_text())
    cases = evals.load_jsonl(WORK / "eval-cases.jsonl")
    out = evals.run(evals.services_for(load_settings(database_url="")), cases,
                    budget_usd=float(s.get("budget_usd") or 20))
    (WORK / f"eval-{label}.json").write_text(json.dumps(out, default=str))
    return 0


def _eval_sandbox(services, budget_usd: float):
    """The coder's and reviewer's cases, replayed in an eval session (the chart's eval-session pool,
    claimed by this job) under the candidate's config, with a gateway token minted for the run; None
    where the job has no such pool."""
    if os.environ.get("VALXEL_SESSION_POOL") != "eval-session":
        return None
    from valxel_sdlc import code_eval_runner

    cfg = services.settings.config_dir
    return lambda cs: code_eval_runner.run(services, cs, cfg, cfg, budget_usd=budget_usd,
                                           sides=("candidate",))["candidate"]


def grade_step(source: str) -> int:
    """The evals, black box (ADR 0018, grader/release.py): the candidate runs in this process as a
    throwaway eval install, the driver sends the cases through its API, its critic takes the critic
    suite, and the tiers compare it with the running release's stored scores."""
    from valxel_sdlc import evals, release_evals
    from valxel_sdlc.config import load_settings
    from valxel_sdlc.grader import driver, feed, production
    from valxel_sdlc.grader import release as black_box

    started = time.time()
    s = json.loads((WORK / "evals.json").read_text())
    if not (os.environ.get("REHEARSAL_EVAL_GATEWAY_URL") and os.environ.get("REHEARSAL_EVAL_GATEWAY_KEY")):
        record("evals-graded", True, started, skipped="no eval gateway (REHEARSAL_EVAL_GATEWAY_URL and _KEY)")
        return 0
    # drift: the running release against its own stored scores, weekly, whatever changed (nothing did)
    diff = ["drift"] if source == "drift" else changed() if (FILES / "current.yaml").exists() else ["first release"]
    if not diff:
        record("evals-graded", True, started, skipped="nothing that steers the models changed")
        return 0
    if source == "production":  # the rehearsal's database copy: its cases, and the candidate runs on it
        os.environ.update(DATABASE_URL=_env()["DATABASE_URL"])  # handed to the in-process candidate
    corpus = source in ("corpus", "drift")
    if not (WORK / "eval-cases.jsonl").exists():
        eval_cases("corpus" if corpus else source)
    cases = [c.as_dict() for c in evals.load_jsonl(WORK / "eval-cases.jsonl")
             if corpus or evals.locked(c.id)]  # products' cases: the locked share only
    if corpus:  # and the sample features, driven through the candidate
        cases += [c.as_dict() for c in release_evals.corpus(_roots()["root"][0], driven=True)
                  if c.phase in ("discovery", "spec", "design", "architecture", "plan")]
    current = (FILES / "current.yaml").read_text() if (FILES / "current.yaml").exists() else ""
    candidate = (FILES / "candidate.yaml").read_text() if (FILES / "candidate.yaml").exists() else ""
    bucket = os.environ.get("REHEARSAL_BUCKET", "")
    if bucket:
        from valxel_sdlc.cloud import report_store

        store = report_store(bucket)
    else:
        store = production.DirStore(WORK)
    # This job's own throwaway eval install (eval_install.py): the candidate, in this process, with its
    # models only through the eval gateway, nothing delivered, no audit sink, and a key for this run.
    os.environ.update({"VALXEL_LLM_GATEWAY_URL": os.environ["REHEARSAL_EVAL_GATEWAY_URL"],
                       "VALXEL_LLM_GATEWAY_API_KEY": os.environ["REHEARSAL_EVAL_GATEWAY_KEY"],
                       "VALXEL_EVAL_INSTALL": {"corpus": "staging", "drift": "drift"}.get(source, "rehearsal"),
                       "VALXEL_DELIVERY": "stub", "VALXEL_GRADER_KEY": os.urandom(32).hex(),
                       # Nobody signs in: only the driver's routes are used, and nothing listens on a port.
                       "VALXEL_AUTH": "dev", "VALXEL_SESSION_SECRET": os.urandom(32).hex()})
    for name in ("VALXEL_AUDIT_SINK", "VALXEL_AUDIT_KAFKA_BOOTSTRAP", "VALXEL_AUDIT_ANCHOR_BUCKET", "VALXEL_STRICT"):
        os.environ.pop(name, None)
    services = evals.services_for(load_settings(database_url=""))
    from fastapi.testclient import TestClient

    from valxel_sdlc.api.app import create_app

    try:
        with TestClient(create_app()) as client:
            opener = _in_process(client)
            v = black_box.run("http://candidate", cases, feed.key(), store,
                              current_key=release_id(current) if current else "", candidate_key=release_id(candidate),
                              bar=s.get("bar") or {}, services=services, trials=int(s.get("trials") or 3),
                              # where each bucket's policy lets this job read and write: staging's evals/,
                              # the tools account's rehearsals/ (corpus scores and products' kept apart)
                              prefix="evals/" if source == "corpus" else "rehearsals/" if source == "production"
                              else "rehearsals/drift/",
                              replay=lambda cs: evals.run(services, cs, budget_usd=float(s.get("budget_usd") or 20)),
                              sandbox=_eval_sandbox(services, float(s.get("budget_usd") or 20)),
                              run_case=lambda url, case, k: driver.run_case(url, case, k, opener=opener),
                              fetch=lambda url, after, k: feed.fetch(url, after, k, opener=opener))
    except Exception as exc:  # noqa: BLE001 - reported as the evals' error, not a crash of the rehearsal
        record("evals-graded", False, started, error=str(exc)[:500])
        return 1
    (WORK / "eval-graded.json").write_text(json.dumps(v, default=str))
    record("evals-graded", True, started, cases=v["cases"], state=v["state"])
    print(v["markdown"], flush=True)
    if source == "drift" and v["state"] == "below_bar":
        # Drift has no release to stop: this line is the tools cluster's event alarm (platform-foundation
        # docs/heartbeats.md), and the job fails.
        print(f"event=eval-drift-below-bar release={release_id(candidate)}", flush=True)
        return 1
    return 0


def _in_process(client):
    """An opener for urllib requests that answers them from the in-process app (a TestClient)."""
    import contextlib
    import io
    from urllib.parse import urlparse

    @contextlib.contextmanager
    def opener(req, timeout=None):
        u = urlparse(req.full_url)
        r = client.request(req.get_method(), u.path + (f"?{u.query}" if u.query else ""), content=req.data,
                           headers=dict(req.header_items()))
        if r.status_code >= 400:
            raise urllib.error.HTTPError(req.full_url, r.status_code, r.text[:200], None, None)
        yield io.BytesIO(r.content)

    return opener


def _sidecar(path: str) -> tuple[int, dict]:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}{path}", timeout=10) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def copy() -> int:
    """Wait for the sidecar's copy, then record it (it has no password to give away here)."""
    started = time.time()
    while time.time() - started < float(os.environ.get("REHEARSAL_COPY_WAIT_S", "7200")):
        try:
            _, state = _sidecar("/status")
        except OSError:
            time.sleep(5)
            continue
        if state.get("state") == "ready":
            record("copy", True, started, **{k: v for k, v in state.items() if k != "state"})
            return 0
        if state.get("state") == "failed":
            record("copy", False, started, error=state.get("error", ""))
            return 1
        time.sleep(20)
    record("copy", False, started, error="no copy within the wait")
    return 1


def _expect(ok: object, problem: str) -> None:
    """A check that fails the step (an assert would vanish under python -O)."""
    if not ok:
        raise AssertionError(problem)


def _env() -> dict[str, str]:
    code, got = _sidecar("/database")
    if code != 200:
        raise RuntimeError(f"no database from the sidecar ({code}): {got.get('error') or got.get('state')}")
    env = {k: v for k, v in os.environ.items() if not k.startswith("VALXEL_")}
    env.update({
        "DATABASE_URL": got["url"],
        # Offline: stand-ins for every integration, no keys, dev sign-in (ADR 0004).
        "VALXEL_MODE": "stub", "VALXEL_DELIVERY": "stub", "VALXEL_STRICT": "0", "VALXEL_AUTH": "dev",
        "VALXEL_RUN_QUEUE": "postgres", "VALXEL_GOVERNANCE_SOURCE": "local",
        "VALXEL_TRACE_ENVIRONMENT": "test", "VALXEL_ARTIFACT_DIR": str(WORK / "artifacts"),
        "VALXEL_WATCH_INTERVAL_S": "3600", "VALXEL_WORKER_CONCURRENCY": "2",
    })
    return env


def _api_checks(env: dict[str, str]) -> dict:
    """The API checks in a process of their own, with exactly this environment."""
    out = subprocess.run([sys.executable, __file__, "api-checks"], env=env, capture_output=True, text=True,  # noqa: S603
                         timeout=900, check=False)
    if out.returncode != 0:
        errors = [ln for ln in out.stderr.splitlines() if re.match(r"^[\w.]+(Error|Exception|Timeout|Exit)\b", ln)]
        raise AssertionError((errors or out.stderr.strip().splitlines() or ["no output"])[-1][:400])
    return dict(json.loads(out.stdout.strip().splitlines()[-1]))


def api_checks() -> dict:
    """Start the API (its schema steps run as it starts) and read what's stored. A failure names the
    path and status, never a response's body: the report holds no data from the copy."""
    from fastapi.testclient import TestClient

    from valxel_sdlc.api.app import create_app

    t0 = time.time()
    with TestClient(create_app()) as c:
        started_s = round(time.time() - t0, 1)
        _expect(c.get("/api/healthz").status_code == 200, "healthz")
        teams = [t for t in os.environ.get("REHEARSAL_TEAMS", "valxel-platform/platform").split(",") if t]
        r = c.post("/api/auth/dev-login", json={"login": "release-rehearsal", "teams": teams})
        _expect(r.status_code == 200, f"dev sign-in: {r.status_code}")
        # Then as a member of every product's organization, so it reads every feature.
        r = c.get("/api/products")
        _expect(r.status_code == 200, f"/api/products: {r.status_code}")
        products = r.json() if isinstance(r.json(), dict) else {}
        orgs = sorted({str(p.get("governance_repo", "")).split("/")[0] for p in products.values()
                       if isinstance(p, dict)} - {""})
        r = c.post("/api/auth/dev-login", json={"login": "release-rehearsal", "teams": teams, "orgs": orgs})
        _expect(r.status_code == 200, f"dev sign-in: {r.status_code}")
        r = c.get("/api/features")
        _expect(r.status_code == 200, f"/api/features: {r.status_code}")
        body = r.json()
        listed = body if isinstance(body, list) else body.get("features", [])
        read = 0
        for f in listed[: int(os.environ.get("REHEARSAL_READ_FEATURES", "40"))]:
            fid = f.get("id") or f.get("feature_id")
            r = c.get(f"/api/features/{quote(str(fid), safe='')}")
            _expect(r.status_code == 200, f"/api/features/{fid}: {r.status_code}")
            read += 1
        for path in ("/api/inbox", "/api/products"):
            r = c.get(path)
            _expect(r.status_code == 200, f"{path}: {r.status_code}")
    return {"api_start_s": started_s, "features": len(listed), "features_read": read}


def _worker_checks(env: dict[str, str], seconds: int) -> dict:
    """Run the worker on the copy's queue for a while: it claims and runs work, offline, and writes."""
    import socket

    with socket.socket() as probe:  # a free port: nothing else in the pod (or a test run) has it
        probe.bind(("127.0.0.1", 0))
        port = str(probe.getsockname()[1])
    p = subprocess.Popen(["valxel", "worker", "--port", port], env=env)  # noqa: S603,S607 - the image's own CLI
    try:
        deadline, healthy = time.time() + 180, False
        while time.time() < deadline and not healthy:
            if p.poll() is not None:
                raise AssertionError(f"worker exited with {p.returncode} as it started")
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=5) as r:
                    healthy = r.status == 200
            except OSError:
                time.sleep(3)
        _expect(healthy, "worker never became healthy")
        time.sleep(seconds)
        _expect(p.poll() is None, f"worker exited with {p.returncode}")
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=5) as r:
            state = json.load(r)
        _expect(state.get("ok"), "worker unhealthy")
        return {"worker_queue": state.get("queue"), "worker_ran_s": seconds}
    finally:
        p.send_signal(signal.SIGTERM)
        try:
            p.wait(60)
        except subprocess.TimeoutExpired:
            p.kill()


def smoke(label: str) -> int:
    started = time.time()
    step = f"smoke-{label}"
    try:
        env = _env()
        detail = _api_checks(env)
        detail.update(_worker_checks(env, int(os.environ.get("REHEARSAL_WORKER_S", "120"))))
        import valxel_sdlc

        detail["version"] = getattr(valxel_sdlc, "__version__", "")
        record(step, True, started, **detail)
        return 0
    except Exception as e:  # noqa: BLE001 - the step's result is the record
        record(step, False, started, error=f"{type(e).__name__}: {e}"[:500])
        return 1


# ---------------------------------------------------------------- the report


def report() -> dict:
    current = (FILES / "current.yaml").read_text() if (FILES / "current.yaml").exists() else ""
    candidate = (FILES / "candidate.yaml").read_text() if (FILES / "candidate.yaml").exists() else ""
    steps = []
    if (WORK / "steps.jsonl").exists():
        steps = [json.loads(line) for line in (WORK / "steps.jsonl").read_text().splitlines() if line.strip()]
    done_ = {s["step"]: s["ok"] for s in steps}

    def lines(name: str) -> set[str]:
        path = WORK / f"sql-{name}.txt"
        return set(path.read_text().splitlines()) - {""} if path.exists() else set()

    before, after = lines("current"), lines("candidate")
    return {
        "key": key(current, candidate),
        "passed": all(done_.get(s) for s in STEPS),
        "current": images(current),
        "candidate": images(candidate),
        "schema_changed": before != after,
        "sql_added": sorted(after - before)[:50],
        "sql_removed": sorted(before - after)[:50],
        "steps": steps,
        "missing": [s for s in STEPS if s not in done_],
        "evals": evals_report(steps),
        "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def evals_report(steps: list[dict]) -> dict:
    """The evals' verdict (valxel_sdlc.release_evals), apart from whether the release works."""
    ran = {s["step"]: s for s in steps if s["step"].startswith("evals-")}
    graded = WORK / "eval-graded.json"
    if "evals-graded" in ran:  # black box (ADR 0018)
        if not ran["evals-graded"]["ok"]:
            return {"state": "error", "reason": ran["evals-graded"].get("error", "")}
        return {"source": "black box", **json.loads(graded.read_text())}
    cand = ran.get("evals-candidate")
    if cand is None:
        return {"state": "not_run"}
    if cand.get("skipped") or cand.get("error"):
        return {"state": "skipped" if cand.get("skipped") else "error",
                "reason": cand.get("skipped") or cand.get("error")}
    from valxel_sdlc import release_evals

    def read(label: str) -> dict | None:
        path = WORK / f"eval-{label}.json"
        return json.loads(path.read_text()) if path.exists() else None

    s = json.loads((WORK / "evals.json").read_text())
    verdict = release_evals.judge(read("current"), read("candidate") or {"results": []}, s.get("bar") or {})
    return {"source": cand.get("source"), "changed": cand.get("changed", []), **verdict}


def publish_evals() -> int:
    """The staging corpus run's verdict, as its own report: evals/<key>-corpus.json."""
    result = report()
    body = json.dumps({k: result[k] for k in ("key", "current", "candidate", "evals", "finished_at")},
                      indent=2).encode()
    bucket = os.environ.get("REHEARSAL_BUCKET", "")
    if bucket:
        from valxel_sdlc.cloud import report_store

        report_store(bucket).put(f"evals/{result['key']}-corpus.json", body)
    else:
        (WORK / "evals-report.json").write_bytes(body)
    print(body.decode(), flush=True)
    return 0


def done() -> int:
    result = report()
    print(json.dumps(result, indent=2), flush=True)
    return 0 if result["passed"] else 1


# ---------------------------------------------------------------- the sidecar


class _Copy:
    """The copy, made in the background; its URL, password included, only ever in memory."""

    def __init__(self) -> None:
        self.state, self.url, self.error, self.made = "copying", "", "", False
        self.detail: dict[str, object] = {}

    def make(self) -> None:
        started = time.time()
        try:
            if os.environ.get("REHEARSAL_DATABASE_URL"):
                self.url, self.state = os.environ["REHEARSAL_DATABASE_URL"], "ready"
                self.detail = {"copy": "REHEARSAL_DATABASE_URL"}
                return
            from valxel_sdlc.cloud import database_copies, provider

            copies, source = database_copies(), os.environ["REHEARSAL_SOURCE"]
            copies.delete(COPY)  # a rehearsal stopped half way leaves one behind
            got = None
            while got is None:  # until a copy that's still being deleted is gone
                try:
                    got = copies.copy(source, COPY)
                except Exception as exc:  # only "it's still there" is retried
                    gone_soon = re.search(r"exist|being deleted|conflict|409", str(exc), re.I)
                    if not gone_soon or time.time() - started > 1800:
                        raise
                    time.sleep(30)
            self.made = True
            restored = time.time()
            password = copies.set_password(COPY, got["user"])
            name = os.environ.get("REHEARSAL_DATABASE", "valxel_sdlc")
            self.url = (f"postgresql://{quote(got['user'], safe='')}:{quote(password, safe='')}@{got['host']}:"
                        f"{got.get('port', 5432)}/{name}?sslmode=require")
            self.detail = {"cloud": provider(), "source": source, "restore_s": round(restored - started),
                           "password_s": round(time.time() - restored)}
            self.state = "ready"
        except Exception as exc:  # noqa: BLE001 - reported to the copy step
            self.error, self.state = f"{type(exc).__name__}: {exc}"[:500], "failed"


def serve(stop: threading.Event | None = None) -> int:
    """Until SIGTERM (the pod ending), or `stop` in a test."""
    copy_ = _Copy()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body: dict[str, object]
            if self.path == "/database" and copy_.state == "ready":
                code, body = 200, {"url": copy_.url}
            elif self.path == "/status":
                code, body = 200, {"state": copy_.state, "error": copy_.error, **copy_.detail}
            else:
                code, body = (500 if copy_.state == "failed" else 503), {"state": copy_.state, "error": copy_.error}
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_args) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    threading.Thread(target=copy_.make, daemon=True).start()
    if stop is None:
        stop = threading.Event()
        signal.signal(signal.SIGTERM, lambda *_: stop.set())  # type: ignore[union-attr]
    stop.wait()
    server.shutdown()
    server.server_close()
    result = report()
    if copy_.made:
        try:
            from valxel_sdlc.cloud import database_copies

            database_copies().delete(COPY)
            result["copy_deleted"] = True
        except Exception as exc:  # noqa: BLE001 - the next rehearsal deletes it first; say so
            result["copy_deleted"] = f"failed: {str(exc)[:200]}"
    body = json.dumps(result, indent=2).encode()
    bucket = os.environ.get("REHEARSAL_BUCKET", "")
    if bucket:
        from valxel_sdlc.cloud import report_store

        report_store(bucket).put(f"rehearsals/{result['key']}.json", body)
    else:
        (WORK / "report.json").write_bytes(body)
    print(json.dumps({"published": result["key"], "passed": result["passed"]}), flush=True)
    return 0


def main(argv: list[str]) -> int:
    cmd, *rest = argv or ["done"]
    steps = {"serve": serve, "install": install, "copy": copy, "done": done, "publish-evals": publish_evals}
    if cmd in steps:
        return steps[cmd]()
    if cmd == "api-checks":  # smoke's API checks, in a process of their own
        print(json.dumps(api_checks()), flush=True)
        return 0
    # Steps with an argument; eval-cases and eval-run are the eval steps' own processes.
    with_arg = {"sql": sql, "smoke": smoke, "fingerprint": fingerprint_step,
                "evals": lambda label: evals_step(label, *rest[1:2]), "grade": grade_step,
                "eval-cases": eval_cases, "eval-run": eval_run}
    if cmd in with_arg and rest:
        return with_arg[cmd](rest[0])
    print("valxel rehearse serve | install | sql LABEL | copy | smoke LABEL | fingerprint LABEL | "
          "evals LABEL [production|corpus] | grade [production|corpus] | done | publish-evals", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
