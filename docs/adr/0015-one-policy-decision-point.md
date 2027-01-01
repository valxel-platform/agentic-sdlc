# 0015. Configuration-driven authorization for the SDLC tool

Date: 2026-12-04
Status: Accepted 2026-12-04. Amendment accepted 2026-12-31 by Sunil Vallabhaneni.
Deciders: Sunil Vallabhaneni

## Context

Whether a person, an assistant or an agent session may do something is decided in many places,
each tested, none of them the whole answer (ADR 0008, fix 10):

- **Route handlers.** 53 refusals across 12 routers and `api/context.py`. The common ones are
  helpers: `role_in` and `admin_of` for workspace roles, `may_read`, `may_start`, `may_resume`
  and `may_touch` for products and features (`api/context.py`, `engine.py`), and `separation_for`
  for who may decide a gate (`engine.py`, `separation.py`).
- **Agents' tools.** `repo_roles.py` and `agent_tools.py` decide what a session may touch.
- **Assistants.** Scopes in `call_api` (fix 4) and grants (fix 5).
- **The kill switch.** `pause.py` (fix 8).
- **The last layer.** Row-level security in Postgres (`tenancy.py`), the gateway's session tokens,
  cloud IAM.

Nobody can answer "may this person, or this agent, do this here?" in one place. A new route can
forget its check, and reviewing the rules means reading the code. Fixes 4, 5 and 8 each added
checks the same way, which is the pattern to stop.

## Decision

**One function.** `authz.decide(subject, action, resource, context) -> Decision`:

- **subject:** a person, an assistant (with its scopes) or an agent session;
- **action:** a verb from a closed list, such as `feature.decide`, `workspace.pause` or `product.read`;
- **resource:** a typed reference: a workspace, product, feature or gate;
- **result:** allow or deny, a reason, and obligations the caller must meet, such as "needs a sign-in
  within the hour", "needs a passkey" or "another approver than the author".

### Amendment accepted 2026-12-31

[Approval record](https://github.com/valxel-platform/agentic-sdlc/pull/461#issuecomment-8273127615).
Product templates share the four policy responsibilities, decision contract and test approach.
They keep their own policies and evaluator. Enforcement and deployment require separate approval.

Keep the decision interface and replace per-action Python functions with versioned configuration.
This decision covers the Valxel SDLC tool. No Keycloak Authorization Services, external decision
service or additional identity stack is required. Existing sign-in providers establish identity.
Customer-generated applications have their own authorization architecture.

| Responsibility | In this draft | Required before enforcement |
| --- | --- | --- |
| Policy administration point (PAP) | Review changes to [policy.json](../../src/valxel_sdlc/authz/policy.json) in Git. Package the approved revision with the tool. | Protect policy changes with independent approval, CI decision comparisons and rollback rehearsal. |
| Policy information point (PIP) | Subject and resource adapters supply facts to [facts.py](../../src/valxel_sdlc/authz/facts.py). | Bind tenant, resource, delegation and action to authoritative stores. Reject stale or missing required facts. |
| Policy decision point (PDP) | [rules.py](../../src/valxel_sdlc/authz/rules.py) compiles one read-only table per process. The evaluator returns a decision and obligations. | Require resource type and actor constraints per action. Validate every action against the entry-point inventory. |
| Policy enforcement points (PEPs) | Existing checks still control access. Routes compare answers. | Enforce before reads, writes and dispatch, including MCP, A2A, workers and agent tools. Complete obligations before allowing access. |
| Audit | Shadow logs record action, actor kind, decision, agreement and policy revision with SHA-256. Disagreements also use the current audit sink. | Durably record decisions and obligation results with actor, delegate, tenant, resource, correlation ID and policy ID. Block privileged operations if evidence cannot be recorded. |

### Editing a policy

Each action has one permit expression. All other requests are denied by the PDP. For example,
changing workspace administration to owners only while retaining passkey authentication requires
editing its permit expression and description, incrementing the revision and updating decision tests.

```json
{"all": [{"workspace_roles": ["owner"]}, "strong"]}
```

Use nonempty all/any groups, server-derived facts, explicit role or kind lists, scope, workspace
group, sign-in age in seconds and existential product checks. No executable strings or arbitrary
imports. The compiler rejects duplicate keys, duplicate actions and unknown expressions as a unit.
An invalid bundle gives an empty decision table and an error. Shadow traffic still uses existing
checks. Block promotion on an invalid bundle, and roll back by redeploying the last reviewed artifact.
There is no live policy editing endpoint. Keep credentials, request bodies and raw claims out of audit.

### Delegation and rollout

For delegated calls require the intersection of the authenticated actor's authority, the verified
delegation, the user's current permission for the exact resource and tenant, and mandatory safety
controls. A successful scope check alone never grants data access. Resolve route requirements on
the server. Agent sessions are excluded from this first bundle pending dedicated session policies.
Machine callbacks must retain their separate identity checks. Keep pause, revocation, human-only
gates and separation of duties mandatory even when a configurable rule permits an action.

The product.start policy permits recognized workspace roles above viewer. A member of the
product's organization without a workspace role may also start work. An explicit viewer or
unknown role stays denied even with organization membership. Review development sign-ins without
memberships and clock tolerance for future sign-in times before rollout. Review viewer
resume/sync, outcome entry, trace administration and inception brief access separately. Existing
behavior captured for comparison is not approval to enforce it.

**What stays where it is.** Row-level security and cloud IAM remain the last layer: `decide` is the
first layer, not a replacement for them. The gateway's and the git broker's per-session
credentials stay as they are.

**A staged move, so nothing that works today breaks:**

1. **Inventory:** every decision made today, as a table of action, rule and file. It becomes the
   rules' first version.
2. **Shadow mode:** routes call `decide` beside their existing checks and log every disagreement
   (`authz.disagree`), acting only on the existing check, for two weeks of real traffic.
3. **Enforce only after independent review of coverage, obligations, audit and every difference:**
   routes use `decide` alone, and the scattered checks are removed. A CI test lists
   every route and fails if one doesn't call `decide`.
4. **ADR 0008 as tests:** each threat row with an authorization control becomes a case against
   `decide`: the wrong person, the wrong workspace, an expired sign-in, a read-only assistant, a
   paused workspace.

## Alternatives

- **Cedar.** A typed policy language with an analyzer that can prove properties of a policy set.
  It's the strongest option for review by people outside the code. It adds a second language and
  a schema to keep in step with the stores, and every rule here needs data from those stores
  (membership, separation, sign-in time), which Cedar takes as entities the caller assembles. Worth
  revisiting if customers ask to write their own policies.
- **OPA with Rego.** Widely used, but a separate process or a WASM build in a single deployable
  (ADR 0005), and a language few contributors read fluently.
- **Leave it as it is, and add a route-coverage test.** That catches a forgotten check, but not a
  wrong one, and the rules stay unreadable in one place.

## Consequences

- One place to read, test and review who may do what; each new route needs a rule before it can
  merge.
- Shadow mode doubles the checks for its two weeks, and its disagreement log has to be read.
- A policy-only change needs a reviewed deployment. Adding a new fact or operator needs code and tests.
- Revisit Cedar if policies become customer-editable.
