"""Evals at release: a release that changes what steers the models replays cases before it's merged,
and its release PR shows the score against the bar and against the release running now.

**Where.** Never in the serving tool, and non-production never calls production:

- **Corpus, in the tools staging plane.** The cases committed in evals/cases (sample products, no
  customer data), replayed by the running and the proposed images through staging's own gateway
  (platform-foundation gitops/apps/release-evals). It runs for a new install too, with no history.
- **Production cases, in production's boundary.** The newest labelled cases in a copy of production's
  database, replayed as steps of the release rehearsal (valxel_sdlc.rehearsal) through the eval
  gateway: a gateway of its own (the chart's gateway.eval) with its own provider account, key and
  daily cap, never the serving one. The cases never leave the copy's pod.

**When.** Each image fingerprints the files config/evals.yaml lists as triggers (the models, the
rubrics, the plugin pin, the skills, the agents' prompt code, the corpus). Equal fingerprints skip the
evals: "nothing that steers the models changed". The config the tool runs ships as its own pinned
image (the chart's configImage), so a config change is a release like any other and reaches here.

**The bar.** `judge` holds the candidate's scores to the bar's floors and, on the cases both images
scored, to the running release (evals.compare: max_drop, max_cost_increase, the zero bars). Below the
bar, the release PR's check fails unless the person merging writes `Eval waiver: <reason>` in the PR's
description: a person decides, and the reason is on the record with the merge.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from . import evals
from .config import config_file

FLOORS = (("pass_rate", "pass rate"), ("must_met_rate", "must-haves met"),
          ("critic_agreement", "critic agrees with people"))


def load(config_dir: str | Path) -> dict:
    """config/evals.yaml: the triggers, the bar and how much a run replays."""
    return yaml.safe_load(config_file(config_dir, "evals.yaml").read_text()) or {}


FEATURES = "features.jsonl"  # driven through the candidate, not replayed (ADR 0018, grader/release.py)


def corpus(root: str | Path, *, driven: bool = False) -> list[evals.EvalCase]:
    """The committed cases (evals/cases/*.jsonl), each a sample product's, reviewed like code: the
    replayable ones, and with `driven` the feature cases the release job drives too."""
    out: list[evals.EvalCase] = []
    for path in sorted((Path(root) / "evals" / "cases").glob("*.jsonl")):
        if path.name != FEATURES or driven:
            out += evals.load_jsonl(path)
    return out


def _on(run: dict, ids: set[str] | None) -> dict:
    rs = [r for r in run.get("results") or [] if ids is None or r["case_id"] in ids]
    return {"results": rs, "summary": evals.summarize(rs)}


def judge(current: dict | None, candidate: dict, bar: dict) -> dict:
    """The candidate's run against the floors (all its cases) and against the running release's run
    (the cases the running image could score: it may not know a newer phase)."""
    cand = _on(candidate, None)
    s = cand["summary"]["all"]
    score = {m: s.get(m) for m, _ in FLOORS} | {"cost_usd": s.get("cost_usd")}
    if not s["cases"]:
        return {"state": "no_cases", "cases": 0, "score": score, "below": [], "markdown": "No cases to replay.\n"}
    below = [f"{what} {s[m]:.0%}, under the bar of {bar[m]:.0%}" for m, what in FLOORS
             if bar.get(m) is not None and s.get(m) is not None and s[m] < bar[m]]
    if s.get("errors"):
        below.append(f"{s['errors']} cases didn't run")
    cmp = None
    if current is not None:
        ids = {r["case_id"] for r in current.get("results") or [] if not r.get("error")}
        cmp = evals.compare(_on(current, ids), _on(candidate, ids), max_drop=float(bar.get("max_drop", 0.05)),
                            max_cost_increase=bar.get("max_cost_increase"))
        below += [r for r in cmp["regressions"] if r not in below]
    out = {"state": "below_bar" if below else "passed", "cases": s["cases"], "score": score, "bar": bar,
           "below": below, "comparison": cmp}
    return out | {"markdown": markdown(out)}


def markdown(v: dict) -> str:
    """The verdict for the release PR's check."""
    head = {"passed": "At or above the bar", "below_bar": "Below the bar"}.get(v["state"], v["state"])
    lines = [f"**Evals: {head}** ({v['cases']} cases)", "", "| | Score | Bar | Running release |",
             "| --- | --- | --- | --- |"]
    base = ((v.get("comparison") or {}).get("metrics") or {}).get("all", {})
    for m, what in FLOORS:
        got, floor, was = v["score"].get(m), (v.get("bar") or {}).get(m), (base.get(m) or {}).get("base")
        lines.append(f"| {what} | {'n/a' if got is None else f'{got:.0%}'} | "
                     f"{'n/a' if floor is None else f'{floor:.0%}'} | {'n/a' if was is None else f'{was:.0%}'} |")
    lines += ["", *[f"- {b}" for b in v["below"]]] if v["below"] else []
    return "\n".join(lines) + "\n"
