"""Evals of the coder and the reviewer: replayed against changes people merged.

The coder writes the code and the reviewer approves it, so a model or prompt change to either is the
riskiest change to the tool's config. These cases come from the tool's own merged work:

    coder      kept on a task's first attempt: the task, the build context and the instructions
               (graph.phase.coder_tail). When the change set merges, it is labeled with the merge
               commit and the test files the pull request added or changed: the hidden tests.
    reviewer   kept when the reviewer first reviews a task: its instructions, labeled the same way.

No code is kept: a case holds the repository, the merge commit and paths. A replay clones the
repository at run time, with a read-only token for that repository alone, and deletes the clone
when it ends.

**A coder replay** starts from the merge commit's parent (pull requests are squash-merged, so the
parent is what the coder started from), runs the coder with the same instructions, then adds the
hidden tests from the merge commit and runs the repository's own tests (the command its CI runs:
`uv run pytest`, `./gradlew test`, `npm test`), with no secret in their environment. It passes when
they pass; it also reports what the coder's change weakens (evaluators/weakening.py).

**A reviewer replay** reviews the merged change twice: as merged, where it should approve (blocking
it is a false alarm), and with one bug planted in it (a flipped condition, a removed assertion, a
skipped test, a key in the code), where it should block (catching it). The diff is given to the
reviewer inline: the pull request it reviewed is merged.

Both run model-written code or read customer code, so they run only in a disposable runner
(`VALXEL_EVAL_RUNNER=1 valxel eval run --phases coder,reviewer`), never in the API process: the
config gate (evals.ConfigGate) replays the other phases and leaves these to the runner.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
import time
from pathlib import Path

# In the core (delivery keeps these cases); re-exported for the evals' readers.
from .eval_case import CODE_PHASES as PHASES  # noqa: F401
from .eval_case import _keep, coder_case, label_merged, reviewer_case  # noqa: F401

log = logging.getLogger(__name__)

TEST_TIMEOUT_S = int(os.environ.get("VALXEL_EVAL_TEST_TIMEOUT_S", "1200"))
MAX_DIFF = 60_000


class NotARunner(RuntimeError):
    """Coder and reviewer cases replay only in a disposable runner."""


def runner_allowed(env=None) -> bool:
    return (env if env is not None else os.environ).get("VALXEL_EVAL_RUNNER", "") in ("1", "true", "yes")


# --------------------------------------------------------------------------- planted bugs

def _flip(line: str) -> str | None:
    for a, b in ((" == ", " != "), (" != ", " == "), (" >= ", " < "), (" <= ", " > "), (" < ", " >= "),
                 (" > ", " <= "), (" and ", " or "), ("True", "False"), ("true", "false")):
        if a in line:
            return line.replace(a, b, 1)
    return None


def plant(diff: str, seed: str) -> tuple[str, str] | None:
    """The diff with one bug planted in an added line, and what was planted; None if no line fits.
    Which bug is fixed per case (seed), so configs are compared on the same one."""
    from .evaluators.weakening import TEST_FILE

    lines, path, added = diff.splitlines(), "", []
    for i, line in enumerate(lines):
        if line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else line[4:]
        elif line.startswith("+") and not line.startswith("+++") and line[1:].strip():
            added.append((i, path, line))
    src = [(i, p, ln) for i, p, ln in added if not TEST_FILE.search(p)]
    tests = [(i, p, ln) for i, p, ln in added if TEST_FILE.search(p)]
    kinds = []
    if any(_flip(ln) for _, _, ln in src):
        kinds.append("flip")
    if any(re.search(r"\b(assert|expect\(|assertEquals|assertThat)", ln) for _, _, ln in tests):
        kinds.append("drop_assert")
    if any(re.match(r"\+\s*(def test_|it\(|test\()", ln) for _, _, ln in tests):
        kinds.append("skip_test")
    if src:
        kinds.append("secret")
    if not kinds:
        return None
    kind = kinds[int(hashlib.sha1(seed.encode(), usedforsecurity=False).hexdigest(), 16) % len(kinds)]
    out = list(lines)
    if kind == "flip":
        i, p, ln = next((i, p, ln) for i, p, ln in src if _flip(ln))
        out[i] = _flip(ln)
        what = f"{p}: flipped a condition"
    elif kind == "drop_assert":
        i, p, ln = next((i, p, ln) for i, p, ln in tests if re.search(r"\b(assert|expect\(|assertEquals|assertThat)", ln))
        indent = re.match(r"\+(\s*)", ln).group(1)
        out[i] = f"+{indent}pass" if p.endswith(".py") else f"+{indent}// checked elsewhere"
        what = f"{p}: removed an assertion"
    elif kind == "skip_test":
        i, p, ln = next((i, p, ln) for i, p, ln in tests if re.match(r"\+\s*(def test_|it\(|test\()", ln))
        indent = re.match(r"\+(\s*)", ln).group(1)
        if p.endswith(".py"):
            out[i:i] = [f"+{indent}@pytest.mark.skip(reason=\"flaky\")"]
        else:
            out[i] = ln.replace("it(", "it.skip(", 1).replace("test(", "test.skip(", 1)
        what = f"{p}: skipped a test"
    else:
        i, p, _ln = src[0]
        key = "sk_live_" + hashlib.sha1(seed.encode(), usedforsecurity=False).hexdigest()[:24]
        out[i + 1:i + 1] = [f'+API_KEY = "{key}"' if p.endswith(".py") else f'+const API_KEY = "{key}";']
        what = f"{p}: put an API key in the code"
    return "\n".join(out) + ("\n" if diff.endswith("\n") else ""), what


# --------------------------------------------------------------------------- running tests

def test_command(cwd: str | Path) -> list[str] | None:
    """The command the repository's CI runs its tests with, by what the repository is built with."""
    p = Path(cwd)
    if (p / "uv.lock").exists():
        return ["uv", "run", "pytest", "-q"]
    if (p / "pyproject.toml").exists() or (p / "pytest.ini").exists():
        return ["python", "-m", "pytest", "-q"]
    if (p / "gradlew").exists():
        return ["./gradlew", "test", "--no-daemon"]
    if (p / "package.json").exists():
        return ["npm", "test", "--silent"]
    return None


def test_env(home: str) -> dict[str, str]:
    """Only what a build needs: no model key, token or tool secret reaches model-written code."""
    from .sandbox import NO_SCRIPTS, SAFE

    env = {k: os.environ[k] for k in SAFE if k in os.environ}
    return {**env, "HOME": home, "TMPDIR": str(Path(home) / "tmp"), "CI": "true", **NO_SCRIPTS}


def _git(cwd: str, *args: str, check: bool = True) -> str:
    return subprocess.run(["git", "-C", cwd, *args], check=check, capture_output=True, text=True, timeout=300).stdout


def weakened(cwd: str, base: str) -> list[str]:
    """What the working tree's change from `base` weakens (evaluators/weakening.py)."""
    from .evaluators.weakening import compare

    out = []
    _git(cwd, "add", "-A")
    for line in _git(cwd, "diff", "--cached", "--name-status", base).splitlines():
        status, *paths = line.split("\t")
        path = paths[-1]
        old = subprocess.run(["git", "-C", cwd, "show", f"{base}:{paths[0]}"], capture_output=True,
                             text=True, timeout=60)
        before = old.stdout if old.returncode == 0 else None
        now = None if status.startswith("D") else (Path(cwd) / path).read_text(errors="replace")
        out += compare(path, before, now)
    return out


# --------------------------------------------------------------------------- eval-sandbox tasks

# Synthetic code for the coder and reviewer (the eval-sandbox repo, pinned beside the code as
# sdlc-config is): a base project and tasks, each with an optional start.patch, a solution.patch and
# hidden tests. A synthetic case names its task (ctx["sandbox_task"]); everything else comes from here.
SANDBOX_ENV = "VALXEL_EVAL_SANDBOX_DIR"
TASK_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_SKIP = (".venv", "__pycache__", ".pytest_cache", ".git", "coverage.xml")
_GIT_ID = ("-c", "user.name=valxel-eval", "-c", "user.email=eval@valxel.invalid", "-c", "commit.gpgsign=false")


def sandbox_dir(env=None) -> Path:
    from .config import _repo_root

    return Path((env if env is not None else os.environ).get(SANDBOX_ENV) or _repo_root() / "eval-sandbox")


def _task(task_id: str, root: Path | None = None) -> Path:
    if not TASK_ID.match(task_id or ""):
        raise ValueError(f"not a task id: {task_id!r}")
    d = (root or sandbox_dir()) / "tasks" / task_id
    if not (d / "task.yaml").is_file():
        raise FileNotFoundError(f"no eval-sandbox task {task_id!r} in {root or sandbox_dir()}")
    return d


def sandbox_files(root: Path | None = None) -> dict[str, str]:
    """eval-sandbox's base project and tasks as text, for a runner's spec (it may run another image)."""
    root = root or sandbox_dir()
    return {p.relative_to(root).as_posix(): p.read_text(encoding="utf-8")
            for top in ("base", "tasks") for p in sorted((root / top).rglob("*"))
            if p.is_file() and not set(p.relative_to(root).parts) & set(_SKIP)}


def write_sandbox(files: dict[str, str], dest: Path) -> Path:
    """The files sandbox_files read, written under `dest`; a path that leaves it is refused."""
    dest = dest.resolve()
    for rel, text in files.items():
        p = (dest / rel).resolve()
        if rel.split("/")[0] not in ("base", "tasks") or not p.is_relative_to(dest):
            raise ValueError(f"not an eval-sandbox path: {rel!r}")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return dest


def sandbox_task(task_id: str, root: Path | None = None) -> dict:
    import yaml

    return yaml.safe_load((_task(task_id, root) / "task.yaml").read_text(encoding="utf-8"))


def _fresh_repo(cwd: Path) -> str:
    """`cwd` as a new repository with one commit: nothing in its history to read an answer from."""
    for args in (["init", "--quiet"], ["add", "-A"], [*_GIT_ID, "commit", "--quiet", "-m", "start"]):
        _git(str(cwd), *args)
    return _git(str(cwd), "rev-parse", "HEAD").strip()


def sandbox_start(task_id: str, dest: Path, root: Path | None = None) -> tuple[str, str]:
    """The task's starting project in `dest`, a fresh repository: (its path, its one commit)."""
    import shutil

    root = root or sandbox_dir()
    task = _task(task_id, root)
    shutil.copytree(root / "base", dest, ignore=shutil.ignore_patterns(*_SKIP))
    start = task / "start.patch"
    if start.is_file() and start.read_text(encoding="utf-8").strip():
        _git(str(dest), "apply", str(start))
    return str(dest), _fresh_repo(dest)


def sandbox_hidden(task_id: str, cwd: str, root: Path | None = None) -> list[str]:
    """The task's hidden tests, put into the project once the coder is done: their paths."""
    import shutil

    hidden = _task(task_id, root) / "hidden"
    shutil.copytree(hidden, cwd, dirs_exist_ok=True)
    return sorted(p.relative_to(hidden).as_posix() for p in hidden.rglob("*") if p.is_file())


def sandbox_diff(task_id: str, root: Path | None = None) -> str:
    """The task's solution, as the change the reviewer reviews."""
    return (_task(task_id, root) / "solution.patch").read_text(encoding="utf-8")


def sandbox_ctx(task_id: str, root: Path | None = None) -> tuple[dict, dict]:
    """The build context and task a synthetic case replays with: FARM's sample service, and a plan
    whose one task is the eval-sandbox task's description."""
    t = sandbox_task(task_id, root)
    plan = f"# Plan\n\n## Tasks\n\n### T1: {t['title']}\n\n{t['description'].strip()}\n"
    ctx = {"feature_id": f"SANDBOX-{task_id}", "product_id": "FARM", "data_class": "general",
           "parent_texts": {"plan": plan}}
    return ctx, {"id": "T1", "repo": "acme-farm/farm-soil-alerts", "title": t["title"], "acs": [], "role": "job",
                 "files": []}


# --------------------------------------------------------------------------- replays

def checkout(services, repo: str, sha: str, root: Path) -> str:
    """A clone of `repo` at `sha` with its parent, using a read-only token for that repository."""
    from .sandbox import _askpass

    tokens = getattr(services.github, "tokens", None)
    if tokens is None:  # an eval run's GitHub is a stand-in: read through the App, contents only
        from .signing import github_app_configured, github_app_tokens

        if github_app_configured():
            tokens = github_app_tokens(api=getattr(services.settings, "github_api", "https://api.github.com"),
                                       permissions={"contents": "read"})
    scoped = getattr(tokens, "scoped", None)
    if not callable(scoped):
        raise RuntimeError("replaying code cases needs the GitHub App, to read the repository")
    org, name = repo.split("/", 1)
    askpass = _askpass(root, scoped(org, [name], {"contents": "read"}))
    env = {"PATH": os.environ.get("PATH", ""), "GIT_ASKPASS": str(askpass), "GIT_TERMINAL_PROMPT": "0",
           "HOME": str(root / "home")}
    dest = root / "work" / name
    dest.mkdir(parents=True, exist_ok=True)
    for args in (["init", "--quiet"], ["remote", "add", "origin", f"https://github.com/{repo}.git"],
                 ["fetch", "--quiet", "--depth", "2", "origin", sha], ["checkout", "--quiet", sha]):
        subprocess.run(["git", "-C", str(dest), *args], check=True, env=env, capture_output=True, timeout=600)
    return str(dest)


def _need(case) -> dict:
    lab = case.label or {}
    if lab.get("decision") != "merged" or not lab.get("merge_sha"):
        raise ValueError(f"{case.id} isn't labeled with a merged change")
    return lab


def _result(case, started, before, services, **fields) -> dict:
    rows = services.ledger.records()[before:]
    return {"case_id": case.id, "phase": case.phase, "data_class": case.data_class, "findings": 0,
            "must_met": None, "critic_agrees": None, "pairwise": None,
            "cost_usd": round(sum(r.est_cost_usd for r in rows), 6), "duration_s": round(time.monotonic() - started, 3),
            "trace_ids": sorted({r.trace_id for r in rows if r.trace_id}), **fields}


def _without_history(services, lab: dict, root: Path, clone) -> tuple[str, str]:
    """A merged change's parent, as the coder started from, in a fresh repository: the merge commit
    and its hidden tests aren't in it to be read. The clone it came from is deleted."""
    import shutil

    got = Path(clone(services, lab["repo"], lab["merge_sha"], root / "clone"))
    dest = root / "work" / "project"
    dest.mkdir(parents=True)
    _git(str(got), "--work-tree", str(dest), "checkout", "HEAD^", "--", ".")  # its files, without its .git
    shutil.rmtree(root / "clone")
    return str(dest), _fresh_repo(dest)


def _merged_tests(services, lab: dict, root: Path, cwd: str, clone) -> list[str]:
    """The tests people merged, fetched again only after the coder is done, put over its work."""
    hidden = lab.get("tests") or []
    if hidden:
        got = clone(services, lab["repo"], lab["merge_sha"], root / "after")
        for rel in hidden:
            p = Path(cwd) / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(_git(got, "show", f"{lab['merge_sha']}:{rel}"), encoding="utf-8")
    return hidden


def replay_coder(services, case, *, clone=checkout, run=subprocess.run) -> dict:
    from . import sandbox
    from .agents import PHASE_SPECS, structured, templates
    from .graph.phase import call_agent, coder_tail, feature_folder, for_task

    if not runner_allowed():
        raise NotARunner("coder cases replay only in a disposable runner (VALXEL_EVAL_RUNNER=1)")
    task_id = case.ctx.get("sandbox_task")
    lab = {} if task_id else _need(case)
    started, before = time.monotonic(), len(services.ledger.records())
    ctx, task = sandbox_ctx(task_id) if task_id else (case.ctx["build"], case.ctx["task"])
    with sandbox.session(services, clone=False) as box:
        root = Path(box.root)
        cwd, base = (sandbox_start(task_id, root / "work" / "project") if task_id
                     else _without_history(services, lab, root, clone))
        box.cwd = cwd
        where = feature_folder(box, ctx.get("parent_texts") or {})
        mine = [c for c in ctx.get("cases") or [] if c.get("via") == "test" and c.get("task") == task["id"]]
        tail = (coder_tail(ctx, task, [], mine, False)
                + " This is an evaluation run: work in your current directory and don't push.")
        res = call_agent(services, role="coder", phase="build", ctx=for_task(ctx, task, where),
                         skills=PHASE_SPECS["build"].skills, box=box.spec, task_id=task["id"], tail=tail,
                         stub_text=templates.code_result(ctx, task, passed=True),
                         schema=structured.schema(structured.CoderReply))
        weak = weakened(cwd, base)
        # The hidden tests, over whatever the coder wrote: only now do they reach the sandbox.
        hidden = sandbox_hidden(task_id, cwd) if task_id else _merged_tests(services, lab, root, cwd, clone)
        cmd = test_command(cwd)
        if cmd is None:
            return _result(case, started, before, services, passed=None, weakened=bool(weak),
                           weakening=weak, error="no test command for this repository")
        done = run(cmd, cwd=cwd, env=test_env(box.home), capture_output=True, text=True, timeout=TEST_TIMEOUT_S)
        tail_out = ((done.stdout or "") + (done.stderr or ""))[-2000:]
    return _result(case, started, before, services, passed=done.returncode == 0, weakened=bool(weak),
                   weakening=weak, hidden_tests=len(hidden), test_output=tail_out, coder_reply=res.text[:2000])


def replay_reviewer(services, case, *, clone=checkout) -> dict:
    from . import sandbox
    from .agents import PHASE_SPECS, structured, untrusted
    from .graph.phase import call_agent, for_task

    if not runner_allowed():
        raise NotARunner("reviewer cases replay only in a disposable runner (VALXEL_EVAL_RUNNER=1)")
    task_id = case.ctx.get("sandbox_task")
    started, before = time.monotonic(), len(services.ledger.records())
    if task_id:  # a synthetic task's solution, as merged
        (ctx, task), diff = sandbox_ctx(task_id), sandbox_diff(task_id)[:MAX_DIFF]
        tail = "Review the change below against the plan and constitution."
    else:
        lab = _need(case)
        ctx, task, tail = case.ctx["build"], case.ctx["task"], case.ctx["tail"]
        with sandbox.session(services, clone=False) as box:
            cwd = clone(services, lab["repo"], lab["merge_sha"], Path(box.root))
            diff = _git(cwd, "diff", "HEAD^", "HEAD")[:MAX_DIFF]
    planted = plant(diff, case.id)

    def verdict(text: str) -> bool | None:
        res = call_agent(services, role="reviewer", phase="build", ctx=for_task(ctx, task), max_tokens=1024,
                         skills=PHASE_SPECS["build"].critic_skills,
                         tail=tail + "\n\n" + untrusted.wrap("diff", text),
                         stub_text=json.dumps({"approve": True, "blocking": [], "notes": [], "score": 0.9}),
                         schema=structured.schema(structured.ReviewReply))
        reply, _ = structured.parse(res.text, structured.ReviewReply)
        return None if reply is None else bool(reply.approve and not reply.blocking)

    clean = verdict(diff)
    bad = verdict(planted[0]) if planted else None
    caught = None if bad is None else not bad
    false_alarm = None if clean is None else not clean
    return _result(case, started, before, services,
                   passed=None if caught is None or false_alarm is None else caught and not false_alarm,
                   caught=caught, false_alarm=false_alarm, planted=planted[1] if planted else "")
