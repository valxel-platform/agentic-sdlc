# 0020. The Apache License 2.0

Date: 2026-12-25
Status: Accepted
Deciders: Sunil Vallabhaneni

## Context

[ADR 0006](0006-business-source-license.md) put the tool under the Business Source License 1.1, to
keep a larger company or a cloud provider from running it as a hosted service. Since then the tool
has been offered self-hosted only, with no commercial license on sale, and what it needs first is
to be installed, evaluated and trusted.

A source-available license works against that. It is not open source, so every user has to read the
grant, and it fails license policies: the tool's own dependency policy denies `BUSL-1.1`
(`config/dependencies.yaml`). The open source tools it is compared with are permissively licensed.

Every commit so far is Valxel's own: its people, its agents and dependency bots. No outside
contributor holds copyright in the code.

## Decision

License the tool under the Apache License 2.0 (`LICENSE`), from the commit that merges this
decision:

- Anyone may use, change and distribute it in production, at any size, including as a hosted
  service. The size limit, the commercial license and the three-year change date are gone.
- Commits published under the Business Source License keep the terms they were published under.
- The Valxel name and logo stay Valxel's (section 6 of the license).
- Contributions come in under the same license (section 5); there is no contributor agreement.
- Repositories the tool creates for products still don't inherit it (they're the customer's).
- The other `valxel-platform` repositories keep their own licenses; this decision covers this one.

## Alternatives

- Stay on the Business Source License: keeps the protection against a hosted competitor, at the
  cost of adoption.
- AGPL 3.0: open source, and a hosted fork would have to publish its changes, but it is a license
  many companies won't touch (0006).
- MIT, like the templates: as permissive, with no patent grant.

## Consequences

- The tool is open source: it passes license checks and nobody has to read a grant.
- The license no longer stops a hosted competitor, and it earns nothing. Income has to come from
  something else.
- It can't be taken back: code released under Apache 2.0 stays under it for whoever has it.
- Sign-up no longer asks an organization to confirm its size before showing the install guide, and
  the self-hosted plan is for anyone (`billing.py`, `web/src/pages/Start.tsx`).
