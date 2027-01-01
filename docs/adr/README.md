# Architecture decision records

Why the tool is built the way it is: one decision per file, written when it's made, never edited
afterwards except to say it was replaced (`Status: Superseded by NNNN`). A later decision gets a
new number. Records 0001 to 0004 were written after the fact, from the code and its history; their
dates are when the decision took effect.

| # | Decision | Status |
| --- | --- | --- |
| [0001](0001-record-architecture-decisions.md) | Record architecture decisions | Accepted |
| [0002](0002-langgraph-for-durable-work.md) | Durable work as LangGraph graphs checkpointed in Postgres | Accepted |
| [0003](0003-model-calls-through-a-gateway.md) | Model calls through a gateway: in the process, and the platform's in front of it | Accepted |
| [0004](0004-stub-first.md) | Every integration has an offline stand-in; strict mode refuses them in production | Accepted |
| [0005](0005-one-deployable-with-enforced-seams.md) | One deployable with enforced seams, not separate services yet | Accepted |
| [0006](0006-business-source-license.md) | The Business Source License 1.1 | Superseded by 0020 |
| [0007](0007-deployment-tiers.md) | Three ways to run the tool (laptop, single VM, cluster) from one image and one set of settings | Accepted |
| [0008](0008-threat-model-agent-plane.md) | Threat model for the agent plane | Accepted |
| [0009](0009-agent-harness.md) | The agent harness: Claude Code and Codex for code, measured against LangChain | Accepted |
| [0010](0010-one-cloud-per-installation.md) | One cloud per installation, reached through ports in the core | Accepted |
| [0011](0011-agent-traces-one-langfuse-two-projects.md) | Agent traces: one Langfuse for the tool, with a project for real work and one for tests | Accepted |
| [0012](0012-every-release-rolls-back-one-image.md) | Every release can be rolled back to the image before it: the schema expands, then contracts | Accepted |
| [0013](0013-observability-plan-at-g4.md) | Each component's targets, alerts and dashboard are decided at G4, from a template catalog | Accepted |
| [0014](0014-a-google-service-account-per-workspace.md) | On Google Cloud, the tool reaches each workspace's projects as that workspace's own service account | Accepted |
| [0015](0015-one-policy-decision-point.md) | Configuration-driven authorization for the SDLC tool | Amendment accepted 2026-12-31 |
| [0016](0016-one-install-serves-every-domain.md) | One install serves every domain; a workspace with more than one domain has an estate, and programs across its domains run in the tool | Accepted; replaced in part by 0022 |
| [0017](0017-agent-eval-plans.md) | Each product agent's eval plan is decided at G4, and its cases are checked against it at G5 | Accepted |
| [0018](0018-tool-evals-grader-beside-the-tool.md) | The tool's evals run as a grader beside the tool, the way product agents' do; everything that steers the models lives in sdlc-config | Accepted |
| [0019](0019-domain-knowledge-records-and-selection.md) | Domain knowledge is typed records in Git, selected for each task | Accepted |
| [0020](0020-apache-license.md) | The Apache License 2.0 | Accepted |
| [0021](0021-context-built-from-the-component.md) | An agent's context is built from the component it works on | Accepted |
| [0022](0022-company-workspace-product-domain.md) | A company holds workspaces, a workspace holds products, a product holds domains; programs belong to the company | Accepted |

Write a new one from [the template](template.md): the context (what forces the choice), the
decision, what else was considered, and what follows from it, good and bad. Link it from here.
