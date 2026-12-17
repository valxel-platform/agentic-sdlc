#!/usr/bin/env python3
"""What steers the agents and what grades them change apart (ADR 0018).

A pull request that changes what the agents do (a file the release evals fingerprint: the pinned
sdlc-config, the agents' and phases' code, the plugins) and also what grades them (the eval code and
its cases) could move the bar with the work it's measured against. So one pull request changes one
side; a change that must touch both (a refactor of both, a move) says why in its description, where
the person merging sees it:

  `Eval split: waived, <why, at least 20 characters>`

    python scripts/eval_split_check.py --base <sha> [--body-file FILE]
"""

from __future__ import annotations

import argparse
import fnmatch
import os
import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from threat_model_check import ROOT, changed_files

# What only grades: the eval code beside the tool and its cases. (evaluators/ also runs in the flow,
# as the code gate before the critic, so it steers.)
GRADES = ("src/valxel_sdlc/evals.py", "src/valxel_sdlc/release_evals.py", "src/valxel_sdlc/drift.py",
          "src/valxel_sdlc/code_evals.py", "src/valxel_sdlc/eval_case.py", "src/valxel_sdlc/code_eval_runner.py",
          "src/valxel_sdlc/grader/*", "evals/*")
WAIVER = re.compile(r"^\s*Eval split:\s*waived,\s*(?P<why>.{20,})$", re.I | re.M)
WHERE = {"package": "src/valxel_sdlc/", "plugins": "plugins/", "config": "sdlc-config/config/"}


def steering_patterns(root: Path = ROOT) -> list[str]:
    """The release evals' triggers (sdlc-config's evals.yaml) as repo paths, plus the config's pin."""
    evals = yaml.safe_load((root / "sdlc-config" / "config" / "evals.yaml").read_text()) or {}
    out = ["sdlc-config"]  # the submodule's pin moving is the config changing
    for t in evals.get("triggers") or []:
        kind, _, pattern = t.partition(":")
        if kind in WHERE:
            out.append(WHERE[kind] + pattern.replace("**/", "*"))
    return out


def sides(files: list[str], steering: list[str]) -> tuple[list[str], list[str]]:
    def hit(f: str, pats) -> bool:
        return any(fnmatch.fnmatch(f, p) for p in pats)

    grades = [f for f in files if hit(f, GRADES)]
    steers = [f for f in files if hit(f, steering) and f not in grades]
    return steers, grades


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--base", required=True, help="the pull request's base commit")
    ap.add_argument("--body-file", help="the pull request's description (else $PR_BODY)")
    args = ap.parse_args(argv)
    body = Path(args.body_file).read_text() if args.body_file else os.environ.get("PR_BODY", "")
    steers, grades = sides(changed_files(args.base), steering_patterns())
    if not (steers and grades):
        print("eval split: this change touches one side at most")
        return 0
    m = WAIVER.search(body or "")
    if m:
        print(f"eval split: both sides change, and the description says: {m.group('why').strip()}")
        return 0
    print("eval split: this change moves both what steers the agents and what grades them:", file=sys.stderr)
    for f in steers[:10]:
        print(f"  steers  {f}", file=sys.stderr)
    for f in grades[:10]:
        print(f"  grades  {f}", file=sys.stderr)
    print("Split it into two pull requests, or put `Eval split: waived, <why>` in the description.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
