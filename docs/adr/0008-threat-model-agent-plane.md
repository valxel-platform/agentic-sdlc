# 0008. Threat model for the agent plane

Date: 2026-11-22
Status: Accepted
Deciders: Sunil Vallabhaneni

## Context

The engineering review of 21 November 2026 found four gaps in controls that carry weight: DNS open
to any name from a sandbox, packages installed from any public registry, audit chains that an
insider could rewrite, and gates a person could approve for their own work. They share a root
cause: the controls were designed against an outside attacker, and assumed an honest agent and a
trusted operator. This ADR writes the threat model down, so a new control is judged against it and
a gap shows here before a review finds it.

## What we protect

| Asset | Where it lives |
| --- | --- |
| Customer code | Agent sandboxes while a session runs; the customer's GitHub. The tool handles it only while working ([code and secrets](../code-and-secrets.md)) |
| Repo credentials | GitHub App installation tokens (`ghs_`), one repository each, minted per session |
| Model access | The LLM gateway's provider keys; sessions hold short-lived gateway tokens (`vgs_`) with their own budget |
| PHI and payment data | Products' environments only; sample data is synthetic. Agents never see real PHI |
| The record of who decided what | Gate decisions, the workspace audit log, the production change log, the audit sink |
| Production | Deploys, flags and rollbacks the tool drives through OpenChoreo |

## Who attacks, and how they get in

| Attacker | Entry points |
| --- | --- |
| A prompt-injected agent | Anything an agent reads: intents and attachments, repo content (README, CLAUDE.md, code comments), issues, logs and alerts it triages, web pages it fetches, package contents |
| An outside attacker | The web app and API, MCP and A2A endpoints, webhooks, sign-in |
| A compromised person's account | A stolen session or GitHub account of an approver or admin |
| An insider | A Valxel operator or customer admin with database or cluster access |
| A team in another workspace of the same install | Another workspace's data or sessions |

## Controls

Status: **in place**, **new** (with the review fixes), or **gap** (tracker item).

| Threat | Control | Status |
| --- | --- | --- |
| Injected agent leaks code or tokens over the network | Sessions reach only the egress proxy and the gateway; the proxy allows one list of registries and GitHub's download hosts (`config/egress.yaml`, also the proxy's FQDN policy) | new (T-129; proxy in the cluster tier with the git broker) |
| Injected agent steals the repo token, or pushes code to a repository of its own | No GitHub token in the sandbox: git goes through the egress proxy's broker with a sealed per-session pass; push only to the session's repository, fetch only from the repositories it was given; github.com itself isn't tunnelled; every brokered request logged (`git_broker.py`) | new (git broker) |
| ...through DNS lookups of its own domain | DNS limited to the listed names and two cluster services | new (T-128) |
| ...through the model call itself | Gateway redacts every credential type we issue before a provider sees text | new (T-126) |
| Injected agent installs a malicious package and commits it | The customer's registry proxy with quarantine (`sessions.registryMirrors` points npm and pip at it); new dependencies flagged for a person | partly: mirrors supported; quarantine is the customer's, flagging gap (T-136) |
| Injected agent pushes harmful code | One-repo token without settings or status rights; G5 review by a person; untrusted-content wrapping; injection eval at zero | in place |
| Agent reaches another sandbox, the node, the API server or instance metadata | gVisor per session, Cilium deny rules, no service-account token, read-only root | in place |
| Agent overspends | Session budget in the gateway; unpriced models refused for every caller | new (T-127); hard cap gap (T-137) |
| Stolen approver session, or an approver removed from their team | Every decision needs a sign-in from the last 4 hours; a GitHub team it goes through is checked with GitHub at that moment (a "yes" holds 5 minutes; GitHub not answering means wait); sessions are revoked on the server at sign-out, "sign out on every device", an admin's "Sign out" and `valxel sessions revoke`; passkeys for workspace groups | in place (T-134). Needs the GitHub App's organization permission Members: read |
| One person approves their own work | Separation of duties: the feature's starter and a phase's rewriter can't approve it at G5, G6, and at every gate for PHI and payments (`separation.py`). A team with one approver turns on the waiver: the author approves with a written reason, recorded as `waived` and listed at `/api/waivers` for review afterwards | new (T-133, T-143) |
| Insider rewrites the decision record | Append-only tables with hash chains; chain heads anchored hourly under S3 Object Lock and sent to the audit sink (`audit_anchors.py`); the tool's records in the sink's locked archive | new (T-114, T-113, T-135) |
| Audit records lost or quietly dropped | Outbox in the request, relayed to Kafka at least once; a decision that can't be recorded doesn't happen | in place (T-113) |
| Outside attacker through the web app | Sign-in on every route, workspace roles re-read per request, JSON-only writes, frame-ancestors none, HSTS | in place (headers new, T-142) |
| Assistants and agents acting for a person | MCP and A2A accept only a person's token; calls carry the client and are audited | in place (T-117) |
| One customer sees another's data | Row-level security per workspace; per-workspace network policy for sessions; checkpoint archive keys by workspace | in place |
| A stolen assistant token, or a prompt-injected assistant, decides every gate its person can | Three scopes (`valxel.read`, `valxel.intent`, `valxel.decide`; Cognito `valxel/…`), checked in `call_api` before the API on every MCP and A2A call: each route an assistant reaches is mapped to one, anything else refused; a scope only narrows the person's own rights. `VALXEL_MCP_LEGACY_SCOPES` for one release, refused in strict mode. Tests: `tests/test_assistant_scopes.py` (incl. every route the tools call has a scope) | new (fix 4) |
| A person can't cut off one assistant without signing out everywhere | Assistant grants per person and client (`web/assistant_grants.py`, `valxel_assistant_grants`): recorded on first use, checked on every token; revoked by the person (`/api/me/assistants/revoke`), an admin of their workspace, or an operator (`valxel assistants revoke`), within 30 seconds on every replica, unexpired and refreshed tokens included; allowing again is deliberate. Platform-wide, like session revocations, since the grant is the person's. Tests: `tests/test_assistant_grants.py` | new (fix 5) |
| A new route forgets its authorization check, or a rule is wrong where nobody reviews it | One decision point (ADR 0015, `authz.decide`): the rules in `authz/rules.py` (`valxel authz rules`), each naming the check it replaces. Shadow mode: today's helpers still decide, and every disagreement is recorded (`authz.disagree`). `config/authz-inventory.txt` lists the routes still deciding on their own; it may only shrink, so a new route goes through the rules or is added in review. Tests: `tests/test_authz.py` | partial (fix 10, stage 2 of 4: enforcing after two weeks without disagreements) |
| Work for one workspace reaches another workspace's Google Cloud project (the confused deputy) | ADR 0014: each workspace's own service account (`vx-ws-…`, in a project holding only those) is the only one the customer's connect template trusts; tokens go tool → workspace account → customer account in one call, so Google refuses workspace B in workspace A's project. The workspace is the caller's (sign-in, session or registry), named by one function; the account's description is still checked. Older connections keep working until re-applied, flagged hourly. Tests: `tests/test_gcp_workspace_accounts.py` | new (fix 9) |
| A workflow on a feature branch claims a release or production environment and gets cloud credentials | platform-foundation's environments deploy from `main` only, production ones with a reviewer (`scripts/github-settings.sh`), checked in CI (`check-production-lock.py --settings`, `test-production-lock.py`); subjects carry the ref (`["repo","context","ref"]`); Google Cloud's pools also require `ref == refs/heads/main` | new (fix 1) |
| An ID token, or a token minted for another API, is accepted at /mcp or /a2a | One verifier with a profile per provider (`api/mcp.py`): the audience must be this resource (`VALXEL_MCP_AUDIENCE`, `VALXEL_A2A_AUDIENCE`; RFC 8707), required in strict mode on OIDC; the token must be an access token by its profile's rule (`typ: at+jwt`, Entra v2 with `scp`, Keycloak `typ: Bearer`, Cognito `token_use`); a token addressed to the client or carrying an ID token's claims is refused. Tests: `tests/test_token_profiles.py` | new (fix 2) |
| Any principal in Valxel's AWS account that learns a workspace's external ID assumes the customer's roles | The connect stack's roles also require `aws:PrincipalArn` = the tool's own role (`ValxelPrincipalArn`, `VALXEL_AWS_PRINCIPAL_ARN`); the hourly check flags stacks made before (`valxel:stack-version` tag). Tests: `tests/test_aws_connect.py` (template, launch link, old stack); live check once AWS is back | new (fix 3) |
| A killed session's git access lives on | At every session's end (`Brokered.run`): its installation tokens revoked at GitHub (minted per session, never shared) and the session recorded as ended (`valxel_ended_sessions`); every proxy replica polls `/internal/sessions/ended` every 10 s (bearer derived from the broker key; network policy lets only the proxy in) and refuses its pass; a proxy that hasn't heard for 2 minutes refuses every pass (D3). Tests: `tests/test_git_broker.py` | new (fix 6) |
| A deleted vendor connection's refresh token still works at the vendor | Disconnect revokes at the vendor first (RFC 7009) where a revocation URL is configured (`VALXEL_<TOOL>_OAUTH_REVOKE_URL`; none is set by default until confirmed against each vendor's docs), then deletes; otherwise, or if it fails, the page says to revoke by hand. Tests: `tests/test_oauth_connections.py` | new (fix 7) |
| A workspace's agents misbehave (spreading prompt injection, a runaway, a leak) and nothing stops them all at once | The workspace kill switch (`pause.py`, `Workspaces.pause`): any admin (or their assistant with `decide`, or an operator) pauses; no session starts (every runtime wrapped), a running one ends at its next step or keep-alive, decisions wait; resuming needs an admin's sign-in within the hour. No caller assumes a customer's connect roles yet beyond the health check, so that check sits there when one does. Tests: `tests/test_workspace_pause.py` | new (fix 8) |
| A product's agent calls its MCP servers with more than one person's authority | VX-17: mTLS for the workload plus a token exchanged per server for the person or service behind the step. The template contract requires `per-server-tokens` of every agent template (its inherited `tests/test_vx17.py` fails on an MCP client opened outside the tool host, a fixed token, and a deployed agent refuses a server without an audience; template-agent #60) and `caller-auth` of every MCP server template (ID tokens and other token types refused, refusal tests every product inherits; template-mcp-server #50); a template that falls behind shows in the daily repo-standards run. The mTLS half is the mesh's: Istio ambient on every product cluster, and the `valxel` project type makes each product namespace STRICT with deny-by-default caller policies (decision D5; not yet checked on a running product cluster) | new (fixes 11, 12) |
| A person (or a component acting for them) calls a product API they have no business calling, or a service exchanges a person's token for an API it was never meant to reach | Fix 13 (`access_model.py`): G4 approves who may call each API (an HLD `## Access` section: each API's permissions, what it calls on a person's behalf, the product's roles, reused from its record in the governance repo). The approved model becomes one `keycloak-realm` Resource per product, bound like any other: dev and staging as they deploy, production when a person promotes; a client per API, its permissions as client roles, and the audience mapper and token exchange only on clients the design lets call that API. Each API's `access.yaml` names a permission for every endpoint, and the build fails if it uses one the design didn't approve, calls an API it didn't name, or is for another audience; the templates' middleware refuses an endpoint missing from it (template contract `access-model`). People sign in only through the apps the design names: a web app's BFF (confidential) or a mobile app (public), code flow with PKCE only, each with an audience mapper for exactly the APIs it calls; sign-in addresses are set per environment from the BFF's deployed address (https only, no wildcard host), and production's on behalf of its approver. Tests: `tests/test_access_model.py` (an undeclared permission, an unapproved call, another audience, a missing file, an API no role reaches, a copied role, a sign-in app with permissions, a workload audience that isn't the API's), `tests/test_realm_sign_in.py` (addresses only once deployed, production only as a person), and the templates' refusal tests (no permission, another API's role, scopes alone, an unlisted endpoint or tool) | **in place** (tool side and realm type; the templates enforce `access.yaml`: template-service, template-mcp-server) |
| A change adds a way in or a credential without anyone weighing it | `CLAUDE.md`'s security rules for every session that writes the tool; `scripts/threat_model_check.py` fails a pull request that adds a route, egress or credential without a row here or a written reason; the independent review judges high-risk changes against this table | new |
| Someone signs in to a product plane's MLflow as another plane, or with a secret they guessed | Each Google Cloud or Azure plane's MLflow is the client `mlflow-<plane>` of the tool's OpenID Connect provider: its secret is an HMAC of the plane name under a key derived from the provider's signing key, never stored; it reaches the plane stack only through a Kubernetes Secret the build Job reads, never its variables file or a log; its redirect is fixed to `mlflow.<plane>.<plane domain>`, and the ID token names only that cluster's group (`tests/test_support.py`, `tests/test_dataplanes.py`) | new (T-176) |
| A goal's PromQL, or the triage, reads another product's metrics | On AWS every query goes through the plane account's metrics reader, which pins `project=<product>`; on Google Cloud and Azure a goal's own query isn't sent where products share a plane, and the triage's queries name the product's project and component in every selector. Read as the account's `valxel-agents` identity (monitoring read, nothing else), minted per read (`tests/test_product_metrics.py`) | new (T-175, T-171) |
| The tools cluster's Grafana reads more of a customer's account than products' metrics, or one workspace's products' metrics show in another's dashboards | A grant only when the customer asks for it in the connect template (`GrafanaPrincipalArn`, `valxel_grafana_service_account`, `grafanaIssuer`/`grafanaSubject`): metrics read and nothing else (`cloudwatch:GetMetricData`/`ListMetrics`; Monitoring Viewer; Monitoring Data Reader), trusting only Grafana's own role, service account or federated identity. Which account a product's dashboards read comes from the product's file, written by the tool from the workspace's own connection and merged by a person; on AWS the reader pins `project=<product>` and the role is the workspace's (`valxel-<workspace>-grafana-reader`). No external ID on the AWS role: Grafana's request signer can't send one, so the trust rests on the principal and the reviewed file (`tests/test_aws_connect.py`, `test_cloud_gcp_connect.py`, `test_cloud_azure.py`) | new (T-183) |
| Someone outside a product's owners and architects, or outside its workspace, starts its tuning review, or floods its governance repo with pull requests | `POST /api/products/{id}/observability/review` needs a member of the product's organization (`member_of`: another workspace's product is a 403, an unknown one a 404) who is one of its G0, G1 or G4 approvers (else 403); it runs at most once in ten minutes per product (429), and only proposes: its changes land only when a person merges its pull request (`tests/test_tuning.py`) | new (ADR 0013) |
| Code kept longer than the work needs | Sandboxes deleted with the session, leftovers swept after 6 hours; transcripts after 24 hours; trace content off by default; agents' notes keep only short code excerpts, secrets masked; a deletion rule for every place ([code and secrets](../code-and-secrets.md)) | in place (T-121) |

## Decision

- Every control that touches agents, credentials, approvals or the audit record is judged against
  this model: which attacker, which entry point, what it stops.
- An agent is treated as possibly hostile once it has read anything a person outside the tool
  wrote. A person with database or cluster access is treated as able to change what the tool
  stores; what must hold against them lives outside the tool's reach (Object Lock, the audit sink).
- The table above is kept current: a fixed gap changes to in place in the PR that fixes it.

## Consequences

- Reviews compare against this list instead of rediscovering it.
- Some controls cost convenience: a team with one approver (a solo founder) can't have real
  separation of duties. It turns on `separation_of_duties_waiver` rather than emptying the gate
  lists: each self-approval then carries a reason, says `waived` in the decision and the audit
  event, and is listed for someone (an advisor, a later hire) to review. That is a compensating
  control, not the control; it ends when a second approver joins.
- Open gaps stay listed until closed: T-136 and T-137 (T-121 closed 2026-11-23), and the four
  from the agent security assessment of 2026-12-01.
