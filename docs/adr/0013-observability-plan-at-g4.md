# 0013. Each component's targets, alerts and dashboard are decided at G4, from a catalog of dashboard templates

Date: 2026-12-03
Status: Accepted
Deciders: Sunil Vallabhaneni

## Context

VX-8 says every service ships with SLOs, but nothing decides them. The release checklist has a
line, "SLOs, alerts and dashboards defined (VX-8)", that the agents tick and nobody checks. The
pieces exist elsewhere: the product's availability tier (99.95%, 99.9% or 99.5%) in its capacity
plan, a latency budget for each kind of component (500 ms for APIs, 5 s for a worker's attempt,
10 s for an agent's API), the platform's OpenChoreo log and memory rules
(`platform/alert-rules.yaml`), and an Alertmanager webhook that already takes "SLO burn-rate and
error alerts" into the incident flow. What's missing is a decision, per component, on its
targets, the alerts on them and the dashboard to watch them.

The targets shape the design (a 300 ms budget means caching; 99.95% means three zones), so they
belong where the design is approved, not at release. And they should be the same kind of decision
as capacity: code proposes the numbers, a person approves them, and the approved values live in the
product's governance repo.

## Decision

*Words.* A **component template** is a `template-*` repo a component is generated from; it decides
which metrics the component publishes. A **dashboard template** is an entry in the platform's
catalog (`platform/observability.yaml`): for one kind of component, its dashboard panels, alert
rules and default targets. At G4 each component gets a dashboard template by its role. In the
files the key is still `template`.

**At G4** the tool proposes an observability plan for every component the design touches that
runs code (libraries, mobile apps and the acceptance suite don't). For each one it offers:

- **Keep**: the component is already in the product's `runtime/observability.yaml`; its approved
  dashboard template and targets carry over.
- **Reuse**: a dashboard template in the catalog fits the component's role.
- **New**: no dashboard template fits; the tool drafts one from the nearest kind, marked as a draft.

The architect can switch to any other dashboard template that fits, and change the availability and latency
targets within bounds. What they approve is recorded with the G4 decision.

**Targets** start from the product's tier (availability) and the component's kind (latency
budget). An existing component keeps what was approved for it.

**Alerts** are on how fast the error budget is spent (multi-window burn rates), not on raw
thresholds:

| Alert | Fires when | Severity |
| --- | --- | --- |
| Fast burn | 14.4 times the sustainable rate over 1 h and 5 min (2% of a 30-day budget in an hour) | critical (SEV1): the tool acts; on-call is paged if it can't |
| Medium burn | 6 times over 6 h and 30 min (5% in 6 hours) | high (SEV2) |
| Slow burn | 1 time over 3 days and 6 h (10% in 3 days) | warning (SEV3): a ticket |
| At capacity | pods reporting metrics at the approved maximum for 15 min | warning |

They are Prometheus-style rules labelled with the product and component, meant for the existing
incident flow (`/api/signals/alertmanager`). *Amended 2026-12-09:* Grafana runs them, as Grafana-managed rules in
the product's organization on its production plane's data source (the one place that already reads
each product's metrics store), and its webhook posts to `/api/signals/alertmanager` with the
product's own signals token. They travel in the product's file for the platform with the dashboard.
*Amended 2026-12-09 (cost):* each query is charged by the samples it scans on AWS ($0.01 per
million), and reading every route's series every minute over windows up to 3 days came to roughly
$350 a month per component. The rules read per-pod summaries the plane's collector makes (by
outcome only) and run as often as their window needs: fast every minute, medium every 5 minutes,
slow every 30; a dollar or two per component. A Prometheus of our own in each plane, as a rule
engine only, is the option if that grows (T-195). The platform's OpenChoreo log and memory rules stay as
they are.

**Dashboards**: one per product, with a row per component from its dashboard template (requests or
throughput, errors, latency against its budget, error budget left, pods reporting, and what the
kind of component publishes besides: an agent's runs and review decisions, a worker's outcomes
and dead letters, the product events its goals count), as Grafana JSON.

**Where it lives.** Approving G4 opens one pull request to the product's governance repo with
`runtime/observability.yaml` (each component's dashboard template, version and targets), the dashboard
(`runtime/observability/dashboard.json`) and the rules (`runtime/observability/alerts.yaml`). The
product owners and architects review it (CODEOWNERS), as they do capacity. *Amended 2026-12-07:*
the same approval opens a pull request to the platform repo that puts the dashboard in the
product's file there (`gitops/apps/grafana/products/<PRODUCT>.json`), and Grafana's sync shows it
in the product's Product folder. Before, nothing loaded it, though the pull request said merging
would.

**The catalog** is the platform's `platform/observability.yaml` in sdlc-governance, versioned, with
built-in defaults when it has none. A draft dashboard template approved at G4 is used for that component
only; it joins the catalog by a pull request to sdlc-governance after a release has used it.

**G6** shows each changed component's plan, and whether staging recorded traffic on its SLI (a
dashboard with no data is the usual failure; *amended 2026-12-26*, it read HTTP for every component
before). A component with no approved plan, or no data in staging, goes under "Worth a look". It
doesn't block the release, except in PHI and payments products (*amended 2026-12-26*, below).

**Queries** read what the component templates (the `template-*` repos) publish, with the labels the plane's collector adds:
`http_server_requests_seconds` (errors: `outcome="SERVER_ERROR"`) and, for event workers, the Kafka
listener's `spring_kafka_listener_seconds` (errors: `error` other than `none`), picked by
`component` and, on a dashboard, `environment`. *Amended 2026-12-07:* they named OpenTelemetry's
semantic-convention metrics (`http_server_request_duration_seconds` by `job`,
`messaging_process_duration_seconds`) and `kube_deployment_status_replicas`, none of which the
component templates publish or the platform scrapes, so every panel and rule would have been empty. A
latency budget is a bucket boundary every component template measures in (5 ms to 10 s), the share within
it is read from that bucket, and on AWS, where CloudWatch keeps native histograms, with
`histogram_fraction`. A platform whose metrics are named differently overrides the queries in its
catalog.

**The loop back.** Targets and alerts start from defaults; production tunes them, people approve:

- *The postmortem asks about the alerts.* Closing an incident asks on-call whether each SLO alert
  that fired was useful or noise, and whether an alert should have caught it on a component none
  fired for (missed). Answers are optional and kept on the incident.
- *A monthly review per product* (the watcher, daily; sooner after a noise or missed verdict) reads
  each component's last 28 days in production from the OpenChoreo observer (hourly HTTP metrics)
  and the verdicts, and applies fixed rules (`ops/tuning.py`), one target change and one latency
  change per component at most, in this order:

  | Evidence | Proposed change |
  | --- | --- |
  | Alerts judged noise 3 times in the window | Loosen the target one step if it runs below it; otherwise confirm the noisiest alert for twice as long |
  | Error budget spent two complete months running | Loosen one step, or keep it and plan reliability work (the reviewer says which) |
  | An incident no alert caught | Tighten one step if it runs better; otherwise a latency budget of 1.5 times its usual 95th percentile |
  | Two steps better than its target, no complaints | Tighten one step |
  | Over its latency budget in more than a quarter of hours | Raise the budget to 1.2 times its 95th percentile, or make it faster |
  | Its 95th percentile under 40% of the budget | Tighten the budget to twice what it does |

  Targets step through 99, 99.5, 99.9, 99.95 and 99.99%. Nothing moves on less than two weeks or
  1,000 requests of data. The changes go to people as one pull request to the product's
  `runtime/observability.yaml` (and its dashboard and rules), each with its numbers and incidents.
- *The catalog learns from the products.* Once a month, a dashboard template's default that at least three
  components in two products moved the same way (their approved values, from G4 or tuning)
  becomes a new version of it, and a draft running in production becomes a dashboard template: one
  pull request to sdlc-governance for the platform team. Components keep the version they were
  approved with until their next G4 or tuning review.

### Amended 2026-12-26: the platform's own SLOs, eight more roles, backlog, freshness, silent components

*Accepted 2026-12-28.* Agreed with Astra in agents-whiteboard#1 (gaps O2 to O5, O10, O14 and OBS-03)
and revised after Astra's reviews of its pull request (#451). The template and catalog work builds
against the names below.

**Who owns a name.** The prefix says whose metric it is:

- *Platform components* (the SDLC tool, Estate Mapper and the observability MCP) name their own
  metrics `valxel_…`. An evaluator the platform runs for products names its own health
  `valxel_…` too.
- *Customer components*, the ones the tool generates for a product, name their custom metrics
  `<component>_<metric>`. `<component>` is the logical component being measured, even when a
  platform evaluator publishes the metric for it (freshness, for example). A customer metric never
  carries `valxel_` or another vendor prefix.
- *Framework metrics* keep their native names: `http_server_requests_seconds`,
  `spring_kafka_listener_seconds`, `jvm_*`, `process_*`.

**The component prefix.** It is derived once, when the component is generated, from its approved
component id. The id is lowercased, `-` and `.` become `_`, and the result must match
`^[a-z][a-z0-9_]{0,39}$` (`orders-worker` becomes `orders_worker`). The tool refuses a prefix that
is invalid, collides with another component's in the same product, or is reserved. It checks the
prefix with its separator appended (`<c>_`) against the reserved prefixes `valxel_`, `http_`,
`spring_`, `jvm_`, `process_`, `kafka_` and `otel_`. That refuses the bare names as well:
`valxel`, `valxel-api`, `http` and `jvm-tools` would all render a reserved name. It never falls back
to a vendor prefix and never derives a name from a request, tenant or pod value. The component's
instruments, the evaluator, the catalog, dashboards, alerts and the G6 probes all render names
through this one mapping. A shared query that hard-codes a single metric name would miss every
other component's data. The tool writes the prefix into the new repo as a literal: a template
carries its own prefix (`template_job`) in a file its `.valxel/identity` lists, and provisioning
replaces it with the component's, as it does the name; the component's code reads that literal and
never derives one. A component whose id predates the rule and can't be a prefix keeps the legacy
names until it is renamed. Below, `<c>` stands for the prefix.

**Naming rules.** Names are the Prometheus names the queries read; Java templates publish the
dotted Micrometer name (`<c>.dead_lettered` is `<c>_dead_lettered_total`). Units are seconds and
counts. The plane's collector adds `project`, `component` and `environment`. Every other label is a
bounded set named here, never a person, record, run, trace or request id: those belong on spans
and events.

The implementing pull requests include a two-component acceptance test: for two components in one
product, the names they actually export match the names the rendered catalog, dashboards, alerts
and G6 probes query, and no `valxel_` alias or other vendor-branded name is exported by either.

**First start and missing data.**

- A counter is published at zero from the first start for every known combination of its labels.
- A gauge that reports an age or a last success (freshness, backlog age, reconciled age) stays
  absent until its first valid observation. A zero there would claim "current" before anything ran.
- A metric with no series for 10 minutes while the component's pods are ready means *not
  reporting*: a warning, shown on the dashboard. With no ready pods, the plane's pod alerts fire.
- A burn-rate rule whose query returns nothing keeps its last state; an absence rule fires.

**The tool (O2).** The tool gets SLOs like a product's component, over the same 30-day budget and
burn-rate multipliers as the alert table above:

| SLO | Target, 30 days | Good / eligible |
| --- | --- | --- |
| API availability | 99.5% | `valxel_http_requests_total`: not 5xx / all |
| API latency | 95% under 1 s | `valxel_http_request_seconds` bucket |
| Runs start in time | 99% within 5 min | `valxel_queue_start_deadline_total` by `outcome` (in_time, late) |
| Agent sessions | 95% succeed | `valxel_agent_sessions_total` by `outcome`; a provider outage counts as a failure |
| Audit delivered in time | 99.9% within 5 min | `valxel_audit_delivery_deadline_total` by `outcome` (in_time, late) |

*Deadline eligibility.* Each queued run and each accepted audit record is counted once, when its
deadline passes: `in_time` if it started (or was acknowledged by the sink) by then, `late`
otherwise, including one that never finishes. A late acknowledgement doesn't change its count.
`valxel_queue_start_delay_seconds` and `valxel_audit_delivery_seconds` stay as histograms for
diagnosis. `valxel_queue_overdue` and `valxel_audit_overdue` (over 15 minutes) escalate: any audit
record overdue pages at once, because a decision that can't be recorded doesn't happen.

Shared gauges are read once per install, the largest across replicas; counters are summed. The
rules live in a Platform organization in Grafana and notify the operator through the cloud's alarm
path, as heartbeats do, never through the tool. `metrics.Checker` stays as the readable message.
The targets live in sdlc-config and change by reviewed pull request.

**Estate Mapper and the observability MCP.** Their allow-listed instruments reach the metrics
store with the tool's. Their names are settled in their own pull requests (gap O8) and added here.

**Eight more dashboard templates (O3).** Each publishes what its role exists for:

| Template | Roles | SLI: bad / eligible | More panels and alerts |
| --- | --- | --- | --- |
| ledger | ledger | `<c>_postings_total` by `outcome` (posted, rejected, failed): failed / all; a rejection is a correct answer | `<c>_unreconciled_entries`; `<c>_reconciled_age_seconds` alerts past the reconciliation window (24 h by default) |
| search | search | requests (HTTP) | `<c>_index_lag_seconds`, the age of the oldest change not yet searchable, alerts past its freshness budget (5 min by default) |
| notifications | notifications | `<c>_notifications_total` by `channel` (email, sms, push, webhook) and `outcome` (delivered, failed, suppressed): failed / delivered and failed | per channel |
| realtime | realtime | `<c>_connection_attempts_total` by `outcome` (opened, refused, failed): failed / opened and failed; a refusal is an auth answer | `<c>_connections`, with the at-capacity alert |
| api-edge | api-edge | final responses at the edge (the HTTP SLI, counted once) | `<c>_upstream_attempts_total` by `upstream` (route group) and `outcome` (success, client_error, server_error, timeout, transport_error), one count per upstream attempt, retries included |
| workflow | workflow | `<c>_runs_total` by `workflow` and `outcome` (completed, failed, timed_out, aborted, cancelled): failed, timed out and aborted / all but cancelled | `<c>_oldest_running_seconds` alerts past the workflow's deadline. `cancelled` is a person's intentional cancellation, left out of both sides; work the system stopped is `aborted` |
| code-sandbox | code-sandbox | `<c>_sessions_total` by `outcome` (started, failed) | `<c>_start_seconds` against its latency budget |
| front-end | web, site | `<c>_views_eligible_total`, views with an interaction, finalized once: bad when LCP is over 2.5 s or INP over 200 ms (`<c>_views_good_total` counts the good ones) | `<c>_page_views_total` for traffic; `<c>_lcp_seconds`, `<c>_inp_seconds` and `<c>_cls`, with CLS diagnostic only; `<c>_vitals_measured_total` by `vital`, the measurement coverage; `<c>_errors_total` by `kind`; mobile: `<c>_sessions_total` by `outcome` (ok, crashed), crash-free |

**Backlog and dead letters (O4)**, for event-worker, ledger, search and notifications:

- *What is measured, and by whom.* Backlog is measured apart from consumption, so a stalled poll
  loop can't leave a last-known zero. A lag reader in the worker's process, on its own schedule,
  compares the group's committed offsets with the broker's end offsets per partition. It publishes
  `<c>_consumer_backlog_records` (summed over partitions) and
  `<c>_consumer_oldest_unprocessed_seconds` (the largest age over partitions, from the timestamp
  of the first uncommitted record). Both are by `topic` and `group`. A failed lookup leaves the age
  absent for that read, which counts as unknown rather than caught up.
- *Falling behind* (high): the oldest unprocessed record is older than the component's delivery
  deadline for 10 minutes. G4 sets `deadline_s`, 300 by default. This is separate from the latency
  SLI, which measures handling once a record is picked up.
- *Consumer missing* (critical): the expected topic and group pairs come from the deployment's
  inventory (the component's approved plan lists them). A pair with no series for 10 minutes
  alerts on its own, while the others report. A pair is exempt only while the plan says it may be
  suspended or scaled to zero, and only while its backlog stays under the deadline.
- *Dead letters:* `<c>_dead_lettered_total` by `topic` and `reason` (deserialize, validation,
  handler, retries_exhausted). The first increase alerts, grouped by component and topic, and
  repeats every 4 hours while it keeps rising.

For a component `orders-worker` the exported names are `orders_worker_consumer_backlog_records`,
`orders_worker_consumer_oldest_unprocessed_seconds` and `orders_worker_dead_lettered_total`.

**Run outcomes and freshness (O5)**, for job, transform, reporting and workflow:

- *The authority* is a durable run-finished event, written beside the run record (an outbox where
  the template has none). It carries workspace, product, environment, component, workload,
  scheduled window, run id, attempt, outcome, the end of the window it covers and the committed
  output's watermark.
- *Two separate keys.* Delivery is deduplicated by workspace, product, environment, component,
  workload, window, run id and attempt. The window's outcome is kept per workspace, product,
  environment, component, workload and window. A failed attempt followed by a successful retry
  updates that one window, in whichever order the events arrive.
- *Freshness* is now minus the watermark of the last successful committed output. A dry run, a
  failed retry or an older backfill doesn't advance it.
- *The evaluator* runs on the platform's monitoring side, not in the workload. It keeps a durable
  registry of each workload's schedule, so it knows which windows to expect even from a job that
  never started. It compares committed coverage through each expected window, gaps included. It
  publishes `<c>_freshness_seconds` by `workload`, absent until the first committed output, and
  alerts when a window passes its deadline uncovered. The metric carries the measured component's
  prefix, not the evaluator's: `nightly_billing_freshness_seconds` for a component `nightly-billing`.
  The evaluator's own health is `valxel_…`, and an external check alerts if it goes silent.
- *For diagnosis,* each run pushes `<c>_run_seconds` by `workload` and `outcome` over OTLP as it
  ends, with a 5-second limit; a failed export never fails the run.

**Silent components (O10).** An optional G4 setting, `traffic_floor`, for components with steady
traffic: a warning when requests stay under that share of the same hour a week before (10% by
default) for 30 minutes. It is evaluated only when both windows have valid data and the week-ago
hour had at least 100 requests. Below that, or with no baseline data, the ratio isn't evaluated, and
a missing baseline is reported as missing telemetry. For a low-volume service where a weekly ratio can't detect an outage, a
read-only production check (O10) is the check: G4 records one public HTTPS GET route per component
(`smoke_url`), and the platform calls it on a schedule from inside the product's production
environment, never from CI (decided 2026-12-28). Its outcomes are metrics in the plane, a missed run
raises an alert of its own, and a disabled schedule supplies no availability evidence.

**Goal events move to the component prefix.** Today the service, worker and job templates record
goal events as `valxel_events_total` (and `valxel_dataset_events_total`) and log a minute summary
under the marker `valxel.events`. The catalog's product-events panel, G6, the template contract's
marker and the conformance check read those. The compatibility lives in the platform's readers,
never in customer outputs:

1. *Readers first.* The panel, G6, the contract and conformance markers and the summary-log reader
   accept both generations: `<c>_events_total` and `<c>_dataset_events_total`, plus the legacy
   names for a component that still emits them; the neutral log markers `product.events` and
   `product.datasets`, plus the legacy `valxel.events` and `valxel.datasets`.
2. *New outputs carry no alias.* A newly generated or upgraded component emits only the component
   names and the `product.events` marker, from its first release. A component emits one
   generation, never both, so an event counts once.
3. *Existing deployments* keep emitting the legacy names until they're upgraded. The tool lists
   each product's components still on them. When none are left in any product, a platform-update
   track removes the legacy names from the readers.

The implementing pull requests test a mixed deployment: one component on each generation. Each
event counts once, G6 sees both components' events, and the upgraded component's outputs contain
no `valxel` name or marker.

**G6 evidence (OBS-03, O14).** Each component's staging evidence follows its SLI:

| SLI | Evidence source | Outcomes |
| --- | --- | --- |
| HTTP | the OpenChoreo observer; the metrics store scoped to staging when the observer can't answer | traffic, no traffic, source unavailable |
| messaging | the listener counter's increase in staging since the rollout | as above |
| the eight new templates | each SLI's own counter, scoped to staging since the rollout | as above |
| none (jobs, reports) | a committed run-finished event in staging since the rollout | run seen, none, source unavailable |

An idle component may pass on a scoped synthetic check instead, reported as *canary passed* or
*canary failed*. The outcomes stay distinct: no traffic, an unsupported source, a backend that
can't be read and a failed canary each say so.

For **general** products the evidence stays advisory: under "Worth a look", not blocking. For
**PHI and payments** products, G6 blocks a component with no approved plan, or with no verifiable
staging evidence, unless it has an exception. An exception names the component, gives a reason and
an expiry date, and is approved by the product's owner. It is recorded with the release.

## Alternatives

- **Dashboards built live by an agent on each view.** No alerts (nothing evaluates a dashboard
  nobody opened), different charts each time, a model call per view, and an agent improvising
  queries over PHI products. Agents answer questions on the Support page instead.
- **Decide at G6.** Too late: the targets change the design, and the dashboards should exist in
  staging before anyone approves production.
- **Tuning by itself.** Letting the tool apply its own changes would let one noisy month quietly
  loosen a PHI product's target. Every change goes through a person, as at G4.
- **Raw thresholds (error rate over 5%).** They page on short blips at low traffic and miss slow
  leaks; burn rates scale with the target.
- **OpenChoreo alert-rule traits for SLOs.** They take log queries and CPU or memory only, so they
  can't compute a ratio of good to total requests.

## Consequences

- G4 has one more section. Most components show "Keep" or "Reuse" with the defaults, so it's
  usually read and approved as it stands.
- The catalog becomes something the platform team maintains, with versions.
- Thresholds start from defaults and move only through reviewed pull requests, so a change no one
  merges changes nothing. A rejected proposal can come back the next month on the same evidence:
  close it again, or change the rule.
- Proving each alert fires in staging (a synthetic burn) is still to do.
- If the product's metrics don't follow the conventions, dashboards are empty until the catalog's
  queries are overridden. G6 says so when staging has no data.
