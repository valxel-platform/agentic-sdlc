<p align="center"><img src="docs/brand/valxel-agentic-sdlc.jpg" alt="Valxel Agentic SDLC" width="520"></p>

# Valxel Agentic SDLC

[![License: BSL 1.1](https://img.shields.io/badge/license-BSL%201.1-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)

**Own your SDLC platform. Don't rent it from your vendor.**

Coding assistants make individual developers faster inside the same process. Valxel rebuilds the
process: agents take a feature from idea to production, and people decide at six gates. The
review bottleneck, the approval queue, the audit trail a regulator asks for — those are the
platform's job, not a senior engineer's evenings.

Built for founders and engineering teams who want the governed loop without enterprise
procurement: **free to self-host in production for individuals and for organizations under
250 people and US$10M revenue** (see [License](#license)). Larger organizations run the same
features under a commercial license; there is no separate enterprise edition.

Valxel Agentic SDLC is an agentic software development lifecycle built on LangGraph. Agents built from
the Product, Design and Engineering plugin skills take a feature from idea to production. Humans
decide at six gates, and an escalation path takes over a phase when agents are stuck.

The **whole pipeline runs end to end**: all eight phases, all six gates, evaluator loops,
escalations, the model gateway, the usage ledger and product constitutions. Every integration
(models, GitHub, OpenChoreo, feature flags, work tracking, paging, AWS, Azure and Google Cloud)
sits behind an interface, and which system it reaches is configuration: point it at the real
service, or run the same pipeline offline and deterministically for evaluation and tests (see
[Modes](docs/operators.md#modes) and [Connecting the integrations](docs/operators.md#connecting-the-integrations)).

## Quick start

### See it run first (offline demo, no keys)

```bash
docker compose up --build
open http://localhost:8080             # web interface
open http://localhost:8080/docs        # interactive API
```

Compose starts with development sign-in (`VALXEL_AUTH=dev`): type any GitHub login and tick the
teams to act as, for example `acme-clinic/product-owners`. Use GitHub sign-in for anything shared
(see [Web interface](docs/operators.md#web-interface)). The compose file is the offline demo:
canned agents, nothing leaves the machine.

Or run one feature through every phase from the CLI, auto-approving gates:

```bash
pip install -e ".[dev]"
valxel demo --product CLN --fault spec=1 --revise
```

`--fault spec=1` makes the first PRD defective, so the evaluator loop fixes it, and `--revise`
sends the design back once at G3.

### The whole thing on a laptop (live models, real GitHub, products on local Docker)

```bash
printf '%s\n%s\n' "$ANTHROPIC_KEY" "$GITHUB_TOKEN" | valxel dev init --anthropic-key-stdin --github-token-stdin
valxel dev doctor && valxel dev up
```

The model key stays in the LLM gateway; products are built and deployed on this machine's Docker
(ADR 0007, [the laptop guide](src/valxel_sdlc/laptop/bundle/README.md)).

### Without Docker

```bash
pip install -e ".[dev]"
pytest -n auto                           # on every CPU; set VALXEL_TEST_DATABASE_URL for the Postgres tests
                                         # (each worker makes its own database beside that one)

(cd web && npm ci && npm run build)      # build the web interface into web/dist
VALXEL_AUTH=dev VALXEL_SESSION_SECRET=$(openssl rand -hex 32) \
  uvicorn --factory valxel_sdlc.api.app:create_app --port 8080 --reload
```

For frontend work, run the API as above and `cd web && npm run dev`. Vite serves the app on
port 5173 and proxies `/api` to port 8080. To fill a fresh offline-mode server with features at different stages, run
`python web/scripts/seed.py` (it signs in as `demo` through development sign-in).

## How it's built

**[Architecture](docs/architecture.md)**: how the parts fit together, how a feature and an
incident move through the tool, and the design rules.

<p align="center"><a href="docs/architecture.md#how-its-stacked"><img src="docs/architecture/capability-layers.png" alt="Valxel's capabilities in three stacked layers: the root (front doors and wiring), four seams (intake, delivery, roadmap, ops) and the shared core. Each layer builds only on the layers below it." width="820"></a></p>

How it's stacked: the root wires the four seams, the seams do the product work, and the core
supplies what they share. [The same layers in detail](docs/architecture/capability-layers-detailed.png).

**[Module map](https://valxel-platform.github.io/agentic-sdlc/module-map.html)**: every module of the tool, the capability and layer it belongs to, and
what it imports and what imports it. Pick a capability to see the capabilities it uses and the ones that use it,
down to the module pairs; pick a module for its own links. Generated from the code by
`scripts/module_map.py`.

<p align="center"><a href="https://valxel-platform.github.io/agentic-sdlc/module-map.html"><img src="docs/architecture/module-map.png" alt="The module map: capability cards in the root, seam and core layers, with the links from Pipeline and gates drawn to the capabilities it uses and the ones that use it, and a side panel listing the module pairs behind each link." width="820"></a></p>

```
discovery ─G1─ spec ─G2─┬─ design ───────G3─┬─ join ─ provision new repos ─ plan ─ build ─ CI ─[G5 if high risk]─ merge train
                        └─ architecture ─G4─┘    ─ build, deploy dev and staging ─ release ─G6─ production ─ operate
any phase ── 3 failed evaluator loops or budget spent ──> escalation (human takeover)
```

Why it's built this way: [architecture decision records](docs/adr/README.md). Its parts (intake, the
roadmap, delivery, operations) are seams in one codebase, kept apart by `config/seams.yaml` and
`tests/test_seams.py` (ADR 0005).

## What you can check

Claims here are meant to be verified in the code, not taken on faith:

- **Gates are code, not prompts.** The six human gates are enforced server-side; an agent
  cannot approve its own work. See the gate and confidence logic under `src/valxel_sdlc/`.
- **Audit trail.** Gate decisions are recorded in a hash-chained log, so the record of who
  approved what, and on what evidence, is tamper-evident.
- **Evals with zero bars.** The tool's own agents are evaluated against fixed bars in
  `evals/`; [docs/evals.md](docs/evals.md) shows how a release is tested, and [docs/contributors.md](docs/contributors.md) explains the harness and the pilot
  that measures human effort per feature.
- **Offline determinism.** The same pipeline runs offline with canned agents, so behavior
  is testable without model keys: `valxel demo` above, and the test suite (`pytest -n auto`).

## Where to read next

| You are | Read |
|---|---|
| Running the tool: installing it, sign-in, workspaces, security, models | [docs/operators.md](docs/operators.md) |
| A product team delivering with it: governance, inception, roadmap, delivery, operations, cost | [docs/product-teams.md](docs/product-teams.md) |
| Changing the tool itself: agents, evals, the pilot, how the code is laid out | [docs/contributors.md](docs/contributors.md) |
| Anyone: how the tool's own agents are eval-tested before a release and graded in production | [docs/evals.md](docs/evals.md) |
| Anyone: how the parts fit together | [docs/architecture.md](docs/architecture.md), [ADRs](docs/adr/README.md) |
| Setting up where it runs: production, staging and local, and how changes move | [docs/environments](docs/environments/README.md) |
| Watching it run: agents' traces, products' metrics and logs, MLflow | platform-foundation: [agent observability](https://github.com/valxel-platform/platform-foundation/blob/main/docs/agent-observability.md), [products' telemetry](https://github.com/valxel-platform/platform-foundation/blob/main/docs/product-telemetry.md), [Grafana](https://github.com/valxel-platform/platform-foundation/blob/main/docs/grafana.md), [MLflow](https://github.com/valxel-platform/platform-foundation/blob/main/docs/mlflow.md) |
| On call | [docs/runbooks](docs/runbooks) |

## Contributing

Issues and pull requests are welcome. Start with [CONTRIBUTING.md](CONTRIBUTING.md) and the
[good first issues](https://github.com/valxel-platform/agentic-sdlc/labels/good%20first%20issue).

## License

Valxel SDLC is source-available under the [Business Source License 1.1](LICENSE). Each release
becomes open source under the Apache License 2.0 three years after it is published. See
[NOTICE](NOTICE).

**Free to use in production** for individuals; for organizations with fewer than 250 people
(employees and contractors, affiliates included) and under US$10M annual revenue; and for
schools and nonprofits. Anyone may read, change and test the code, at any size. The one use the
license never grants for free is offering Valxel to others as a hosted or managed service.
Building your own software with it, including software for clients, is not that.

**Larger organizations** need a commercial license for production use. It gives the same
features at a published yearly price; there is no separate enterprise edition. Pricing and how to
buy are coming soon; until then, open an issue to ask.

Versions up to and including 0.1.0 (commit `dd8b60f` and earlier) were published under the
Apache License 2.0 and remain under it.

The method, templates and platform files in the other `valxel-platform` repositories are MIT
licensed. Contributions are accepted under each repository's license. No license gives rights to
the Valxel name or logo.
