# Running Valxel

For whoever installs and runs the tool: sign-in and who can decide, workspaces and connections, tenant isolation, the audit trail, the security model and supply chain, models, the modes and connecting the integrations. Installing on a cluster or a VM: see the install guide and ADR 0007.

Back to the [README](../README.md).

## Contents

- [Web interface](#web-interface)
- [Tracing and the audit trail (VX-8, VX-15)](#tracing-and-the-audit-trail-vx-8-vx-15)
- [Support: Grafana and MLflow through the tool](#support-grafana-and-mlflow-through-the-tool)
- [Security model (VX-17)](#security-model-vx-17)
- [Supply chain: what goes into a build, and what may run](#supply-chain-what-goes-into-a-build-and-what-may-run)
- [Models: more than one vendor](#models-more-than-one-vendor)
- [Modes](#modes)
- [Connecting the integrations](#connecting-the-integrations)
- [Where customer code or secrets may be kept](code-and-secrets.md)
- [Self-hosted: install and upgrade](self-hosted.md), [releases and support](releases.md), [security packet](security-packet.md)

## Web interface

**Look.** The interface wears the Valxel logo: the hexagon mark and VALXEL wordmark
(`web/src/components/Mark.tsx`, drawn as SVG; `web/public/favicon.svg`), the logo's navy for the
top bar, and its cyan-to-blue only in the mark and the page you're on. The sign-in page shows the
logo itself (`web/src/brand/valxel-lockup.png`, cut from `docs/brand/valxel-agentic-sdlc.jpg`).
Four colours carry status and nothing else: red stopped, amber waiting on a person, green passed,
blue agents working. Neutrals are cool slate, and the dark theme follows the logo's navy. Every
text colour meets WCAG AA (4.5:1) on the backgrounds it sits on, in both themes.

**Finding your way.** The rail has five sections, and **New request** sits in the top bar:

| Section | Its pages |
|---|---|
| Home | What needs you today |
| Decisions | The gates and escalations waiting on you, or on everyone |
| Projects | Features, Products, Roadmap |
| Operate | Incidents, Changes, Costs, Agent health, Inventory, Lessons, Pilot, Support |
| Settings | Workspace, Connected apps, Activity, New workspace |

The section you're in opens in the rail to list its pages, and the same pages are tabs at the top
of each one (on a phone, the tab bar has Home, Decisions, Projects and More). Pages keep their
own addresses; `/decisions`, `/projects`, `/operate` and `/settings` open a section's first page.
One list, `web/src/sections.ts`, feeds the rail, the tabs, the More screen and the ⌘K palette.

**Five stages.** Every stepper, the board's columns and a feature's path name progress the same
way (`web/src/components/Stepper.tsx`): **Shape** (discovery, spec; G1, G2), **Design** (experience
and architecture; G3, G4), **Build** (plan, code, code review and security; G5), **Ship** (the
release; G6) and **Live** (operating it).

**A decision page** opens with the question and, when there is any, a **Worth a look before you
decide** box: traceability gaps, work-tracker drift (the first three, the rest folded), alarms
firing, or why the decision is refused. Sections with nothing in them aren't shown. The evidence
(test and security suites, agent sessions, pull requests, independent reviews) folds into one line
and opens by itself when something in it failed. Stopping a feature sits behind **More actions**,
away from Approve, and still asks for a reason. After you decide on a feature's own page, it
offers the next decision waiting on you.

Three screens, all updated live over server-sent events (`/api/events`):

- **Decisions** lists the gates and escalations waiting on you, or on everyone. Each opens with
  the artifact under review, the evaluator score, attempts and spend, and the decisions you can
  take: approve, request changes (with feedback), take over, or stop. Escalations offer to finish
  the document yourself, let agents retry, or stop. A phase sent back repeatedly shows what was
  asked before and suggests taking it over.
- **Features** shows every feature as a row on the pipeline rail, grouped by product, with what
  it is waiting for. A feature's page adds the timeline, artifacts, pull requests, decisions and
  cost.
- **New intent** is a chat with the intake agent. It asks for the product, the problem, the users
  and a success measure, drafts the intent alongside the conversation, and checks what the
  product already has (see [Duplicate requests](product-teams.md#duplicate-requests)). You can edit the draft
  directly and submit it when it is complete. Submitting starts discovery.

  When the intent changes what people see (the product has a web or mobile app and the request
  talks about screens, alerts, forms and the like), the agent also asks about the experience, one
  question at a time: which screen or flow, the one thing a person must do or see first, where they
  use it, and the look (the product's current design unless they want something else). It offers
  choices to tap, and "you decide" leaves a part, or the rest, to the design agent, which the brief
  says. The answers become an experience brief in the intent: G1 approvers see it, the design agent
  follows it and lists each choice it made itself, and the G3 critic checks the design against it.
  People can turn the round off ("Changes what people see") or fill the brief in directly.

  Files can be attached (screenshots, PDFs, text): see `valxel_sdlc/attachments.py`. Until the intent
  is submitted they count as the strictest data class, and the intake agent sees only their names.

### Sign-in and who can decide

GitHub sign-in uses an OAuth app owned by `valxel-platform`:

1. In the org's settings, open Developer settings, OAuth Apps, New OAuth App. Set the callback
   URL to `<VALXEL_PUBLIC_URL>/api/auth/callback`.
2. Set `VALXEL_AUTH=github`, `VALXEL_GITHUB_OAUTH_CLIENT_ID`, `VALXEL_GITHUB_OAUTH_CLIENT_SECRET`,
   `VALXEL_PUBLIC_URL` and a random `VALXEL_SESSION_SECRET` of at least 32 characters.
3. Each product org approves the OAuth app (org settings, Third-party access) so team membership
   is visible.

The app requests `read:org` to read the user's orgs and teams, and `user:email` for their primary
email if GitHub has verified it. It keeps them in a signed, HttpOnly session cookie and discards
the GitHub token.

**Google, email and passkeys** come through an Amazon Cognito user pool (`src/valxel_sdlc/web/identity.py`).
GitHub stays on its own OAuth app, since GitHub isn't a standard OpenID provider.

1. Deploy `deploy/cognito.yaml`. It creates the user pool and managed login on the Essentials plan
   (email codes, passkeys, and Google when you give it a Google OAuth client), the app client, and
   its secret in Secrets Manager. Give it an SES identity: Cognito's own sender allows 50 emails a day.
2. Set its outputs as `VALXEL_COGNITO_DOMAIN`, `VALXEL_COGNITO_CLIENT_ID` and `VALXEL_COGNITO_ISSUER`,
   and the secret as `VALXEL_COGNITO_CLIENT_SECRET`. Set `VALXEL_COGNITO_GOOGLE=false` without Google.
3. Choose `VALXEL_AUTH=github` (GitHub, plus Cognito when it's set) or `VALXEL_AUTH=cognito` (Cognito
   only, plus GitHub when its OAuth app is set).

**The team's own identity provider** (Okta, Entra ID, Google Workspace, Keycloak, or any OpenID
Connect provider) signs people in through `OIDCProvider` (`src/valxel_sdlc/web/identity.py`, T-148).

1. Register a web application with the provider: the redirect URI is
   `<VALXEL_PUBLIC_URL>/api/auth/oidc/callback`, scopes `openid email profile`, the authorization
   code grant. To use its groups as approvers, add a `groups` claim to the ID token.
2. Set `VALXEL_OIDC_ISSUER` (its `/.well-known/openid-configuration` must name the same issuer),
   `VALXEL_OIDC_CLIENT_ID`, the secret as `VALXEL_OIDC_CLIENT_SECRET`, and optionally
   `VALXEL_OIDC_LABEL` for the button.
3. Choose `VALXEL_AUTH=oidc` (the provider only), or keep `github`: a provider that is set is
   offered beside GitHub.

The flow and checks are the same as Cognito's: the code flow with PKCE, a state and a nonce, and the
ID token's signature (keys from the provider's `jwks_uri`), issuer, audience, expiry and nonce. Only
a verified email signs anyone in. Entra ID sends no `email_verified`: set
`VALXEL_OIDC_EMAIL_VERIFIED=issuer` only when the issuer is the team's own single tenant, so every
address in it is one the team controls.

**Whose account it is.** A person is a member through their account (its issuer and permanent ID), not
their email or GitHub login: those can pass to someone else. Accepting an invitation records the
account. Any other account with that address is refused, for MCP and A2A assistants too.

- **Upgrading: members from before this can't sign in until they are confirmed.** Someone who had linked
  GitHub can sign in with GitHub at once. For the rest, before you deploy, tell them and plan who
  confirms the first owner:
  1. `valxel workspaces list` names who still needs it.
  2. They sign in, are refused, and are shown their issuer and subject. They send those to you.
  3. **Check with them another way** (a call, in person) that it was them. The address proves nothing.
  4. `valxel workspaces confirm <workspace> --email <address> --issuer <issuer> --subject <subject>`.

  An admin can instead remove and invite again anyone who isn't the only owner.
- **Two ways to sign in** (Google and a passkey can be two Cognito accounts): on the workspace page, "Add
  another way to sign in", then sign in the other way. It needs a sign-in from the last 15 minutes.
- **An account that is gone:** `workspaces confirm` with the new one, checked the same way. Every sign-in
  they had stops working, a linked GitHub account too. They can link one again.
- **A company's provider beside Cognito:** set `VALXEL_OIDC_WORKSPACES=<workspace>,...`. It signs people
  in to those only, and to none until it is set, so one company can't assert another's addresses.

**Two factors.** A sign-in counts as two factors when the token's `amr` says `mfa`, `hwk` or `swk`,
or its `acr` is one listed in `VALXEL_OIDC_STRONG_ACR`. When someone must step up (a group approver
or admin who signed in with one factor), the tool sends them back to the provider with
`prompt=login`, asking for `VALXEL_OIDC_STEP_UP_ACR` if it's set (for example Okta's
`urn:okta:loa:2fa:any`).

**Groups as approvers.** With `VALXEL_OIDC_GROUPS_CLAIM=groups`, each group in the token becomes an
approver a gate can name as `idp:<group>` (for example `idp:Release Managers`). Like a workspace
group, it decides only from a two-factor sign-in. Groups are read at sign-in, and every decision
needs a sign-in from the last 4 hours, so someone removed from a group in the provider loses it
within that time. Entra ID sends group ids unless it's set to send names.

**People's assistants over MCP.** With `VALXEL_MCP_CLIENT_IDS` set to the stack's `McpClientId`
output, the tool serves MCP at `<VALXEL_PUBLIC_URL>/mcp` (`src/valxel_sdlc/api/mcp.py`). An assistant
signs its person in through the same user pool (the client id is entered in the assistant), then
reads their inbox, features, documents and traces, starts intents, and decides gates, as them:
each tool calls the API in-process with that person's rights. Only a person's token gets in: one
issued to the MCP client, with a username and the openid scope. A client-credentials token is
refused for everything. A decision records the person, with `via: mcp`. An access token carries no
proof of a passkey, so approving through a workspace group is done in the web app; batch approval
isn't offered.

On an OIDC provider (`VALXEL_AUTH=oidc`) the token must also be an access token for this resource,
never an ID token or a token minted for another API (ADR 0008):
- **The audience.** `VALXEL_MCP_AUDIENCE` (and `VALXEL_A2A_AUDIENCE`) is what the provider puts in
  the access token's `aud`. It defaults to `<VALXEL_PUBLIC_URL>/mcp`, which Okta, Auth0 and other
  providers that follow RFC 8707 use. Entra ID and Keycloak put the API's client ID there, so for them
  it must be set; strict mode needs it set on every OIDC provider.
- **The token's type**, by profile (`VALXEL_MCP_TOKEN_PROFILE`: generic, okta, entra or keycloak;
  entra by default with the entra sign-in profile): `typ: at+jwt` where the provider sets it, a v2
  token with delegated scopes (`scp`) on Entra (set `accessTokenAcceptedVersion` to 2 on the API's
  app registration), `typ: Bearer` on Keycloak. On every profile a token addressed to the client
  itself, or carrying `nonce`, `at_hash` or `c_hash`, is an ID token and is refused.
- **Register the API apart from the client** the assistant signs in with (Entra: its own app
  registration, exposing the scopes), so its tokens' audience is never the client's ID.

**What an assistant may do: scopes.** The person grants each assistant one or more scopes when
they connect it; Valxel checks the scope on every call, before its own checks of what the person
may do (a scope only narrows): `valxel.read` (reading), `valxel.intent` (describing changes,
reporting incidents) and `valxel.decide` (gates, and pausing a workspace an admin runs). On Cognito
they're the `valxel` resource server's `valxel/read`, `valxel/intent` and `valxel/decide`; on other
providers name yours with `VALXEL_MCP_SCOPE_READ`, `_INTENT` and `_DECIDE`. `VALXEL_MCP_LEGACY_SCOPES=on`
treats a token with none of them as all three, for one release while clients catch up; strict mode
refuses it.

**Cutting off one assistant.** Each person sees their assistants (client, scopes, first and last
use) at `/api/me/assistants` and revokes one there; an admin of their workspace can revoke a
member's; an operator runs `valxel assistants revoke <email> <client id>`. The client's tokens stop
working within 30 seconds on every replica, refreshed ones included, and the person's sessions and
other assistants keep working. Allowing it again is a deliberate step.

**Google Cloud: one service account per workspace** (ADR 0014). Set `VALXEL_GCP_WORKSPACE_PROJECT`
to a project that holds nothing but these accounts, where the tool's own account may create
service accounts and make their tokens (platform-foundation's `gcp-tools` grants it). When someone
connects Google Cloud, the tool makes the workspace's account there (`vx-ws-<hash>`), and the
connect template trusts that account alone, so Google itself refuses one workspace's work in another
workspace's project. Without the setting, connections use the tool's own account, as before.
Connections made before keep working, and the hourly check marks them "connect template out of
date" until the customer applies the template again.

**Stopping a workspace's agents: pause.** Any admin of a workspace pauses it from the API
(`POST /api/workspaces/<ws>/pause` with a reason), through their assistant with `valxel.decide`,
or an operator with `valxel workspaces pause <ws> --reason "…"`. No agent session starts, running
ones end within seconds, gate decisions wait, and the workspace's people are emailed; reading
keeps working. Resuming takes an admin who signed in within the last hour, in the web app.

**Other agents over A2A.** With `VALXEL_A2A_CLIENT_IDS` set (Cognito app clients like the MCP one,
for agents that act for a person), the intake and incident agents are published in an A2A v1.0 card
at `/.well-known/agent-card.json` and answer JSON-RPC at `/a2a` (`src/valxel_sdlc/api/a2a.py`): the
`intent` skill is the intake conversation (submit with a data part `{"submit": true}`), and
`report-incident` opens or joins an incident. The same rule applies as for MCP: only a person's
token, and the API's own checks on what they may do.

How it works:
- **Flow and checks.** Sign-in is OIDC's code flow with PKCE, a state and a nonce. The ID token's
  signature is checked against the pool's published keys, along with its issuer, audience, expiry
  and use.
- **Who someone is.** Only a verified email signs anyone in, and that email is who they are. An
  invitation, a group or an approval finds them by it, so someone who signs in with Google one day
  and GitHub (same verified email) the next is the same member.
- **Passkeys for admins and group approvers.** A passkey (`amr` swk or hwk, `acr` level 3) counts as
  two factors; an email code or Google doesn't. So a workspace's admins, and anyone approving
  through a workspace group, act only from a passkey session; GitHub sign-in counts too, since
  GitHub requires two-factor sign-in of code contributors. They add a passkey from their workspace
  page (Cognito's `/passkeys/add`), and the decision page offers "Sign in with your passkey". A
  GitHub team in `product.yaml` approves as before.
- **Session lengths.** Sessions last 12 hours. Anyone who is an approver, admin or owner in a
  workspace signs in again after 4 hours.

- **Submitting an intent** requires membership of the product's GitHub org.
- **Deciding a gate** requires matching one of the gate's approvers in that product's
  `<product>-governance/product.yaml`. An approver is a team (`acme-clinic/product-owners`) or a login.
  Cross-lane gates (G4, G5, G6) ask each touched lane in turn, using that lane's approvers.
- **Resolving an escalation** uses the approvers of the gate that follows the stuck phase.

The API records the signed-in login as the approver; a request body cannot override it.

#### Workspaces, members and approver groups

A workspace is one customer: the `workspace` each product has in `config/registry.yaml`. People
who aren't in a product's GitHub teams join through it (`src/valxel_sdlc/workspaces.py`):

| Role | Can |
|---|---|
| owner | everything an admin can, and make or change owners. A workspace always keeps one. |
| admin | invite people, set their role and products, suspend or remove them, edit groups and gate mappings, read the audit log |
| approver | decide gates their groups are mapped to, and start features |
| member | start features and follow them |
| viewer | see the workspace's products, nothing more |

- **Invitations.** An admin adds a profile (name, email or GitHub login, role, and optionally the
  products it covers) on the workspace's People page. The person gets an email with a one-time
  link when email is set up (`VALXEL_SMTP_HOST` and friends; Amazon SES works through its SMTP
  endpoint, `email-smtp.<region>.amazonaws.com`). Otherwise the page shows the link for the admin
  to share. Only the invited person can accept it: they sign in as that GitHub login, or with that
  email, which GitHub sign-in reads only when GitHub has verified it. Sign-in returns them to the
  link.
- **Pages.** Workspace (beside your name) has four tabs:
  - **People:** roles, products, suspend, remove, a new link.
  - **Approver groups:** who is in each group.
  - **Gate approvers:** a grid of gates by groups per product, saved as a new version.
  - **Audit log:** shown to admins.
  Every action is checked again by the server.
- **Approver groups.** Each workspace starts with Product, Design, Architecture, Security, Release
  and On-call; the owner is in all of them. An admin maps groups to each product's gates
  (`PUT /api/workspaces/{ws}/products/{id}/gates`). Mapped groups *add to* `product.yaml`'s
  approvers as `group:<workspace>/<group>`; the teams there still decide.
- **Today's approvers decide.** Each mapping change is a new version. A change to the mapping, or to
  `product.yaml`'s approvers, applies to gates already open: whoever was removed can't decide them any
  more, and whoever was added can. Pages catch up within 5 minutes; a decision always checks. A
  feature's other governance (constitution, budget, risk) stays as it was when it started. People
  added while a gate is open see it in their inbox but aren't sent a message about it.
- **Checked on every request.** Roles and groups are read from the database on each request, not
  from the cookie, so suspending or removing someone takes effect at once.
- **Audited.** Every change to members, groups and mappings is in `GET /api/workspaces/{ws}/audit`.

#### A workspace's estate and its programs

A workspace with one domain (product) needs nothing more. From its second domain on it has an
estate (ADR 0016, `src/valxel_sdlc/estate.py`): a repo, usually `<estate org>/estate-governance`,
with `estate.yaml` (the architects who approve programs and the domain map), `domains/<id>.yaml`
(every domain, L0 included) and `programs/<id>.md`. The registry names it:

```yaml
workspaces:
  wrkspc-acme: { estate: { org: acme-estate, repo: estate-governance, ref: main } }
products:
  SHOP: { ..., workspace: wrkspc-acme, domain: shop }   # its domain map entry
```

- **Creating one.** The tool does it, through the provisioning worker, against a person's approval:
  an inception of a workspace's second product names the estate's org (`estate_org`), and its
  product gate approves both; or a mapping that finds more than one domain, whose domain map gate
  approves it. Either opens two pull requests: the estate's first files (a map entry for each
  domain) and the registry's `workspaces:` entry with each product's `domain:`. Operators can still
  run `valxel estate create --workspace wrkspc-acme --org acme-estate --architects acme-estate/architects`
  with the Provisioning App. Without `VALXEL_CONFIG_REPO` the registry change is shown instead.
- **Mapping existing systems.** With `VALXEL_ESTATE_MAPPER_URL`, `VALXEL_ESTATE_MAPPER_ISSUER` and
  `VALXEL_ESTATE_MAPPER_ENVIRONMENT` set, and a signing key of its own (`VALXEL_ESTATE_MAPPER_KMS_KEY_ID`, or
  `VALXEL_ESTATE_MAPPER_PRIVATE_KEY` in the secret store), a workspace admin or architect starts a mapping (`POST /api/mappings`); Estate Mapper
  (valxel-adoption/estate-mapper, with its store in Postgres) reads the repos its Architecture group
  approved, 20 per job, with read-only tokens the tool mints as each job starts, and the tool
  writes the domain map. Each job runs under a grant for exactly its repos, which the tool writes to
  Estate Mapper as the job starts and withdraws when it ends, stalls, or someone in the Architecture group
  presses **Stop reading**; pausing the workspace withdraws it too. A step already running finishes.
  The chart needs `estateMapper.environment`, `kmsKeyId` and `publicKey`; the tool's cloud identity needs
  to sign with that key. To change the key, set the new pair and upgrade while no mapping is running.
  To refine the map with live traffic, add a runtime publisher per domain (`observabilityMcp.publishers`
  in the chart's values, which shows one). Each night it reads that domain's traces, read-only, and sends
  the calls it saw straight to Estate Mapper over mutual TLS, so it needs `mesh.istioAmbient`. Give it its
  own secret, with only the read-only tokens its config names. It asks the tool for permission first and
  tries again if the tool is away. Taking it out of the values, or pausing the workspace, ends its access. Estate Mapper estates in batches: each later mapping adds repos, its domain map
  gate shows what changes against the estate's map, and the Mappings page lists what's already
  read. In the tool's cluster Estate Mapper is the chart's `estateMapper` section: stateless (its store is
  Postgres, workspaces kept apart by row-level security), no pods until a mapping starts, one more
  per mapping started up to `estateMapper.maxPods`, and none again after `estateMapper.idleMinutes` with
  nothing reading code; the tool may change only its pod count. Its traces go where the tool's do (`tool.otelEndpoint`, or the chart's collector), as children of the tool's span, structure only. A job whose Estate Mapper pod stopped is
  started again once by itself; a job that fails otherwise, or stops making progress for 30 minutes,
  waits at the mapping's `retry` gate. Either way Estate Mapper's cache keeps what it had already mapped,
  and recordings of one workspace's estate take turns. Until a workspace's estate
  is registered, it takes one mapping at a time. Once a day the tool re-reads the repos mappings
  recorded that have new commits; it asks the Architecture group only if the domain map changes.
- **Setting up a raised domain.** A domain its owners raise above L0 shows under "Domains to set up" on
  the Mappings page; a workspace admin starts its inception there. The agents write its brief and
  architecture from what Estate Mapper found, and the product gate approves before its governance is created;
  its map entry keeps its repos, dependencies and level and gains the product.
- **Creating the estate from settings.** A workspace admin names the org on the workspace's Groups tab;
  the Architecture group approves, then the tool creates it with the workspace's products as domains.
- **Keeping it in step.** The domain map is the source. `valxel estate check` (and the watcher's
  daily `check_estates`, which tells the operators when it starts and stops failing) reports a
  registry line with no map entry, an organization that differs, a map entry naming a product that
  isn't registered, a domain raised above L0 that isn't set up yet, an unreadable estate, and a
  workspace with two domains and no estate.
- **Programs.** `POST /api/programs` starts one across the estate's domains (the Programs page shows
  them). Its architects approve it at G1-P; each domain accepts or declines its share at its own G0;
  a wave's releases launch together after one portfolio release gate, approved by each product's
  release approvers, and are rolled back together.
- **Breaking contracts.** G1-P compares the declared migrations with the provider's `used_by`
  and other domains' `depends_on` entries. With Estate Mapper connected, the preview includes
  repository commits, mapping times, caller details, indirect impact and shared tables. Review
  indirect dependencies and shared tables separately. A snapshot cannot show later changes.
- **Domain assessments (opt-in).** Leave `VALXEL_PROGRAM_ASSESSMENTS` unset until the program
  evaluation passes. Set it to `1` for new plans. The program remembers the setting across retries.
  Rebuild links first with `valxel links rebuild`. Direct calls in consumer-owned domain records
  supplement the estate map for breaking changes, including when Mapper is offline. A recorded
  call covers a provider domain and may concern a different API. Explain exceptions at G1-P.
  G1-P flags an empty link index. Missing links do not establish that a change is safe.
  Check product assignments for contract participants and recorded callers. Unrelated assignment
  errors do not block the program.
- **Contract reassessment.** G1-P shows a fingerprint for each unshipped contract step using
  the provider's merged OpenAPI files. A full repo name, short name or API title selects matching
  specs. Other business names track the provider's entire API inventory. Check incomplete evidence
  manually, especially for new products. Edits to the file, including formatting, change the fingerprint.
  Event contracts, ODCS files and external references outside the file are not tracked.
  Rechecks run before dispatch, at release readiness and after release votes.
  A changed contract reopens its outstanding steps at G1-P.
  G1-P counts operation additions, removals and edits and changes to named schemas. Only
  fingerprints are stored for these counts. A current-wave provider step identifies planned
  work on the contract but cannot prove which edits came from that step. Even planned expansions
  and removals require review. Inspect the provider diff before approving.
  Restore missing evidence and retry, or abort and replan.
  Children and shipped history are retained. Dark releases need fresh portfolio votes.
- **Unaffected consumers.** If CRM only reads prices, keep its dependency on Shop in the domain
  map. Submit the following entry in the program's `contracts` list. The architects review the
  reason at G1-P and the program record retains it.

  ```json
  {"contract":"orders","provider":"shop","breaking":true,"consumers":["farm"],
   "unaffected":{"crm":"Calls GET /prices only"}}
  ```

  Each exception needs a reason and applies only to that direct consumer and contract change.
  A migrating domain cannot also be exempt. The preview shows commits and mapping times.
  A new commit alone leaves the exception in force. Changes to observed calls, component
  ownership, product assignments or dependency evidence require fresh architect review.
- **Coverage and release holds.** Review the approved component map at G1-P. Map missing
  repositories and re-run incomplete mappings. An empty inventory with no declared migrations
  blocks removal. Without live mapping, evidence is limited to approved edges and declared
  migrations. If the approved plan used Mapper, losing that coverage also blocks removal.
  Calls matching the provider or its components, missing coverage and unshipped migrations
  must be resolved before removal. Review other unresolved calls because aliases may differ.
- **Reviewing changed evidence.** Before a removal starts, the program sends changed exceptions
  to the estate architects at G1-P. If the release is already dark, choose **Retry checks** on
  the release hold to do the same. Architects can confirm an exception against the new evidence.
  They must explain any dismissal of a call matching only the contract name (for example,
  `purchase-orders` matching `orders`) or a review backlog in an otherwise mapped, unrelated
  repository. The decision records the listed gaps and reason. A new gap requires another review.
  The program checks again and requests fresh portfolio approvals without rebuilding the wave.
  No flags turn on from G1-P approval alone. Abort and resubmit if a migration must be added.

#### Connections

A workspace's **Connections** tab lists every tool, connected or not: GitHub, GitHub repo creation,
AWS, Jira, Lucid, Sentry and PagerDuty (`src/valxel_sdlc/connections.py`). Each row shows what
Valxel can reach, who connected it and when it last worked. Only admins connect and disconnect,
and every change is in the audit log.

**GitHub** connects by installing Valxel's two GitHub Apps from that tab, one after the other:
Delivery (code, pull requests, checks, alerts) and Provisioning (creating repos, used only by the
provisioning worker). An install can be on an org or on a person's own account, and a workspace
can have several. Valxel stores no GitHub secret for it: a connection is the installation's
record. To turn installs on, in each App's settings on GitHub:

1. Set the **Callback URL** to `<VALXEL_PUBLIC_URL>/api/connections/github/callback`, and tick
   **Request user authorization (OAuth) during installation** and **Redirect on update**.
2. Give Valxel the App's slug and OAuth client: `VALXEL_GITHUB_APP_SLUG`, `VALXEL_GITHUB_APP_CLIENT_ID`
   and `VALXEL_GITHUB_APP_CLIENT_SECRET`, and the same with `VALXEL_GITHUB_PROVISIONER_APP_` for
   Provisioning. Without the Delivery slug, agents' commits stay unsigned: Valxel signs only what
   it can tell its own App pushed.

How it behaves:
- **Each install is checked as the installer's own.** GitHub returns a code with the install, and
  Valxel exchanges it for that person's short-lived token. The installation must be one GitHub
  says they can see, and of the right App, or it isn't recorded. Without this, anyone could attach
  another customer's installation id to their own workspace. The token is used for those two reads
  and dropped.
- **Health.** Every hour, the Delivery App reads its installation. An uninstalled or suspended App
  turns the row to *Needs attention* and emails the workspace's admins once, with a Reconnect
  button on the page.
- **AWS** connects at go-live, with a CloudFormation stack the customer creates in their own account
  (`deploy/customer-stack.yaml`). In the AWS row the admin picks the mode and region, and **Open AWS
  to create the stack** opens the console's quick-create page with the stack's parameters filled in:
  the account the tool runs in, the workspace, the mode and the workspace's external ID. After creating it,
  they enter their account ID and Valxel assumes both roles to check them.

  The stack makes one role per job, each trusting only the tool's own role in its account
  (`VALXEL_AWS_PRINCIPAL_ARN`, a role in `VALXEL_AWS_ACCOUNT_ID`; the tool won't start the AWS
  connection without it), only with that external ID, and acting only on resources tagged
  `valxel:workspace`. No other role or person in the tool's account can assume them, even one that
  learns the external ID:
  - **Deploy, lite mode:** the products' VMs, reached over SSH with one-minute EC2 Instance Connect
    keys.
  - **Deploy, full mode:** the workspace's data planes (platform-foundation
    `tofu/stacks/product-plane-aws`): their network, keys, secrets, logs, DNS zone and EKS cluster,
    passing only the roles the stack makes. It creates no IAM: full mode also makes the planes' roles
    (cluster, nodes, flow logs, EBS CSI, DB logins, cert-manager, External Secrets, observability,
    telemetry), each trusting one AWS service or EKS Pod Identity, the planes' state bucket
    (`valxel-<workspace>-state-<account>`) and the workload boundary. Crossplane's own Pod Identity
    role builds the catalog services and a component's own role (`vx-*`, always under the boundary).
  - **Agents:** AWS's `ViewOnlyAccess` (metadata, never data), tags and costs.
  - **Grafana, optional:** with `VALXEL_GRAFANA_AWS_ROLE_ARN` set (the tools cluster's Grafana role, in
    `VALXEL_AWS_ACCOUNT_ID`), the link also fills in `GrafanaPrincipalArn`, and the stack makes
    `valxel-<workspace>-grafana-reader`: CloudWatch's metrics read, nothing else, trusting only that
    role, for the products' dashboards. Google Cloud and Azure have the same option
    (`VALXEL_GRAFANA_GCP_SERVICE_ACCOUNT`; `VALXEL_GRAFANA_AZURE_ISSUER` and `_SUBJECT`): Monitoring
    Viewer on the project, or a `valxel-grafana` identity with Monitoring Data Reader. The platform's
    tools clusters set these (platform-foundation docs/grafana.md).

  Valxel stores no AWS secret; sessions last 15 minutes. The hourly health check assumes the
  roles again, so a deleted stack shows within the hour, and reads the stack's version from its
  roles' tags: a stack made before the roles trusted only the tool's role, or a full-mode stack made
  before version 3 (no roles for data planes), shows "connect stack out of date" until the customer
  updates it (it keeps working meanwhile). A plane's build Job assumes the deploy role with the
  external ID from a Secret made for that run and deleted after it. Host the template where the
  console can read it and set `VALXEL_AWS_STACK_TEMPLATE_URL`.

  From version 6 the customer updates the stack by hand once more, and never again: each later
  version is a file in the workspace's cloud-access repository, approved in GitHub by the gate's
  approver, uploaded only by that repository's GitHub environment to the account's cloud-access
  bucket, and applied by `valxel cloud-access apply` (the provisioning worker) through the stack's
  updater role, which can make a change set only from that bucket and only as the stack's
  CloudFormation execution role. The stack also makes an IAM Access Analyzer, which flags any
  role someone outside the account can use. Setup and the four checks to run once in a test
  account: `deploy/cloud-access/README.md`. Approvers who sign in with something other than
  GitHub link their GitHub account once (`/api/me/github/link`, through the Delivery App's OAuth
  client: add `<base URL>/api/me/github/callback` to the App's callback URLs); an approval in
  GitHub counts only from a linked account.
- **Jira, Lucid, Sentry and PagerDuty** connect through the vendor's own consent screen
  (`src/valxel_sdlc/oauth_connections.py`). Whoever runs Valxel registers one OAuth client with
  each vendor, with the redirect URL `<VALXEL_PUBLIC_URL>/api/connections/oauth/callback`. For
  Sentry, register a public integration whose redirect URL is
  `<VALXEL_PUBLIC_URL>/api/connections/sentry/setup` instead. Then give Valxel each client's
  settings:
  - `VALXEL_JIRA_OAUTH_CLIENT_ID` and `VALXEL_JIRA_OAUTH_CLIENT_SECRET` (an Atlassian OAuth 2.0
    integration with Jira's `read:jira-work`, `write:jira-work` and `read:jira-user` scopes);
  - the same with `LUCID`, and with `PAGERDUTY` (a scoped OAuth app: incidents read and write,
    services read, users read; it uses PKCE);
  - `SENTRY`'s, plus `VALXEL_SENTRY_OAUTH_APP_SLUG`.

  A tool whose client isn't set shows as not set up. When an admin connects one, Valxel asks the
  vendor what the token reaches and records it (the Jira site, the Lucid user, the Sentry org, the
  PagerDuty account). The tokens go to the secret store, never the database, at
  `valxel/workspaces/<workspace>/<tool>/<account>`: AWS Secrets Manager, or files under
  `VALXEL_SECRETS_DIR`. With `VALXEL_SECRET_STORE=env`, as on a laptop, they stay in memory until
  Valxel restarts.

  Valxel renews a token in the five minutes before it expires. Atlassian's refresh tokens work only
  once, so a renewal holds a lock and reads the store again first, and if the vendor refuses a
  refresh token another process has already spent, Valxel goes on with the newest one. The hourly
  health check renews tokens when due and makes the same read as at connect time. A revoked
  connection turns to *Needs attention*. Disconnecting deletes the tokens; the vendor's side is the
  customer's to revoke.
- **Features wait.** A self-serve workspace's feature (any made from the Workspaces page, except
  self-hosted ones) waits before architecture and build until GitHub reaches its product's org and
  repos ("Waiting for: connect GitHub (farm-field-api isn't in the GitHub App's repos)"). It carries
  on by itself once connected. Workspaces set up by hand, with the Apps installed in their orgs,
  never wait.

An existing deployment's workspaces have no owner yet. Give each one from the command line:

```bash
DATABASE_URL=... valxel workspaces owner wrkspc-shared --github asha
DATABASE_URL=... valxel workspaces list
```

#### Sign-up and plans

Someone signed in with no workspace and no products lands on **Set up Valxel** (`/start`,
`web/src/pages/Start.tsx`). It takes about 10 minutes, in three steps:

1. **Workspace.** The founder names it and becomes its owner, in every approver group. It's made on
   the free self-hosted plan (`src/valxel_sdlc/billing.py`), the only plan offered: other plans in
   the code are hidden until there's a decision on them (`VALXEL_PLANS`, default `self-hosted`).
2. **GitHub.** The founder installs the Delivery App, then the repo-creation App, or skips the
   second and creates repos by hand. Each install comes back to the wizard. Someone without a
   GitHub organization gets a guided step first: make a free personal account, then a free
   organization, then come back.
3. **First product.** The founder describes the idea in the intake conversation. Its inception
   runs as any other, but its gates go to the workspace's own Product group (`group:<workspace>/product`),
   which includes the founder, rather than the platform's product council. The registry line it
   proposes puts the product in that workspace. Only admins of a self-serve workspace start
   products this way. Elsewhere it stays the council's starters.

Nothing is charged: the free plan has no card, no trial and no billing note. The workspace's
billing view (`GET /api/workspaces/<id>/billing`) shows its plan, and a plan that isn't offered
can't be chosen or switched to.

Anyone signed in can create a new workspace (`POST /api/workspaces`) and becomes its owner.
Self-hosted deployments that use only GitHub teams work exactly as before: with no members,
nothing changes.

Run as many replicas as you like behind one load balancer, all on the same Postgres
(`src/valxel_sdlc/cluster.py`). Nothing routes a person back to the same replica:

- **One run per feature.** The replica that moves a feature, incident, release or initiative on
  holds its Postgres advisory lock while it runs. Another replica asked to move it on at the same
  time answers that it is still running, and every replica shows it as running. A replica that
  dies lets go with its connection; one that loses its lock connection stops before the next step.
- **Picked up after a crash.** A replica that dies mid-step (a crash, an out-of-memory kill, a
  deploy) leaves the thread at its last checkpoint, and work it had queued but not started is
  visible to the others. The watcher resumes such threads from their checkpoint within a minute
  (`engine_parts/recovery.py`), the step that was cut off running again from its start. A thread
  restarted 3 times from the same step (`VALXEL_RUN_RECOVERY_LIMIT`) is stopped with an error
  instead. A thread that stopped on an error stays stopped until someone presses Resume on its
  page (`POST /api/features/{id}/resume`); resuming can't skip a gate. Queued work counts as
  dropped after `VALXEL_RUN_QUEUE_STALE_S` (900 s).
- **One watcher.** Every replica starts the watcher; only the one holding its lock polls CI and
  OpenChoreo and runs the daily inventory and hourly cost review. If it goes, another takes over on
  its next tick.
- **The watcher's jobs tell you when they stop working** (`src/valxel_sdlc/watcher_jobs.py`). Each
  housekeeping job (inventories, outcomes, upkeep, costs, receipts, connections, transcripts, change-set
  environments, crash recovery) logs its failures with their traceback, counts them per job in the
  shared notes (`watcher-job:<name>`: last success and failure, failures in a row and in all, the
  error's type), and a failed daily job is retried hourly. A job without a success for 26 hours logs
  `watcher job <name> stale` at error level and tells the operator (below), then again daily while
  it stays stale, and once more when it recovers. `GET /api/healthz/watcher` lists stale jobs
  for monitoring (not for probes: it reads the shared notes).
- **The operator hears about the tool.** The watcher's jobs, the health check (`metrics.Checker`:
  the API's 5xx ratio, failed agent sessions, the oldest queued run, the audit backlog, every few
  minutes) and safe mode reach the tool's operator on every channel that is set, each on its own:
  `VALXEL_NOTIFY_WEBHOOK` (a Slack or Teams incoming webhook), `VALXEL_OPERATOR_PAGERDUTY_KEY` (a
  PagerDuty Events API v2 integration key: one alert per problem, resolved when the tool says it's
  over; health problems are critical) and `VALXEL_OPERATOR_EMAIL` (addresses, comma-separated,
  through the SMTP settings). Keep them in the tool's secret (`sdlc/env` on a platform-foundation
  tools cluster). None set: the log lines are all there is. These are the tool's own problems,
  apart from products' on-call (`VALXEL_PAGERDUTY_ROUTING_KEYS`). When the tool itself is down
  and can't say so, the cloud says it: platform-foundation's heartbeats (docs/heartbeats.md there)
  write a log line a minute for each platform component that answers its health check (the tool,
  Grafana, the collectors, Langfuse, the observer), and a cloud alarm per component emails the
  stack's `operator_emails` when its line stops for 10 minutes (a PagerDuty service's email
  integration address pages). The tool passes `VALXEL_OPERATOR_EMAIL` to every product plane it
  builds for the same alarms there; connect stacks from before version 5 lack the AWS permissions
  for them, and the tool asks for the update.
- **The gates rule stays in place.** Daily, `check_gates_rules` reads each lane repo's
  default-branch rules and checks they still require `valxel/gates`, pinned to the platform's GitHub
  App. A repo that drifted becomes a sev2 security signal for its product (resolved once the rule is
  back): without the rule, anyone with write access can merge around the gates. The delivery App can
  read rules but not change them, so the tool asks the provisioning worker to put the rule back
  (`standards_upkeep.py`); `valxel repos apply --repo <org/repo>` does the same by hand.
- **Every repo stays on the standards.** `standards_sweep` (daily) and GitHub's rule and settings
  events ask the provisioning worker to reconcile each managed repo with `config/repos.yaml`;
  `managed_files` (every 15 minutes) merges the pull requests that bring the managed workflows
  back, when they're exactly the platform's copy. Subscribe the Provisioning App to the
  **Repository ruleset**, **Branch protection rule** and **Repository** events, with the same
  webhook URL and secret as the Delivery App. See [the product teams guide](product-teams.md)
  for what's fixed, what's left to a person, and how to pause the merges.
- **Asked once.** Post-deploy, acceptance and rollout runs the tool asks GitHub for are claimed in
  a table first, so two replicas never both ask.
- **Shared.** Live updates go through Postgres NOTIFY to every replica's browsers; intake chats,
  a thread's last error and its tracker sync error are in tables.

Without a database (development) everything is in memory: run one process.

### Tenant isolation in the database

Every workspace (customer) shares the tool's database, so a query that forgot to filter by product
would show one customer another's work. Postgres row-level security makes the database refuse it
(`src/valxel_sdlc/tenancy.py`). Set `VALXEL_TENANCY=rls`; strict mode requires it.

- **Each connection states whose rows it may see,** set from the work it does when it leaves the
  pool: a request, the workspaces of every product the signed-in person may see; a feature's run,
  its own workspace, whoever started it; the watcher, daily jobs, the CLI and startup, the platform
  (all). A connection that states nothing sees nothing.
- **Each table has a policy:** by product (usage, costs, changes, signals, findings, eval cases and
  the rest), by thread (LangGraph's checkpoints, notes, work items: the feature index records each
  thread's workspace), by workspace column, by owner (intake chats, which have no product yet) or
  platform only (signals that matched no product). The claims and provisioning queue hold keys and
  plumbing, not customer content, and stay open.
- **The tool's login must not bypass it.** Postgres never applies row-level security to a superuser
  or a role with `BYPASSRLS`, so connect as an ordinary role that owns the tables. The policies are
  forced, so the owner is held to them too. With `VALXEL_TENANCY=rls`, startup checks the login and
  strict mode refuses one that bypasses it.
- **Files are held to the same scope.** A thread's documents, session transcripts and attachments
  are kept in its workspace's folder, `VALXEL_ARTIFACT_DIR/<workspace>/<thread>/` (the platform's own
  threads in `_platform/`). With `VALXEL_TENANCY=rls`, every read and write checks the current scope
  as the policies do: a request or run touches only its own workspaces' folders, the platform all of
  them, and no scope none; a stored reference that points outside its thread's folder is refused.
  Shared storage (the ReadWriteMany volume every API and worker pod mounts) holds every
  workspace's files, so this check is what keeps them apart.
- **What it doesn't cover:** for the strongest separation, a regulated product can have an install
  of its own ([install guide](self-hosted.md)).

## Tracing and the audit trail (VX-8, VX-15)

The templates give every product the same instrumentation:

| | How | Where |
| --- | --- | --- |
| Traces | OpenTelemetry, exported over OTLP to the data plane's collector; incoming `traceparent` is honored and passed on, so one trace runs from the browser through services, agents, MCP servers and the LLM gateway. Agent spans follow the GenAI conventions and never carry prompt or result text. | every template |
| Logs | JSON with `trace.id` and `span.id` | every template |
| Audit | Who did what to which records, as CloudEvents (`valxel.audit.v1`) on the product's Kafka audit topic. A request whose record Kafka doesn't acknowledge fails. | service, agent, MCP server, LLM gateway |
| Audit store | `ss-audit-sink` copies the topic into an append-only, hash-chained Postgres table (one consumer group) and archives it to object storage under Object Lock (another), so neither destination holds up the other; `audit-sink verify` checks the chain and `restore` rebuilds Postgres from the archive. | each product's runtime |

The pipeline holds designs and builds to it. In PHI and payments products an HLD that changes a
repo users reach must have an `## Audit` section naming its audited actions
(`- consent.read: consent`); coders are told to publish those records, reviewers to check them,
and the build fails its check if an action the HLD names appears in no task.

### From one trace id to every store

Every signal carries the same W3C trace id, so the tool can point to each store that holds one:
`GET /api/traces/{trace_id}?product=PAY&env=production&version=<service.version>` returns
links to the request in the cloud's trace view (X-Ray takes its own `1-xxxxxxxx-...` form, which
the tool converts), its logs, the agent's trace in the product cluster's MLflow and its errors in
GlitchTip, filled in from where the product's environment runs (config/telemetry.yaml
`trace_links`). A link whose values aren't known is left out; consoles that can't take a query in
their address get the query to paste. With `version` (the image the trace's spans name), it also
returns the features whose releases put that image there, with the commit and the agent sessions
that wrote it: deployments record the image they put in place. The tool doesn't read the stores;
it knows where the id is.

A triage session's span names the product traces of the incident it looked at
(`valxel.incident_trace_ids`), so the tool's Langfuse leads from the session to each request.

**Triage reads the incident's own requests.** For up to three trace ids the incident's signals
carry (those most signals share first), triage gets a brief before it reasons
(`ops/trace_evidence.py`):

- the request's spans, from OpenChoreo's observer (`query_trace_spans`, `get_span_details`): where
  it failed (the deepest erroring span, with its status message), the slowest hop, and the agent's
  steps (`invoke_agent`, `execute_tool`, ...). Of a span's attributes only structural ones are kept
  (route, method, status code, error type, database or messaging system, model, tool name), never
  bodies, prompts or people's details;
- the image that was running (`service.version`), and the release, feature and commit that put it
  there, so the cause names the change actually running;
- the request's own log lines (the observer's logs, searched for the trace id);
- each error report's exception type and innermost in-app frames from GlitchTip, and its message
  only for products whose data class is `general`.

All of it reaches the agent wrapped as untrusted, like the logs. Saved eval cases keep the request
logs only for `general` products, as for the other logs. What can't be read (a trace sampled out or
not indexed yet, no observer, no GlitchTip address) is said in the brief, and triage goes on from
the rest.

### The product's file for the platform

At the product gate the tool opens a "Telemetry for <PRODUCT>" pull request in the infrastructure
repo (`VALXEL_INFRA_REPO`) with the product's file, `gitops/apps/grafana/products/<PRODUCT>.json`:
its OpenChoreo project, its planes' accounts, and its data class from the registry, the one
reviewed with its architecture. That file gives the product its Grafana organization and decides
whether its agents' prompts reach MLflow (only `general`). The tool runs the platform's own
generator (`scripts/grafana-products.py`, from the repo's default branch, in a scratch directory
with no credentials) and commits its outputs with the file, so the platform's CI passes as it is.
On Azure Grafana reads each plane's Azure Monitor workspace, which the plane's build makes: the
tool opens the pull request once both planes are built, with each workspace's query endpoint (found
as `valxel-agents`) and, when the connect template made Grafana an identity there, the tenant and
`valxel-grafana`'s client ID. The template prints that client ID (`grafanaClientId`) with the
others, and the tool checks it is the template's for this workspace before keeping it.

## Support: Grafana and MLflow through the tool

A product's dashboards (Grafana) and its agents' traces (MLflow) open
from its **Support** page in the tool, each in a new window. The tool is their only sign-in: it
acts as an OpenID Connect provider for them alone (`src/valxel_sdlc/web/oidc_provider.py`), and a
sign-in is for the one product chosen on the page. Opening Grafana or MLflow directly is refused
with a pointer to the Support page.

| Who | Grafana (the product's organization) | MLflow (agent traces) |
| --- | --- | --- |
| The product's members (anyone who may see it) | Viewer | only if in a granted group |
| The workspace's **Support** group (every workspace has one) | Viewer, for every product in the workspace | only if in a granted group |
| The workspace's admins and owners | Editor | only if in a granted group |

There is one MLflow per cluster. Products that share their workspace's clusters share its MLflow
(one on nonprod, one on prod); a product with clusters of its own (always for PHI and payments) has
its own. Agent traces can hold prompts and tool data, so nobody opens an MLflow until a workspace
admin ticks the groups allowed, on a product's Support page: for a shared MLflow that grant is the
workspace's and covers every product sharing it (the page lists them); for a product's own, the
product's (versioned and audited, `support.set`). Inside a shared MLflow, traces are filtered by product.
Each sign-in is checked against the workspace as it is then, and recorded in its audit
(`support.signin`, granted or not).

**Logs and request traces** are read on the same page, in the tool itself, through each
environment's OpenChoreo observer (the same reads as incident triage): a component's log lines for a
window, optionally containing some text or a trace id, and one request's spans by trace id with
where it failed and its slowest hop. Every read is pinned to the product's own OpenChoreo namespace,
project, components and environments, so products on a shared cluster stay apart, and the platform
never reads the cloud's log stores itself. Who reads what:

| Who | Request traces (hops, timings, status, routes) | Log lines |
| --- | --- | --- |
| Members and the Support group | yes | yes when the product's data class is `general`; otherwise only the groups granted agent traces |

Span attributes are limited to the structural ones triage keeps, and an error's message is left out
unless the data class is `general`. Each read is recorded in the audit (`support.logs`,
`support.trace`), without its contents.

A product's Grafana dashboard links here: each panel opens the Support page at the same
component, environment and time window, and reads those logs (`/support?product=&component=&env=&from=&to=`,
epoch milliseconds; `trace=` opens a request's trace instead).

Configure the provider with:

- `VALXEL_OIDC_ISSUER`: `<VALXEL_PUBLIC_URL>/api/oidc` (discovery at `/.well-known/openid-configuration`).
- `VALXEL_OIDC_SIGNING_KEY`: a PEM private key, RSA (RS256) or P-256 (ES256). The key id is its
  thumbprint, so a new key publishes a new id; Grafana and oauth2-proxy read the JWKS.
- `VALXEL_OIDC_CLIENTS`: a JSON list, one entry per client, each with one exact redirect URI and
  the SHA-256 of its secret:
  `[{"id": "grafana", "secret_sha256": "…", "redirect_uri": "https://grafana.example.com/login/generic_oauth", "kind": "grafana"},
  {"id": "mlflow-acme-prod", "secret_sha256": "…", "redirect_uri": "https://mlflow.acme-prod.example.com/oauth2/callback", "kind": "mlflow", "cluster": "acme-prod"}]`:
  one MLflow client per cluster, named by the cluster (the workspace's shared pair, or a product's own).
  The Google Cloud and Azure planes the tool builds need no entry: each one's MLflow is the client
  `mlflow-<plane>`, its secret derived from the signing key and handed to the plane stack when the
  tool builds it (`dataplanes.mlflow_signin_secret`), its redirect `mlflow.<plane>.<VALXEL_PLANE_DOMAIN>`.
  A new signing key changes those secrets: delete each plane's build Job so the next product gate
  applies it again.
- `VALXEL_GRAFANA_URL` and `VALXEL_MLFLOW_URL` (a template, `https://mlflow.{cluster}.example.com`:
  the platform puts each cluster's MLflow at `mlflow.<that cluster's domain>`) for the links. A
  plane the tool built answers at `mlflow.<plane>.<VALXEL_PLANE_DOMAIN>` whatever the template says.

Codes are single use, last 60 seconds and require PKCE (S256); tokens last 5 minutes. Grafana and
oauth2-proxy keep their own sessions and renew them with refresh tokens, and every renewal asks
again: is the tool session it came from still good (not signed out or revoked), and may the
person still open this product? If not, the renewal is refused (audited `support.refresh`) and
their Grafana or MLflow session ends. Refresh tokens are used once and replaced; a used one
presented again ends its whole line. A line lasts at most 8 hours, never past its tool session. Grafana maps the `groups` claim
(`<PRODUCT>/<Viewer|Editor>`) to its organizations; oauth2-proxy in front of each cluster's MLflow
allows only `mlflow:<cluster>`. The platform side is in `platform-foundation` (`docs/grafana.md`, `docs/mlflow.md`).

## Security model (VX-17)

Every request carries two checked identities: the calling workload, proven by the mesh (Istio
ambient mTLS), and the person or service it acts for, as a token from the product's Keycloak realm
issued for the product. `valxel-platform/platform-security` generates each product's realm and mesh
policies from one spec.

| Component | Template | What it enforces |
| --- | --- | --- |
| BFF (`bff`) | `template-bff` (Spring Cloud Gateway) | The only internet-facing component for a web app: OIDC sign-in with PKCE, tokens kept in the Redis session, `__Host-SESSION` cookie, `/api/**` relayed with the person's token, CSRF and Origin checks |
| Web app (`consumer`) | `template-web` | No tokens in the browser; same origin through the BFF; project-visible only; security headers on every page |
| Service (`provider`) | `template-service` | Issuer, keys, expiry and the product audience; `@PreAuthorize` on every endpoint (the build fails otherwise); record-level `AccessPolicy`; forward inside the product, token exchange across trust boundaries |
| Agent (`agent`) | `template-agent` | Token exchange per MCP server for the person behind each step (the approver for approved changes); no fixed tokens; people's tokens never stored. Deployed as the platform's `agent` component type: no Kubernetes token in the pod, read-only file system, non-root with no capabilities, network only to the LLM gateway, MCP servers, database and event brokers, and gVisor for PHI and payments products (`isolation` in config/repos.yaml) |
| MCP server (`mcp-server`) | `template-mcp-server` | Audience and a scope per tool; audit on behalf of the person |
| API edge (`api-edge`) | `template-api-edge` (Spring Cloud Gateway) | The partners' only entry: client-credentials tokens for the edge's audience, a scope per route, quotas by plan, every refusal audited; routes only to the services the design names |
| Realtime gateway (`realtime`) | `template-realtime` | Streams only through the BFF; tenant and principals from the token; a message goes only to callers holding one of its readers; streams end when the token expires |
| Public site (`site`) | `template-site` (Next.js) | No sign-in or personal data; a CSP with a nonce per request; reads the API as its own partner client, through the edge |
| Mobile app (`mobile`) | `template-mobile` (React Native, Expo) | A public client (PKCE in the system browser), tokens in the Keychain or Keystore, calls only through the BFF's `/mobile/api` route (bearer token, audience and minimum version checked there); PHI builds encrypt local data and block screenshots (VX-18) |

Designs declare exposure in an `## Endpoints` section, one line per component:
`- <org>/<repo>: <project|namespace|internal|external|none>[; calls <component>, ...]`. Only the BFF,
the API edge (partners, client credentials), a public site (no sign-in, no personal data) and a
connector or channel's webhooks may be `external` (anything else needs an ADR that says so), a web app never is, and every call
must name a component of the design or the product. A mobile app is `none` and calls only the
product's BFF. G4 approves it; the components' `workload.yaml`
and the product's mesh policies follow it. Coders and reviewers get their role's rules. A web app's
post-deploy tests run against the BFF's public URL.

## Supply chain: what goes into a build, and what may run

**Agent sessions never hold the tool's credentials** (`valxel_sdlc/sandbox.py`). Every session runs
with an allowlisted environment (its model's key, locale, telemetry; every other variable the tool
has is blanked, so the GitHub App key, database URL and webhook secrets aren't there), with every
hook off (`disableAllHooks`, so a repository's `.claude/settings.json` runs nothing), and with Read
denied on the tool's own files and secrets. Shell commands run in Claude Code's sandbox, reaching
only the package registries and GitHub (`config/egress.yaml`); Codex runs in its workspace-write
sandbox. npm, yarn and pnpm skip packages' install scripts. A coder works in its own checkout of its
one repository, cloned with a token the App mints for that repository alone with `contents: write`:
it can push its branch, and can't post the `valxel/gates` status, change settings or reach another
repository. Its folder is deleted when the session ends. `VALXEL_AGENT_ENV_PASS` names any other
variable a deployment's sessions need (e.g. `AWS_REGION` for Bedrock); `VALXEL_AGENT_SANDBOX_WEAKER=1`
uses Claude Code's weaker sandbox in containers that can't create user namespaces.

**In production, the API queues work and workers run it** (`valxel_sdlc/run_queue.py`,
`VALXEL_RUN_QUEUE=postgres`; strict mode requires it in live mode). Starting a feature, a gate
decision, a resume or a wait that ended is a row in `valxel_run_queue`; the API answers at once and
the page shows the thread running. `valxel worker` processes (`--concurrency`, default 4; `/healthz` on
`VALXEL_WORKER_PORT`, 8082) claim rows with `for update skip locked`, never a thread's later row
before its earlier one, and run each under the thread's advisory lock as before; the watcher runs in
them too, and API processes set `VALXEL_PROCESS=api` to run none. A worker renews its claims while it
runs; one that dies stops, and its rows are claimed again when the claim runs out
(`VALXEL_RUN_QUEUE_LEASE_S`, 120), at most `VALXEL_RUN_QUEUE_MAX_ATTEMPTS` (3) times. On SIGTERM a
worker stops claiming, gives runs under way `VALXEL_WORKER_DRAIN_S` (25) to finish and hands the rest
back, so a deploy doesn't count against them. A new feature's first state is its first checkpoint, so
its page shows it while it waits. Rows carry their workspace, under row-level security.

**Every step is safe to run twice.** A graph step is checkpointed when it ends, so a worker that
dies mid-step leaves the thread at the step's start, and the next run repeats the whole step. What a
step does elsewhere must therefore converge, or be asked once (`tests/test_repeat_safety.py`):

| What a step does | Run twice |
| --- | --- |
| Files, PRs, merges, repos, rulesets, branch protection (GitHub) | Converge: an unchanged file isn't committed, an open PR for the branch is reused, a merged PR isn't merged again |
| Deploy and promote (OpenChoreo) | Converge on "this environment runs this release" |
| Flags (Flipt) | Set to a value (on, off, a percentage), never toggled; flags are created with `ensure` |
| Workflows the tool starts (post-deploy, acceptance, screens, rollout checks, store releases) | Asked once per wait or attempt: a claim in `valxel_claims`, given back if the request fails |
| Production change log | One record per key, keyed by what happened (`<feature>:g6:<n>`, a rollout step, the reading that found a regression) |
| ServiceNow receipts | Found by correlation id before one is created; receipts lost with a stopped process are sent by the watcher's hourly catch-up |
| Pages (PagerDuty) | Deduplicated by key, and remembered as sent |
| Alerts sent while the tool was down | Cloud alarms wait in each plane's queue; Grafana and GlitchTip are caught up (below) |
| Work tracker items (Jira, OpenProject) | Found by the feature's label or marker before one is created. A comment posted just before a crash may appear twice |
| Email notices | Remembered as sent; one sent just before a crash may go twice |

**Cloud alarms wait for the tool.** Each data plane's alarms go to a queue in its own account,
project or subscription, which the watcher's `read_alarm_queues` job reads every 30 seconds with the
identity the tool already has there (`ops/alarm_queues.py`):

| Cloud | Where they wait | Kept | Read as |
| --- | --- | --- | --- |
| AWS | An SQS queue per region (`*sdlc-alarms`), filled by the plane's `AlarmRouting` | 14 days | `VALXEL_AWS_INVENTORY_ROLE` (platform-foundation's account baseline: receive and delete on `*sdlc-alarms`) |
| Google Cloud | The `valxel-sdlc-alarms` subscription on the plane's alarm topic | 7 days | The project's `valxel-agents` (`pubsub.subscriber` on that subscription only) |
| Azure | The `valxel-sdlc-alarms` event hub the plane's action group publishes to | 7 days | The subscription's `valxel-agents` (Data Receiver on that hub only) |

A message is acknowledged once recorded; one that can't be is read again. An alarm counts only if
it names the account it came from and a product that runs there.

**Grafana and GlitchTip are caught up** (`ops/catch_up.py`, the watcher's `catch_up_signals` job,
every five minutes; real work after a gap of 10 minutes or more, and hourly). They call the tool
directly: Grafana resends a firing alert but drops a resolution it couldn't deliver, and GlitchTip
tries once.

| Source | How the catch-up finds what it missed | Needs |
| --- | --- | --- |
| Grafana alerts | One the tool hasn't heard about within Grafana's repeat interval (4 hours) has cleared | Nothing: no Grafana credential |
| GlitchTip issues | After a gap only: unresolved production issues first seen during it | The product's API token (`VALXEL_GLITCHTIP_TOKENS`) |

What it opens or resolves carries the label `caught_up`. A source it can't read is skipped and
logged ("catch-up: … unreadable"), never taken as nothing firing. Not caught up yet: budget
alerts (the tool's own hourly cost review still sees overspend), and image vulnerability and threat
findings (Inspector, GuardDuty, Security Command Center, Defender).

**In production, each session runs in a sandbox of its own** (`valxel_sdlc/session_runner.py`,
`VALXEL_SESSION_EXECUTOR=kubernetes`; strict mode requires it in live mode). The tool claims a fresh
sandbox from the platform's warm pool (Agent Sandbox 1.0: a `SandboxClaim` on the `agent-session`
warm pool in `VALXEL_SESSION_NAMESPACE`, `VALXEL_SESSION_POOL`; it deletes itself at its shutdown time
should the tool not get to it), posts the session to the runner there (`valxel
session-runner`, the tool's own image) and deletes the claim when it answers. Only the session
crosses: its prompt and options, the feature's documents it reads, the repository and branch with a
token for that one repository (a coder) or read-only tokens for the repositories it reads (the
architect), its model credentials and telemetry settings, and an earlier transcript to resume. The
runner clones there, runs Claude Code, and returns the reply, usage, session id, skills loaded and
the transcript to keep; the coder pushes its branch from the sandbox. The tool's App key, database,
webhook secrets and other workspaces' files never reach it, and the tool no longer clones customer
code into its own container. The template, owned by the platform
(`platform-foundation/gitops/apps/agent-sessions`), runs it under gVisor with no service account
token, a read-only root, resource limits and a deadline, and network only to the package
registries, GitHub, the model provider and the telemetry collector. Codex runs there too, with a gateway session token as its only key (no provider key goes into a
sandbox), so with sandboxes on it needs the gateway. `local` (the default) runs sessions in the
tool's process, for development.

**A session's model credential is a short-lived gateway token, not the tool's key**
(`valxel_sdlc/gateway_sessions.py`; strict mode requires it in live mode). With
`VALXEL_LLM_GATEWAY_URL` and `VALXEL_LLM_GATEWAY_API_KEY` (a secret, through the secret store) set,
the tool mints a token from the LLM gateway (ss-llm-gateway, `POST /v1/sessions`) for each Claude Code
session and gives the session the gateway's address and the token instead of `ANTHROPIC_API_KEY`.
The token expires shortly after the session's own deadline, may spend no more than the session's cap,
may use only the session's model and `VALXEL_LLM_GATEWAY_SESSION_MODELS` (default `claude-haiku-*`,
for Claude Code's housekeeping), carries the feature's labels, and is minted for the feature's data
class, so a gateway set up for less refuses a PHI session. The tool revokes it when the session ends
and logs what it spent. If the gateway can't mint one, the session doesn't start (the provider counts
as unavailable, so the role's fallbacks apply). The tool's own caller entry in the gateway's policy
needs a `sessions` grant, and `data_classes` listing every class its products have.

**The tool's own model calls go through the gateway too.** With the gateway set, the Anthropic
provider calls it with the tool's gateway key: each call carries its labels and declares its data
class (`x-valxel-data-class`), and the gateway applies that class's rule (providers, redaction) and
audits it. The tool keeps its roles, fallbacks, budgets and ledger. The tool then needs no provider
key, and strict mode flags one left in its environment. Codex goes through the gateway too: its session gets a token capped at the role's budget, and calls
the gateway's Responses API as its provider. The gateway refuses its next call once the cap is
spent, which is the live dollar cap Codex has none of itself; the task then fails rather than
handing a fresh budget to a fallback. Codex roles count as available behind the gateway once
`VALXEL_LLM_GATEWAY_CODEX=on`, set when the gateway's policy has a provider and prices for Codex's
models (the gateway refuses sessions on unpriced models).

**Only images the platform's build signed run** (`platform/openchoreo/` in the platform governance
repo). The pipeline builds only merge commits that passed the gates. The build scans the image
(high and critical CVEs fail it), writes a CycloneDX SBOM, signs the image with a KMS key only the
workflow plane can use, and attests SLSA provenance naming the repository and commit; the suites
`container` and `provenance` are required for every product, so a build missing any step doesn't
reach an environment. Kyverno on every data plane admits only images signed by that key, with
provenance from one of the product's own repositories and an SBOM, and pins pods to the verified
digest.

**What a change adds is checked** (`valxel_sdlc/dependencies.py`, suite `new-dependencies`): each
package must exist in its registry (a name nobody publishes is a model's invention), be at least 30
days old (new names are where squatting happens) and carry an allowed license
(`config/dependencies.yaml`); an OpenSSF Scorecard under 3 is reported. Dependency manifests are
high-risk paths, so a change to them waits for a person at G5 in every product.

**Agent instructions are high-risk too.** Coder sessions load the checkout's `CLAUDE.md` and
`.claude/` as instructions, and other coding agents read their own files (`AGENTS.md`, `.mcp.json`,
Cursor and Copilot rules). An earlier agent pull request, or anyone with write access, could change
what the next session does. So a change to any of them, whether the plan named it or the pull
request just contains it, makes the change set `high`: a person approves it at G5, and the
feature's events say which files.

**Builds are pinned.** Template and tool workflows pin actions by commit; `supply-chain-pins` pins
Dockerfile base images to their digests and, in Gradle repos, writes `gradle.lockfile` and
`gradle/verification-metadata.xml`, refreshing both on Dependabot's pull requests. The tool's image
installs exactly `requirements.lock` (uv.lock's export, with hashes; CI fails when they differ),
checks the Codex download's checksum, and is scanned with an SBOM in CI.

**What already runs is rescanned.** ECR's enhanced scanning (Amazon Inspector, continuous) rescans
images whenever a CVE is published; an EventBridge rule on `Inspector2 Finding` sends findings to
`POST /api/signals/inspector` (Bearer the account's token, `valxel signals-token account <id>`). High and critical vulnerabilities in
running images open incidents for the component (critical with a fix: sev2), and a closed finding
resolves its signal.

**Threats in what runs are signals too.** With GuardDuty on in a data plane account (EKS Runtime
Monitoring for the clusters), a second EventBridge rule on `GuardDuty Finding` sends findings to the
same `POST /api/signals/inspector` with the same account token. High findings open sev2 incidents and
critical ones sev1; an EKS workload or ECS task names its component, and an archived finding resolves
its signal. Findings on an access key, a bucket or the account name no component: they are kept as
unmatched signals, with the reason, for someone to map. One sender alone never lets the tool act
by itself (`min_sources`), so a GuardDuty finding pages on-call rather than starting a rollback.

Google Cloud and Azure send their threats through the routes they already use. Security Command
Center's notification config takes threat findings (Container, Event and VM Threat Detection) beside
vulnerabilities: widen its filter to `findingClass="THREAT" OR findingClass="VULNERABILITY"`. A GKE
Pod's Deployment is the component. Defender for Cloud's workflow automation takes security alerts
(Defender for Containers, Servers) beside the image findings: add the alert trigger with high
severity. The AKS Deployment among the alert's entities is the component. Severities and the
unmatched rule are as for GuardDuty; Defender has no critical, so its alerts open sev2 incidents.

**On a full-mode plane none of this is set up by hand.** The plane's stacks route the findings into
its alarm queue, which the tool already reads with its own identity (`ops/alarm_queues.py`), so no
signals token is kept anywhere and a finding raised while the tool is down waits for it: on AWS the
AlarmRouting composition's EventBridge rules for Inspector and GuardDuty findings (platform-resources),
on Google Cloud a Security Command Center notification config publishing to the alarms topic, on
Azure Defender's continuous export to the alarms event hub as a trusted service (platform-foundation
`gcp-data-plane`, `azure-data-plane`). Findings read from a queue open incidents like the push
routes' and never go on the alarm board the release gate reads. Turning the detectors on (GuardDuty
Runtime Monitoring, Inspector, SCC Premium, Defender for Containers) costs money, so it is a
separate switch, off by default. The push routes above stay for lite mode and for wiring by hand.

## Models: more than one vendor

Every role in `sdlc-config/config/models.yaml` names a runtime and a model, so a stage's contract (its prompt
layers, its JSON reply, its caps) is the same whichever vendor runs it.

| Runtime | What runs | Models |
| --- | --- | --- |
| `claude_code` | Claude Agent SDK: an agent session in the checkout | Anthropic |
| `codex` | OpenAI's Codex CLI (`codex exec`): an agent session in the checkout | OpenAI, or an open-weight model behind an OpenAI-compatible Responses API (vLLM) |
| `generic` | one gateway call per task (documents, critiques, triage) | Anthropic, or any OpenAI-compatible chat API (`providers` in models.yaml) |

- **Fallbacks.** A role lists `fallback` roles. When its provider is rate limited, overloaded or
  unreachable, the same task goes to the next one that may see the product's data class. The
  coder falls back to Codex on OpenAI, then to the self-hosted model; for PHI and payment products
  only the self-hosted model is allowed. The ledger records which role did the work.
- **A second opinion.** The reviewer lists `second_opinion` roles. Another model family reads the
  same PR with the same instructions and reply format: OpenAI for general data, the self-hosted
  model for PHI and payments, never the model that did the review. It is advisory at first (shown
  beside the review in the build summary, with whether the two agree);
  `second_opinion_blocking: true` makes its blocking findings block the merge.
- **Optional vendors.** Roles used only as a fallback or second opinion turn off, with a warning,
  when their provider isn't configured (`OPENAI_API_KEY`, `VALXEL_SELFHOSTED_URL`) or their model
  has no price under `prices`. Every model that runs needs a price, so feature budgets hold
  whichever vendor does the work; self-hosted models are priced at zero (paid for as infrastructure).
- **Codex sessions** get the phase's skills, constitution, product and feature context first in
  the prompt (through stdin), then the task. Codex reads Claude-format plugins, so the same
  skills-only plugins are installed for it in the image (`/opt/valxel/codex-home`, a plugin
  marketplace over `/opt/valxel/plugins`); each session starts from a copy of that home, sees every
  plugin skill by name and reads one when it needs it, unless `on_demand` is off for the role or
  the config pins plugins other than the image's (plugin commands, such as
  `product-management:brainstorm`, reach it only through the pasted skills). Sessions reply with the stage's JSON schema
  (`--output-schema`), run sandboxed to the checkout with no approvals, stop at the role's
  `max_minutes`, and are costed from their token usage. Codex has no dollar cap of its own: a session
  that spent more than its cap is logged and the feature's budget check sees it. A provider that
  can't be reached is given up on after a few reconnects, so the next fallback gets the task.

## Modes

- **offline** (`VALXEL_MODE=stub`, the default): each phase returns deterministic output and the
  gateway simulates prompt caching (exact-prefix match at breakpoints, TTL refreshed on hits, isolated per workspace). Use
  `simulate_faults` on intake, for example `{"spec": 1, "build": 1}`, to exercise loops and
  escalations.
- **live**: `pip install -e ".[live]"`, then set `VALXEL_MODE=live` and `ANTHROPIC_API_KEY`. Roles
  with `runtime: claude_code` run through the Claude Agent SDK; others call the Claude API through
  the gateway. Skills come from the plugins in `VALXEL_SKILLS_DIR` (`<plugin>/skills/<skill>/SKILL.md`,
  or `<plugin>/commands/<skill>.md`). The image installs Anthropic's Product Management,
  Engineering and Design plugins ([knowledge-work-plugins](https://github.com/anthropics/knowledge-work-plugins),
  pinned by commit in `sdlc-config/config/plugins.yaml`) and ours, `plugins/valxel` (the critics' skills), at
  `/opt/valxel/plugins`, skills and commands only: `plugins/prepare.sh` leaves out each plugin's
  connectors (`.mcp.json`: Slack, Linear, Atlassian and others) and hooks, so an agent working on
  product code reaches no outside tool through a plugin. Live mode refuses to start while a skill a
  phase uses is missing; CI checks the pinned commit has them all. Live mode is not covered by the
  offline tests. Run it against a sandbox product first.

  **The plugin pin is config.** Moving `knowledge_work_plugins.ref` in `sdlc-config/config/plugins.yaml`
  changes every agent's instructions, so it goes the way a model or prompt change does: a pull
  request to the config repo, evaluated when its release is proposed (`release_evals.py`), and if wanted
  the canary. A config that pins a commit other than the image's (an eval run's candidate, the
  canary) gets its own copy at that commit, fetched once from GitHub and laid out by
  `plugins/prepare.sh` like the image's. The Dockerfile's `KNOWLEDGE_WORK_PLUGINS_REF` names the
  same commit (a test checks; CI builds with the config's), the image records it in
  `/opt/valxel/plugins/REF`, and strict mode warns when the two differ. The ref must be a full
  commit sha. Changes to our own plugin (`plugins/valxel`) ship with the tool and are not replayed.

  **Skills a session loads by itself.** Besides the skills its phase pastes in, a session sees
  every installed skill by name and may load one. `on_demand` in `sdlc-config/config/plugins.yaml` turns that
  off for the roles you list (for example the critic, so it judges against its checklist only).
  Whatever a session does load is recorded as `extra_skills`: on its ledger rows, on its trace
  (`valxel.extra_skills`), and in the feature's agent sessions, which G5 and G6 show.

  A Claude Code session starts from Claude Code's own system prompt (the `claude_code` preset:
  tool use, safety) with the layers L2-L5 appended: the phase's skills in full, the
  constitution, the product and the feature. It reads settings from the repository only
  (`setting_sources=["project"]`: the checkout's CLAUDE.md and `.claude/skills/`, nothing from
  the container's home), and loads every installed plugin unless `on_demand` is off for the role,
  so the agent can also pull in a skill the phase didn't list (it sees only names and descriptions
  until it uses one). The plugins carry skills and commands only, so they give the agent no
  connector, hook or other outside tool. Keep the appended layers under about
  120 KB: the SDK passes them as one process argument, and the runtime warns before the limit.

- **strict**: set `VALXEL_STRICT=1` in production. The switches above are independent, and some
  fall back quietly: a Jira, OpenProject or Lucid server without credentials runs as an offline
  stand-in, a product's flags run in memory, no `DATABASE_URL` keeps everything in memory. Strict
  mode refuses to start while any of them would, and lists each one: `VALXEL_MODE`,
  `VALXEL_DELIVERY`, `VALXEL_AUTH` and `VALXEL_GOVERNANCE_SOURCE` not live, no database, and per
  product a diagram or tracker without credentials, Flipt without its token, or ServiceNow without
  `VALXEL_SERVICENOW_AUTH_<ID>`. In live mode it also refuses secrets from the environment:
  `VALXEL_SECRET_STORE` must be `aws` or `files` (a secret manager's secrets mounted as one file
  each in `VALXEL_SECRETS_DIR`), and no secret may be left in the environment as well. Settings that
  aren't secrets but were kept in the same secret are read from the folder into the environment,
  with a warning naming them. What runs but can't be checked (a shared library that declares no
  package) is logged as a warning. `/api/healthz` reports `strict` (`valxel_sdlc/strict.py`).

## Connecting the integrations

Each integration is configuration. With its settings in place the tool uses the real system;
without them it keeps working offline, which strict mode refuses in production.

| Integration | Live, when configured | Offline | Interface |
| --- | --- | --- | --- |
| Product catalog | `PostgresCatalog` with `DATABASE_URL`; a mirror to the Backstage catalog in the OpenChoreo portal is still open | In memory | `integrations/catalog.py` |
| Packages | Release tags on GitHub; packages checked in GitHub Packages (`VALXEL_DELIVERY=live`) | In memory | `integrations/packages.py` |
| Feature flags | Each product's Flipt (`tools.flags` in product.yaml, `VALXEL_DELIVERY=live`) | In memory | `integrations/flags.py` |
| Phase documents | Agents in live mode; their output keeps the section structure the checks read | Deterministic templates | `agents/templates.py` |
| Build tasks | Coder agents in sandboxed containers, each with a checkout of one repo | Deterministic change notes | `runtime/claude_code.py` |

Have compliance counsel review the regulatory constitution articles.
