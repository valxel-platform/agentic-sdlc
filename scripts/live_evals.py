"""Replay the committed inception and triage cases under an sdlc-config candidate and the config in use, and hold the
candidate to config/evals.yaml's bar (.github/workflows/live-evals.yml). Exit 1 below the bar.

The coder's and reviewer's cases need the disposable runner, and the feature cases a deployed release: none run here.
"""

import argparse
import json
from pathlib import Path

from valxel_sdlc import evals, release_evals
from valxel_sdlc.config import load_settings

PHASES = ("inception_brief", "triage")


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
    if missing := len(cases) - len(ran["candidate"]["results"]):
        verdict["state"] = "below_bar"
        verdict["markdown"] += f"\n- {missing} cases weren't run: the budget was spent\n"
    Path(args.out).write_text(json.dumps({"verdict": verdict, **ran}, indent=2, default=str))
    print(verdict["markdown"])
    return int(verdict["state"] != "passed")


if __name__ == "__main__":
    raise SystemExit(main())
