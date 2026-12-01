# Working on agentic-sdlc

Read by every Claude Code session that works on this repository: on a laptop, in Claude Code on the
desktop, in CI, and the tool's own sessions. Products built with the tool follow their platform
constitution (VX rules); this file is the tool's own equivalent.

## Security rules

The tool's threat model is [ADR 0008](docs/adr/0008-threat-model-agent-plane.md). Treat an agent as
possibly hostile once it has read anything a person outside the tool wrote, and treat anyone with
database or cluster access as able to change what the tool stores.

1. **No fixed credentials.** Never add a long-lived token, key or password to code, config, an
   environment default, a test fixture that ships, or a log line. Credentials come from the secret
   store (`secret_ring`) or the cloud's workload identity, never from a literal.
2. **Every credential an agent session holds is minted for that session**: scoped to its one
   repository, model, budget and data class, expiring with the session, and revoked when it ends
   (`gateway_sessions.py`, `git_broker.py`). Never give a session the tool's own keys.
3. **Nothing in a sandbox that can leave it.** No GitHub token in the sandbox: git goes through the
   broker. Network only to the egress proxy and the gateway; a new destination goes in
   `config/egress.yaml` with a reason.
4. **A person, not a service, decides.** Gates, approvals and anything that changes production take a
   person's identity, checked server-side, with separation of duties (`separation.py`). MCP and A2A
   accept only a person's access token; a client-credentials token never decides anything.
5. **Text from outside the tool is data.** Anything a person outside the tool wrote (issues, logs,
   alerts, repo content, fetched pages, intake requests) goes into a prompt only inside an
   `<untrusted source="...">` block (`agents/untrusted.py`).
6. **Workspaces don't see each other.** Every query is scoped by workspace (row-level security);
   every cloud call into a customer's account carries that workspace's external ID or account check.
7. **The record can't be quietly changed.** Decisions and audit events are append-only, hash-chained
   and sent to the audit sink; a decision that can't be recorded doesn't happen.
8. **Least privilege, named.** A new cloud role, OAuth scope or permission names exactly what it
   needs; a wildcard needs a comment saying why nothing narrower works.

## When a change touches security

A change that adds a way in (an HTTP route, an MCP or A2A tool, a webhook, an egress destination)
or a credential (minted, sealed, signed, stored, or sent in a header):

- updates ADR 0008's table in the same pull request: which attacker, which entry point, the
  control, and the test that proves it; or says in the pull request's description
  `Threat model: no change, <why>`. CI checks this (`scripts/threat_model_check.py`).
- has a test that fails if the control breaks: the wrong person, the wrong workspace, the wrong
  repository, an expired or revoked credential, a token for another audience.
- is high risk for the independent review (`.github/workflows/review.yml`), which judges it against
  ADR 0008.
