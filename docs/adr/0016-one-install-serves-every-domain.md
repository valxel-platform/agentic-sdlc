# 0016. One install serves every domain, and programs run in it as portfolio initiatives

Date: 2026-12-11
Status: Accepted. If [0022](0022-company-workspace-product-domain.md) (proposed) is accepted, it replaces the
parts that make a domain a product and an estate a workspace's
Deciders: Sunil Vallabhaneni

## Context

The brownfield target state splits an estate into business domains, each with its own
organization, governance repo, approvers and a domain agent that owns the domain over time. A
cross-domain request becomes a program that a program orchestrator plans and sequences, with
domains delivering their share and a release train shipping the result.

That leaves two questions open: how many installs of the tool an estate runs, and where the
program orchestrator runs.

One install per domain gives each domain physical isolation: its own cloud account, upgrade
schedule, failures and data residency. But every install repeats a fixed cost (a highly available
Postgres, replicas, the provisioning worker, tracing and monitoring) and an upgrade, and versions
drift apart between installs, so the protocol between them must stay compatible across versions.
Cross-domain orchestration would need a separate service and a versioned A2A protocol from the
first program. Model tokens and CI minutes follow the work, so they cost the same either way.

The tool already isolates tenants inside one install: workspaces, Postgres row-level security
(`tenancy.py`), a cloud service account per workspace (ADR 0014) and approvers per product. It
already runs stateless replicas with a lock per thread. The roadmap already orchestrates across a
product's lanes (initiatives at G0, launch groups and release trains at G6), and its record keeps
a reserved `scope` field so a portfolio level can sit above products without a rewrite. What one
install concentrates is uptime: one database holds every domain's running state, and one tool
release reaches every domain.

## Decision

- **One install per estate.** A domain is a product in that install: a governance repo, a
  registry entry, approvers and a workspace. A domain agent is the role the tool plays for that
  domain, loaded per task with its governance. It is not a process or a deployment.
- **A second install only at an isolation boundary,** never per domain: another cloud (ADR 0010),
  a regulated data or residency zone, a separate business unit or legal entity, or a domain whose
  load or release cadence harms the others.
- **A workspace with more than one domain has an estate**: an `estate-governance` repo with
  `estate.yaml` (its architects), the domain map (`domains/<id>.yaml`, L0 domains included) and
  program records (`programs/<id>.md`), named by the registry's `workspaces:` entry. A workspace
  with one domain needs none. The domain map is the source of the domain list: each registry line
  in an estate's workspace names its map entry (`domain:`), and a daily check (`valxel estate
  check`, the watcher's `check_estates`) reports where they disagree, including a domain raised
  above L0 that isn't set up yet. The tool creates an estate, through the provisioning worker,
  against a person's approval: an inception's product gate for a workspace's second product (the
  inception names the estate's org), or a mapping's domain map gate. `valxel estate create` stays
  as the operators' fallback.
- **Estate Mapper is its own service, driven by the tool** (`roadmap/estate_mapping.py`, ids
  `ESTATE-MAP-<n>`; `integrations/estate_mapper.py`). A workspace admin starts a mapping; its
  Architecture group approves the exact repos; the tool mints a read-only token per org for those
  repos and starts the Estate Mapper job; Estate Mapper reads and returns drafts (domains, catalogs,
  `record_supports`); the Architecture group approves the domain map; the tool writes it. More than
  one domain makes the estate. Every domain starts at L0 and is raised by its owner. Estate Mapper keeps a
  store per workspace and writes nothing to GitHub. A program can take its steps from Estate Mapper's
  draft plan for a domain.
- **Programs run in the tool** as portfolio-scope initiatives in the roadmap seam
  (`roadmap/programs.py`, thread ids `ESTATE-PRG-<n>`). The estate's architects approve a program
  at G1-P. Its steps come from plain domain changes and contract changes, ordered into waves:
  additive changes ship before their consumers use them; breaking ones expand, migrate, then
  contract (`roadmap/sequence.py`). Each domain accepts or declines its share, a child initiative
  in its own roadmap naming the program, at its own G0; a decline goes back to the architects. A
  wave ships together: each child's release waits at its gate for the program's portfolio release
  gate (every touched product's G6 approvers), and a release that stops rolls the wave back in
  every domain.
- **Programs reach domains only through records:** capabilities over MCP, change requests into
  intake, and status events. `config/seams.yaml` and `tests/test_seams.py` enforce this, so a domain
  can move to another install without the program code changing.
- **Harden the single install:**
  - managed multi-AZ Postgres with point-in-time restore, and a rehearsed restore;
  - LangGraph checkpoints archived, and the capability catalog's Postgres copy rebuildable from
    the domains' governance repos;
  - staged upgrades with one-image rollback (ADR 0012);
  - a model budget and a concurrency cap per domain in the gateway;
  - a load test at the pilot's domain count before the target state's Stage 4.
- **No contract store yet.** Wave order is what keeps consumers safe; where a store is connected
  (`services.contracts.check_step`), a wave's contract steps are checked before it's asked for.

## Alternatives

- **An install per domain (or per few domains), plus an orchestration service.** Physical
  isolation for every domain, at a fixed cost and an upgrade per install, with an A2A protocol and
  a distributed orchestrator needed before the first program. Kept as the exception above, at
  isolation boundaries.
- **The orchestrator as its own service in front of one install.** It would need its own copy of,
  or an API into, products, governance, gates, flags, the change log and releases. None of ADR
  0005's reasons to split a seam apply: it has no separate scaling need, location, team or fault
  domain.

## Consequences

- An idle domain costs nothing. Adding a domain is data, not infrastructure.
- One upgrade, one migration and one set of integration credentials per estate.
- One database outage or bad release affects every domain at once. The hardening above is what
  makes that acceptable, and it has to be kept up: the restore rehearsed, budgets set per domain.
- Cross-install programs need A2A and a thin orchestrator when the first estate has a second
  install. The seam rule keeps that a move, not a rewrite.
- Revisit if the load test shows one install can't carry the pilot's domains, or if most estates
  turn out to need a second install.
