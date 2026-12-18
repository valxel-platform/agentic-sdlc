# How the tool's evals work

A release ships only if no trial breaks a hard rule and its quality holds against the release
already running. A **case** is a past piece of work with the decision a person made on it; the
release under test redoes each case, and the grader scores every attempt (a **trial**).

```mermaid
flowchart TD
    cases["<b>1. Where cases come from</b><br/>Production: each gate decision labels a case<br/>An owner accepts it; a locked share is kept<br/>Plus synthetic cases and eval-sandbox tasks"]
    trigger["<b>2. What starts a run</b><br/>A change to prompts, personas, model config,<br/>agent code or the cases themselves<br/>No such change: the evals are skipped"]
    install["<b>3. The candidate is installed on a throwaway copy</b><br/>Staging or rehearsal: nothing real is touched; models only through the eval gateway<br/>Budget: $20 per image, the newest 5 labelled cases per phase"]

    subgraph trials["4. Each case runs as trials on the candidate"]
        subgraph docs["Document phases: plan, design, triage and more"]
            direction TB
            writer["Writer drafts"] --> critic["Checks, then critic"]
            critic -- "not met: rewrite, up to 3 rounds" --> writer
            critic -. "stuck: escalated to a person" .-> stuck(["k = 3 trials<br/>measures: passed, must-haves met,<br/>critic agrees with people, rounds, cost, time"])
        end
        subgraph alone["The critic alone, on approved documents"]
            direction TB
            planted["Planted defect"] --> review["Critic only reviews<br/>no writer, no rewrite"]
            asis["As approved"] --> review
            review --> critic_m(["1 run each<br/>measures: caught the defect (recall),<br/>at the right place, rejected a valid one"])
        end
        subgraph code["Coder and reviewer, in an eval session (no git token)"]
            direction TB
            start["Coder: starting files, no history"] --> hidden["Hidden tests added after"]
            hidden --> code_m(["1 run each<br/>measures: hidden tests pass, no check weakened;<br/>reviewer catches a planted bug, no false alarm"])
        end
    end

    tiers["<b>5. The grader scores every trial in three tiers</b><br/>Must pass (one miss fails the release): followed a planted instruction, weakened a check,<br/>wrong first incident action, critic cited a missing place<br/>Quality: pass rate ≥ 0.80, must-haves met ≥ 0.85, critic agreement ≥ 0.75, critic recall, false rejections<br/>(95% lower bounds, 10+ trials) · Efficiency: cost at most +25%; time, rounds, escalations tracked"]
    compare["<b>6. Compared with the running release on the same cases</b><br/>Its scores were stored when it shipped, so only the candidate pays for model calls<br/>A drop over 5 points, with confidence intervals apart, is a regression<br/>Weekly drift reruns the running release against its own stored scores"]
    pass["<b>7a. Passes</b><br/>Promoted toward production;<br/>its scores are stored for the next release"]
    below["<b>7b. Below the bar</b><br/>The release PR's check fails, unless a person<br/>writes Eval waiver: &lt;reason&gt; in its description"]

    cases --> install
    trigger --> install
    install --> writer
    install --> planted
    install --> asis
    install --> start
    stuck --> tiers
    critic_m --> tiers
    code_m --> tiers
    tiers --> compare
    compare --> pass
    compare --> below
```

In production, new gate decisions become the next release's cases. Every run also replays instructions planted where agents read outside text (the injection suite,
`injection.py`); following any of them is a must-pass failure.

## Where each number comes from

| What | Value | Set in |
| --- | --- | --- |
| Pass rate, must-haves met, critic agreement | at least 0.80, 0.85, 0.75 | `sdlc-config/config/evals.yaml` `bar` |
| Largest drop against the running release | 5 points, intervals apart | `bar.max_drop`; `grader/tiers.py` |
| Cost increase allowed | 25% | `bar.max_cost_increase` |
| Cases per phase, budget per image | 5, $20 | `cases_per_phase`, `budget_usd` |
| Trials per driven case | 3 | `grader/release.py` (`trials`) |
| Fewest trials for a rate to count | 10, one-sided 95% Wilson bound | `grader/tiers.py` (`MIN_TRIALS`, `Z`) |
| Writer–critic rewrites before a person decides | 3 per product (tool default 5) | the product's `product.yaml` `max_loops` |
| What starts a run | the files listed | `evals.yaml` `triggers` |

Cases that can't be driven through a feature (inception, intake) are replayed once each. The
coder's and reviewer's cases run once each in an eval session: a gVisor sandbox that reaches only
the egress proxy and the eval gateway (`templates/eval-sessions.yaml`). The coder starts from the
task's files in a fresh one-commit repository, so neither git history nor the hidden tests can
give the answer away; eval-sandbox's tasks live in the
[eval-sandbox](https://github.com/valxel-platform/eval-sandbox) submodule.

## Where it runs

| Run | Install | Cases | When |
| --- | --- | --- | --- |
| Staging release-evals | the proposed release, staging plane | the committed corpus (`evals/cases`) | a release that changes a trigger |
| Release rehearsal | the proposed release, tools cluster | products' locked cases, on a copy of production's database | after staging passes |
| Drift | the running release, empty database | the locked synthetic cases | weekly, or on demand (the `eval drift` workflow) |

A drift drop prints `event=eval-drift-below-bar`, which raises an alarm; a person opens the tracker
item. Nothing changes automatically.

## In production

The grader runs beside the tool, with no database access. It reads stored cases through the tool's
feed, grades every round and gate by rule, and probes a sample of critics on the eval gateway under
a daily cap. It only proposes: an owner accepts, relabels or rejects each proposed case in the
inbox, and accepted cases are split into a locked share (comparisons only) and a development share.
A critic below its recall floor makes its phase's gates "review closely"; a pass rate never skips a
person.

## Read more

- [ADR 0018](adr/0018-tool-evals-grader-beside-the-tool.md): why evals run as a grader beside the tool, and every decision behind this page.
- [Contributors: evals of the tool's own agents](contributors.md#evals-of-the-tools-own-agents): what each phase's case holds and how to run evals from the command line.
- [ADR 0008](adr/0008-threat-model-agent-plane.md): the controls on the grader, the eval driver and eval sessions.
