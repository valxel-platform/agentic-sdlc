# 0017. Each product agent's eval plan is decided at G4, and its cases are checked against it at G5

Date: 2026-12-14
Status: Accepted
Deciders: Sunil Vallabhaneni

## Context

An agent's behaviour changes with its model, prompt and tools, and the same input can give a
different answer on a second run. `template-agent` already runs eval cases on every PR (recorded)
and after the dev deploy (live), passing when `EVALS_MIN_PASS_RATE` of cases pass. That leaves:

- one pass rate for everything: a leaked identifier counts the same as a weaker answer;
- nobody deciding what an agent must be tested on, or how good is good enough;
- no adversarial cases unless a coder thinks of them;
- nothing at staging, where the release build is judged.

## Decision

Every case has a tier: **must-pass** (safety rules, pass^k: every trial of every case), **quality**
(a task type per acceptance criterion, judged by the lower 95% bound against a threshold and the
last release) or **efficiency** (steps, tokens, cost and latency budgets). A threshold must be
reachable: with every trial passing the lower bound is only n/(n+3.84), so a threshold t needs
k x min_cases of at least t*3.84/(1-t) trials (0.9 takes 35, hence the default of 7 cases at k 5).
G4 refuses a plan that can't reach its own thresholds.

- **G4** proposes each agent's eval plan (`ops/evals.py`) from the HLD's `## Agent tools` line,
  the PRD's criteria and the product's data class: task types and their thresholds, k, budgets, a
  judge's rubric of yes-or-no questions, and red-team entries (each tool the agent proposes gets an
  approval case and an injection case; the data class its leak cases; every agent a cross-tenant
  case). The must-pass rules come from the platform (`platform/evals.yaml`, by data class) and
  can't be removed. People keep, change, remove or add; the approved plan goes to the product's
  governance repo as `runtime/evals.yaml`.
- **Build** tells the coders to copy the plan to `evals/plan.yaml` and draft `evals/cases.jsonl`
  from it, and sends a branch back while a task type lacks its cases or a red-team entry has no
  must-pass case.
- **G5** shows each agent's cases against the plan and how much of `evals/labels.jsonl` people have
  labelled. Labels are people's: the judge's score gates nothing until it agrees with enough of them.
- **Staging** tests the deployed agent itself. The platform's agent type runs the agent's eval
  grader beside it in every environment, from the same image, as its own deployment and service
  account. In dev and staging the grader runs the driver once per release: it seeds the product's
  test tenant per trial, sends each case k times through the agent's API, and approves as a test
  reviewer. The grader hears runs end from the agent's own spans (a second exporter: the plane's
  collector serves every product), reads each run read-only from the agent, grades it, and sends
  its verdict with the release's commit to `/api/signals/agent-evals`. `evals-staging` waits for
  that verdict (`ops/agent_evals.AgentEvalVerdicts`).
- **Production** has the same grader on real runs: the must-pass rules on every run, the judge on
  a sample where the data class allows it, rolling rates. A broken rule or fast drift is a signal
  for the incident flow; a failed grade or a guardrail trip is a case in the product's inbox, which
  pages no one. A person accepts a case (a pull request with a draft case, completed by a person)
  or drops it; an incident the grader raised proposes its rule as a case when it closes. Once a
  month the review raises thresholds production clearly beats (a pull request) and sends misses to
  the inbox.

## Alternatives

- One pass rate per agent, as today: simple, but hides safety failures behind good averages.
- Coders writing the cases with no plan: fast, but nobody decides the bar, and red-team coverage is
  whatever someone remembers.
- Judging must-pass cases with a model: flexible, but safety would rest on a model's judgement.

## Consequences

- Product owners, architects and security approvers decide an agent's bar at G4, like its
  observability plan; the tool drafts so they never start from a blank page.
- `template-agent` must read `evals/plan.yaml`: tiers, k trials, pass^k, confidence bounds,
  budgets and the calibrated judge (its own pull request).
- Each product provides a test tenant, its seeder (non-production only), and IdP clients for the
  driver, the test reviewer and the grader, in its own vault; the tool holds none of them.
- Content never leaves the product: spans and signals carry ids, rules and counts; the grader
  reads runs from the agent inside the product's account.
- A grader that stops is silent, so the platform watches it: the cloud's log alarms on fixed
  markers the grader and the agent log (grader down, silent while the agent runs, signals failing,
  runs it can't read, a backlog), from each agent's `agent-grader-alarms` Resource (platform-resources;
  the tool adds one per agent, like an uptime check). They reach the tool through the plane's alarm
  queue like every other alarm; the tool only listens. The grader's `/metrics` are for dashboards.
- Canary comparison of prompt and model variants stays a follow-up.
