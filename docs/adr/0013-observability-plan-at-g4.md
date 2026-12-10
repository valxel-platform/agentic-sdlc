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

**G6** shows each changed component's plan, and whether staging recorded HTTP traffic for it
through the OpenChoreo observer (a dashboard with no data is the usual failure). A component with
no approved plan, or no data in staging, goes under "Worth a look". It doesn't block the release.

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
