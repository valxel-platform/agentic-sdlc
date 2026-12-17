---
name: platform
version: 1.9.0
---
# Valxel platform constitution

Applies to every product. Product constitutions may tighten these articles, never loosen them.
Precedence: platform constitution, then product constitution, then ADRs, then PRD and task instructions.

- **VX-1** Humans own intent, architecture and production: G1, G4 and G6 are never automated away. (Human)
- **VX-2** Every artifact has an ID, its parents and the constitution version it was made under. (Policy)
- **VX-3** No agent holds production credentials or promotes to production. (Policy)
- **VX-4** Contracts change before code and stay backward compatible: expand, then contract. (Test)
- **VX-5** Every acceptance criterion maps to at least one automated test. (Policy)
- **VX-6** Reuse before build: check the capability catalog first; a new capability states why. (Rubric)
- **VX-7** PHI and payment data reach only approved model providers, stores and regions. (Policy)
- **VX-8** Every service ships with SLOs, structured logs that carry the trace id, and OpenTelemetry traces that continue the caller's W3C trace context. (Policy)
- **VX-9** User-facing UI meets WCAG 2.1 AA. (Test, Rubric)
- **VX-10** Stay within the per-feature budget; escalate rather than overspend. (Policy)
- **VX-11** Every repository keeps unit-test line coverage at or above 90%, measured on every pull request; a change that drops it below 90% does not merge. (Test)

Agentic features in products (repos with the `agent` and `mcp-server` roles):

- **VX-12** Product agents reach models only through the product's LLM gateway and tools only through MCP servers on an allowlist; they hold no provider keys. (Policy)
- **VX-13** A product agent's changes to records are approved by a person before they happen, unless an ADR names the action as safe to automate; every tool that changes data is annotated, scoped and idempotent. (Policy, Test)
- **VX-14** Product agents ship with evals that gate every pull request and run against the real model after each deployment to dev. (Test)
- **VX-21** A product agent never carries a domain model of its own: no ontology, taxonomy or knowledge graph is written for it. When the product already maintains a domain standard and a service that checks against it, the design names them on the agent's tools line, approved at G4, and every change the agent proposes is checked there first; a change the check finds false is never proposed, and one it can't decide reaches the reviewer as unknown. Each answer records the tool results it came from. (Policy, Test)

Audit:

- **VX-15** Every change to product records, every read of PHI or payment records, and every person's decision on an agent's proposal is published as an audit record to the product's audit topic: who (and on whose behalf), the action, the record ids and the outcome, never field values. In PHI and payments products a request whose audit record can't be published fails, and the design names its audited actions. Audit records are kept append-only and tamper-evident, with a write-once backup, for at least six years. (Policy, Test)

Data and events:

- **VX-16** A request that changes product records publishes one event to the product's Kafka and writes no database; no request writes to both. Event workers apply events to the data stores, once and in order, and every store can be rebuilt by replaying its topics. Services coordinate through events; a central orchestrator needs an ADR. (Policy, Test)

Identity and exposure:

- **VX-17** Every request carries two checked identities: the calling workload (mutual TLS from the mesh) and the person or service it acts for (a token from the product's identity provider, issued for the product). Every endpoint declares the permission it needs and anything undeclared is denied; record access is checked per record. Browsers never hold tokens: they reach a product only through its BFF, the product's only internet-facing component unless an ADR approves another. Tokens are exchanged for the target at trust boundaries and by agents for each tool server; no fixed credentials. (Policy, Test)

Apps on people's devices:

- **VX-18** A mobile app is a public client: it signs people in through the system browser with PKCE, keeps tokens only in the device's secure storage, and reaches its product only through the product's BFF. Every change it makes carries an idempotency key and waits on the device until the product accepts it. Store releases go out in stages and widen only while the release stays healthy. Every app version still supported keeps working: the API stays compatible with the oldest one, which the BFF enforces as the minimum version. On a device, PHI is encrypted at rest, behind the device's lock, kept out of screenshots, notifications and logs, and wiped at sign-out. (Policy, Test)

Cloud services:

- **VX-19** A feature uses a managed service of its installation's cloud only from the platform catalog's managed services (`catalog.yaml`), declared in its design with what it is for, who may read or write it, and why the platform defaults don't serve; G4 approves the services, their access and their cost. Each component reaches only what it declared, through its own identity and never with keys. Resources are created and changed only through OpenChoreo, per environment, in the product's own cloud account or project and allowed regions; production changes follow G6, and deleting or replacing stored data needs a person. (Policy, Test)
- **VX-20** The SDLC tool reaches a customer's cloud only through roles the customer's own account grants it (the stack or Tofu the customer runs), limited to resources tagged for their workspace and removable by the customer at any time; with those roles it may deploy to every environment, production after G6. Its agents keep to VX-3. The platform holds no customer data and no long-lived customer secrets: the tool reads only metadata, tags and costs, never data; platform components in the data plane sign in to the customer's services with their own identity; and database logins, the platform's included, are made without passwords the platform stores, wherever the cloud supports it. (Policy)
