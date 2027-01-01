"""Replay the committed inception and triage cases under an sdlc-config candidate and the config in use, and hold the
candidate to config/evals.yaml's bar (.github/workflows/live-evals.yml). Exit 1 below the bar.

The coder's and reviewer's cases need the disposable runner, and the feature cases a deployed release: none run here.
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

from valxel_sdlc import evals, release_evals
from valxel_sdlc.config import default_config_dir, load_settings

PHASES = ("inception_brief", "triage")


def incomplete(name: str, run: dict, cases: list) -> list[str]:
    """Why this run can't be compared: both configs have to finish every case, once. A release's evals allow for an
    older image that doesn't know a newer case; here both run the same code and the same cases."""
    done = Counter(r["case_id"] for r in run["results"] if not r.get("error"))
    wrong = [c.id for c in cases if done[c.id] != 1] + sorted(done.keys() - {c.id for c in cases})
    out = [f"the {name} config didn't finish {len(wrong)} of {len(cases)} cases: {', '.join(wrong)}"] if wrong else []
    if gone := set(PHASES) - {c.phase for c in cases}:
        out.append(f"no committed cases for {', '.join(sorted(gone))}")
    return out


def committed() -> list:
    return [c for c in release_evals.corpus(Path(__file__).parents[1]) if c.phase in PHASES]


def replay(config: Path, mode: str, budget: float) -> dict:
    """One config's run, in a process of its own: the agents' instructions are read from VALXEL_CONFIG_DIR and kept."""
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "run.json"
        cmd = [sys.executable, __file__, "--one", "--mode", mode, "--budget", str(budget), "--out", str(out)]
        subprocess.run(cmd,  # noqa: S603 - this script, with no shell
                       env={**os.environ, "VALXEL_CONFIG_DIR": str(config.resolve(strict=True))}, check=True)
        return json.loads(out.read_text())


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--candidate", type=Path, help="The candidate's config directory")
    p.add_argument("--one", action="store_true", help="Only run the cases under VALXEL_CONFIG_DIR, and judge nothing")
    p.add_argument("--budget", type=float, default=10, help="Dollars each config may spend")
    p.add_argument("--mode", choices=("live", "stub"), default="live")
    p.add_argument("--out", required=True)
    args = p.parse_args()
    if bool(args.candidate) == args.one:
        p.error("give --candidate, or --one")
    cases = committed()
    if args.one:
        services = evals.services_for(load_settings(mode=args.mode, database_url=""))
        Path(args.out).write_text(json.dumps(evals.run(services, cases, budget_usd=args.budget), default=str))
        return 0
    current = default_config_dir()
    ran = {name: replay(config, args.mode, args.budget)
           for name, config in (("current", current), ("candidate", args.candidate))}
    verdict = release_evals.judge(ran["current"], ran["candidate"], release_evals.load(current)["bar"])
    if gaps := [g for name, run in ran.items() for g in incomplete(name, run, cases)]:
        verdict |= {"state": "below_bar", "below": gaps + verdict["below"]}
        verdict["markdown"] = release_evals.markdown({"bar": {}, **verdict})
    Path(args.out).write_text(json.dumps({"verdict": verdict, **ran}, indent=2, default=str))
    print(verdict["markdown"])
    return int(verdict["state"] != "passed")


if __name__ == "__main__":
    raise SystemExit(main())
