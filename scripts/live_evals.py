"""Replay the committed inception and triage cases under an sdlc-config candidate and the config in use, and hold the
candidate to config/evals.yaml's bar (.github/workflows/live-evals.yml). Exit 1 below the bar.

The coder's and reviewer's cases need the disposable runner, and the feature cases a deployed release: none run here.
"""

import argparse
import json
from collections import Counter
from pathlib import Path

from valxel_sdlc import evals, release_evals
from valxel_sdlc.config import load_settings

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


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--candidate", required=True, help="The candidate's config directory")
    p.add_argument("--budget", type=float, default=10, help="Dollars each config may spend")
    p.add_argument("--mode", choices=("live", "stub"), default="live")
    p.add_argument("--out", required=True)
    args = p.parse_args()
    settings = load_settings(mode=args.mode, database_url="")
    cases = [c for c in release_evals.corpus(Path(__file__).parents[1]) if c.phase in PHASES]
    ran = {}
    for name, config in (("current", None), ("candidate", args.candidate)):
        ran[name] = evals.run(evals.services_for(settings, config), cases, budget_usd=args.budget)
    verdict = release_evals.judge(ran["current"], ran["candidate"], release_evals.load(settings.config_dir)["bar"])
    if gaps := [g for name, run in ran.items() for g in incomplete(name, run, cases)]:
        verdict |= {"state": "below_bar", "below": gaps + verdict["below"]}
        verdict["markdown"] = release_evals.markdown({"bar": {}, **verdict})
    Path(args.out).write_text(json.dumps({"verdict": verdict, **ran}, indent=2, default=str))
    print(verdict["markdown"])
    return int(verdict["state"] != "passed")


if __name__ == "__main__":
    raise SystemExit(main())
