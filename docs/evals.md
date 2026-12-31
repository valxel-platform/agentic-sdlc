# How the tool's evals work

A release ships only if no trial breaks a hard rule and its quality holds against the release
already running. A **case** is a past piece of work with the decision a person made on it; the
release under test redoes each case, and the grader scores every attempt (a **trial**).

![How a release is eval-tested: where cases come from, what starts a run, the three kinds of trial, the grader's three tiers, the comparison and the verdict](assets/evals-flow.svg)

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

![Where the tool's evals run: three release jobs and a planned end-to-end run before release, and the grader beside the tool in production](assets/evals-where-they-run.svg)

| Run | Install | Cases | When |
| --- | --- | --- | --- |
| Staging release-evals | the proposed release, staging plane | the committed corpus (`evals/cases`) | a release that changes a trigger |
| Release rehearsal | the proposed release, tools cluster | products' locked cases, on a copy of production's database | after staging passes |
| Live evals | `main` on a GitHub runner, no install | the committed inception and triage cases, or intake matching | by hand, before promoting an `sdlc-config` commit, until the staging plane exists |
| Drift | the running release, empty database | the locked synthetic cases | weekly, or on demand (the `eval drift` workflow) |

A drift drop prints `event=eval-drift-below-bar`, which raises an alarm; a person opens the tracker
item. Nothing changes automatically.

### Live evals: real models without a staging install

The `live-evals` workflow (Actions, **Run workflow**, on `main`) replays the committed inception and triage cases under
an `sdlc-config` commit and under the config in use, and holds the commit to the bar. With the `intake` suite it runs
the eleven requests that test matching by meaning. It can't run the coder's and reviewer's cases, which need an eval
session, or the feature cases, which need a deployed release.

To set it up, once:

1. **GitHub**, this repository's settings, Environments: create `live-evals`, with a required reviewer and only the
   `main` branch allowed.
2. **Claude Console**, Workload identity: add a rule to the GitHub Actions issuer, for a service account in a workspace
   with a spend limit. The audience is `https://api.anthropic.com`, and the subject, exactly,
   `repo:<owner>@<owner id>/agentic-sdlc@<repository id>:environment:live-evals` (GitHub adds the numeric IDs for
   repositories created since 15 July 2026). Also match the claims `repository_id`, `repository_owner_id`,
   `environment` = `live-evals`, `event_name` = `workflow_dispatch`, `ref` = `refs/heads/main` and `workflow_ref` =
   `<owner>/agentic-sdlc/.github/workflows/live-evals.yml@refs/heads/main`, so no other workflow qualifies.
3. **GitHub**, the environment's variables: `ANTHROPIC_FEDERATION_RULE_ID` is the new rule. `ANTHROPIC_ORGANIZATION_ID`,
   `ANTHROPIC_SERVICE_ACCOUNT_ID` and `ANTHROPIC_WORKSPACE_ID` are needed only where the independent review's don't fit.

4. Run the `sign-in` suite once: one small call that shows the rule matches.

A run names the whole `sdlc-config` commit, which the reviewer sees before agreeing, and keeps the commits it compared
with its result. It fails unless both configs finish every case. It isn't enough to promote a change to the discovery
persona: no committed case here runs it.

## In production

The grader runs beside the tool, with no database access. It reads stored cases through the tool's
feed, grades every round and gate by rule, and probes a sample of critics on the eval gateway under
a daily cap. It only proposes: an owner accepts, relabels or rejects each proposed case in the
inbox, and accepted cases are split into a locked share (comparisons only) and a development share.
A critic below its recall floor makes its phase's gates "review closely"; a pass rate never skips a
person.

## Products' agents

Agents built from the agent template are graded the same way, on the deployed agent. Their evals use stand-in tools in CI, and reach the real MCP servers only in staging and production; the MCP servers themselves are covered by their own tests.

![The agent template's evals: the driver and grader in the product plane, the verdict and counts sent to the tool, a person adding cases](assets/evals-agent-template.svg)

## Read more

- [ADR 0018](adr/0018-tool-evals-grader-beside-the-tool.md): why evals run as a grader beside the tool, and every decision behind this page.
- [Contributors: evals of the tool's own agents](contributors.md#evals-of-the-tools-own-agents): what each phase's case holds and how to run evals from the command line.
- [ADR 0008](adr/0008-threat-model-agent-plane.md): the controls on the grader, the eval driver and eval sessions.
