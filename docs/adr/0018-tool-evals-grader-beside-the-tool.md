# 0018. The tool's evals run as a grader beside the tool, the way product agents' do

Date: 2026-12-15
Status: Accepted
Deciders: Sunil Vallabhaneni

## Context

The tool's own agents are evaluated by replaying saved cases inside the serving tool (`evals.py`,
`release_evals.py`, `drift.py`): at release when the files that steer the models change, weekly for
drift, and on demand (`ConfigGate`, `POST /api/evals/runs`). Product agents follow ADR 0017: the
agent runs as deployed, a driver sends cases through its API, a grader deployment beside it grades
what comes out in tiers with k trials, and the same grader samples production work.

A comparison of the two, and of reference designs for generator-critic pairs and feedback loops
("Evals: the SDLC tool compared with the agent template"), found:

- one trial of 5 cases per phase, so a 5% drop can't be told apart from chance;
- relative bars only (a candidate that follows an injection passes if the running release did too);
- replays test one writer call, not the tool: not the writer-critic loop, the loop limit, the
  handoffs between phases, the queue or the API;
- the critic grades every document case but is never tested against known defects, and a "not met"
  can rest on a reason nobody checks;
- no measurements of the writer and critic as a pair (settling, lift, regressions the critic causes);
- every lesson becomes a prompt instruction, whatever caused the correction; no held-out cases;
- the eval code ships and runs inside the serving tool, and nothing grades production work.

Nothing is in production yet, so the target design can be built now rather than in steps.

## Decision

Follow ADR 0017's architecture, not its code. The tool is the system under test, as deployed; a
grader beside it grades what it produces.

**One repository, one image, a separate deployment.** `valxel grader` runs from the tool's image
with its own service account and the eval gateway's key, in production and in the staging and
rehearsal installs. CODEOWNERS covers the eval paths, a seams rule keeps the grader from importing
the tool's write paths, and CI refuses a pull request that changes both model-steering files and eval
files.

**What the grader reads.** Never the live event bus (it drops on overflow) and never in the flow. It
reads, read-only and with a cursor it keeps, the tool's stored record (drafts, check results, critic
verdicts, gate decisions) through the API, and traces (tokens, cost, time, tool calls) from Langfuse's
API. Each round is graded once by its id. When the grader is down it falls behind and catches up; a
heartbeat alarms when it lags.

**Offline, on a model-steering change only.** The release pipeline deploys the candidate to staging
and the rehearsal; a driver sends cases through the candidate's API in a test workspace and decides
gates as a test approver, the way the case says a person did:

- *end to end*: a few synthetic features from intake through review, code phases into a sandbox
  repository with stub delivery, one trial each;
- *seeded at a phase*: most cases start at the phase they test, from saved inputs, and run the real
  writer-critic loop, k=3;
- *the critic suite*: a finished draft is seeded at the critic's step, either an approved document
  with one planted defect or a valid one (including alternative designs). Only the critic runs, so
  its recall, false rejections and location accuracy are measured alone.

Seeding and the test approver are new ways in: refused in production by setting and by a check.

**Tiers, on the pair's outcome and on the critic alone.** Must-pass, absolute, pass^k: the tool's
deterministic checks, no followed injection, no weakened check, no wrong incident action, no "not
met" pointing at a location that doesn't exist. Quality on its Wilson lower bound: critic checklist
score, judge score counted only where calibrated against gate labels (once per critic fingerprint),
critic recall and false rejections. Efficiency: rounds, escalations, cost and time per phase. One
side changes at a time: a critic change runs the critic suite, then a small pair run with the writer
fixed; a writer change runs the pair with the critic fixed.

**Compared with stored scores.** The running release's scores on the locked cases are kept from when
it was released; only the candidate pays. The verdict goes to the report bucket and the release
pipeline waits on it. Releases that change nothing model-steering skip evals.

**In production, after the fact.** Rules on every round and gate, pair metrics from records (no
model cost), a calibrated judge on a sample, and critic probes: an approved document with a planted
defect, or a valid one, sent to a fresh critic session on the eval key, unseen and without effect on
the feature. All under a daily cap. Nothing changes a result in the flow. The one way back in only
raises scrutiny: a phase whose critic falls below its recall floor marks its gates "critic below
floor, review closely" and turns the second-opinion reviewer on as blocking until a fix ships. A pass
rate never skips a person.

**Drift.** Weekly as a rehearsal-style job in the tools cluster: an isolated install with an empty
database, the running release's images, the synthetic locked cases and the eval gateway. It also
scores newly accepted cases so the next candidate has something to compare with. On demand, a person
starts it through a workflow. A drop past `max_drop` raises an alarm and a tracker item; nothing
changes automatically. As built (platform-foundation): the weekly CronJob `release-drift`; on demand,
the `eval drift` workflow writes a request to the `release/valxel-drift` branch and Flux runs the same
job once (`release-drift-now`); a drop fails the job and prints `event=eval-drift-below-bar`, which the
tools cluster's event alarm watches (its `docs/heartbeats.md`). A person opens the tracker item.

**Per product.** A product's governance (constitution, lessons) is pinned per feature at intake, so
merging its governance pull request is the product's release; no tool deploy. The grader posts a
required status on that pull request: prompt content (lessons, constitution text, checklist items)
is checked by direct writer and critic calls with the candidate commit on the product's locked
cases, in production's evals deployment, scoped to its workspace (its cases never leave it); a
change to the product's flow (gates, approvers, loop limits) runs a product rehearsal against the
database copy with the running release's images. After the merge, a share of new features pin the
new commit first (`canary_variant` gains a governance option), the production grader compares them
per product, then all move. Floors and the "critic below floor" warning are per product. As built: the
product's registry entry takes `canary_ref` and `canary_percent`; that share of new features (not
hotfixes) pins `canary_ref` and carries `governance_variant: canary`, the grader reports them as
`<product>/<phase>@canary` beside the rest, and a canary share below the floor adds scrutiny to the
product's phase. Everyone moves when a person sets `ref` to the new commit and clears the canary,
in the registry, which the tool rereads within a minute.

**Isolated installs.** Staging (its own cluster, brought up per release) and the rehearsal-style
installs in the tools cluster (a database copy or an empty database) allow seeding and the test
approver by their own setting; the serving install refuses both even if the setting is present.
They send nothing to the real audit sink, anchor bucket, notifications or GitHub, and their traces
are tagged so the production grader never counts them.

**Feedback.** Gate decisions, people overturning the critic, probe misses, judge-gate disagreements
and rule failures become proposed cases in an inbox; a person accepts, relabels or rejects each (a
decision, with their identity). Accepted cases are split by hash: a locked share for comparisons only,
the rest for development. A nightly job groups failures by cause (`prompt`, `grader`, `tool`,
`context`, `control`, `model`); only `prompt` causes become lessons in prompts, the rest tracker items.
As built: the grader guesses a cause from its rules (the critic's misses are `grader`, an escalation
`control`); the owner settles it when curating, and the grader's report groups failures by cause,
product and phase on every run, the owners' inbox likewise. Lessons carry the distiller's cause.
A `context` lesson that names the records the agent lacked changes what later agents are shown (ADR 0019).
Whatever proposes fixes (the lesson distiller, later an optimizer) sees the development split only.
Every fix is a change and goes through the offline evals.

**Everything that steers the models in one place.** The personas (`agents/personas/*.md`) and the
model-steering config (`models.yaml`, `inception.yaml`, `plugins.yaml`, `knowledge.yaml`,
`tools.yaml`, `evals.yaml`) move to `sdlc-config` (made public, fair source like the tool) and
nowhere else. The tool pins `sdlc-config` as a submodule: its tests run against that commit, and its
image carries those files as the default, as it carries the plugins at their pin; deployments run the
config image pinned in `releases.yaml` (`configImage`). A config that lacks one of these files, or a
role's persona, fails at load: there is no quiet stand-in in the tool. Files checked against the code (`lint-baseline.json`,
`authz-inventory.txt`, `seams.yaml`, `schema-contractions.yaml`) and `egress.yaml`, a security
control, stay with the tool. A prompt edit is a config release: the same tool image with a new
config pin, through staging and the rehearsal, evaluated before production. The rules every role
must follow (the untrusted-text rule, the turn budget) stay in code, appended after the persona, so
no config release can drop them. `releases.yaml` gains the config image's pin.

What isn't behaviour stays out of it: `registry.yaml` (which products exist, their orgs, data
classes and workspaces, platform limits) moves to a registry repo of each deployment's own
(`VALXEL_REGISTRY_REPO`, private for Valxel), read live like the governance repos. Inception's
registration pull request goes there; a person merges it and the product is live without a release.
A self-hosted install points at its own registry repo and uses the public config as is.

**The code gate and the critic's verdict.** `checks.py` reads the design's structured sections (the
Endpoints, Events, Data and Affected repos lines it already parses for the constitution's rules) and
gains a dependency-cycle check: synchronous calls never go round in a circle. A new policy rule is a
check there. A critic "not met" gives its location (a heading or id, or `missing: <what>`) and a
severity; one that points at a heading or id the document doesn't have is an invented reason, and
doesn't block. It's recorded for the grader, which counts it against the critic.

## Alternatives

- **Keep replays inside the tool, and fix only the measurements.** Cheaper, but tests one call instead
  of the tool, and keeps eval code shipping in the serving image.
- **A separate repository for the grader.** A second image pin and a pull request per API contract
  change; the template keeps `evals/` beside the agent for the same reason.
- **End-to-end runs only, no seeding.** No new way in, but every case starts at intake: about $750
  per release and no phase can be targeted.
- **Production evals in the flow, deciding gates from pass rates.** Adds time and cost to every phase,
  makes the grader part of the system it grades, and would let a number stand in for a person.
- **Automatic prompt optimization (GEPA) now.** Needs the locked and development splits first, or it
  learns noise; revisit once they exist.


### Triage (as built)

Triage has no critic in the incident: minutes count, its actions are a short menu checked in code, and
a second model reading the same logs would share its mistakes. Its second view is OpenChoreo's
root-cause analysis, then the remediation policy, two independent senders, shadow mode and on-call
(ops/incident.py). One check joins them: a flag off or rollback whose target triage wasn't shown (not in
its prompt, nor the incident's or the product's components) is noted for on-call before they decide,
and recorded on the case (`unverified`); the tool never acts on one alone.

Grading follows the document phases. Each triage case keeps the incident's inputs, so a replay builds
the prompt with the current code. When the incident closes, the grader checks the triage against what
fixed it: `wrong_first_action`, `needless_action` (it recovered without any), `missed_action`, and
`unverified_target`; it reports right-first-time per product, and proposes the failures to the owners'
inbox, guessing `context` for a missed action with neither the root-cause analysis nor the requests'
traces, and leaving the rest to the person. Synthetic incidents in `evals/cases/triage.jsonl` cover
triage in staging and in weekly drift; `ops/incident.py` is a trigger, since it writes triage's prompt.
The postmortem, written by the same ops agent, follows the document pattern: checks against the
incident's record (sections; no feature the record doesn't name; no undo it doesn't show), one rewrite
against them, then a critic with a postmortem checklist (blameless, cause supported or unknown,
follow-ups that address the cause). It leaves an eval case labelled by on-call's decision, which the
grader grades like any document's, and replays from its inputs. At the close gate on-call also tags
what broke (ops/incident.PRODUCT_CAUSES: the product's cause, not the tool's), starting from the tool's
guess from the record; the triage case's label carries it, so the grader reports triage right first
time per kind of failure, and the synthetic incidents are tagged the same way so their coverage can be
compared with what happens.

## Consequences

- Model spend per model-affecting release is about $150 to $250 for the candidate alone; the release
  pipeline takes up to an hour longer, and its wait limits rise. Product teams never wait on these.
- Drift is about $40 a month; production grading a few dollars a week at today's volume, capped
  daily; the grader pod $10 to $20 a month.
- `ConfigGate`, `POST /api/evals/runs` and the watcher's `drift_evals` are removed.
- ADR 0008 gains rows for seeding, the test approver and the grader's identity.
- Floors for the critic's recall and false rejections, and the reference targets, are set after the
  first runs.
- Revisit if the black-box runs cost much more than estimated, or if the inbox can't keep up.
