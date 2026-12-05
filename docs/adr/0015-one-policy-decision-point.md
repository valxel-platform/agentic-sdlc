# 0015. Who may do what is decided in one function, written as plain Python rules

Date: 2026-12-04
Status: Proposed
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

**Plain Python rules, not a policy language.** A module of small functions, one per action,
registered in a table (`authz/rules.py`). They read the same stores the routes read today. The
table, printed, is the policy for review (`valxel authz rules`).

**What stays where it is.** Row-level security and cloud IAM remain the last layer: `decide` is the
first layer, not a replacement for them. The gateway's and the git broker's per-session
credentials stay as they are.

**A staged move, so nothing that works today breaks:**

1. **Inventory:** every decision made today, as a table of action, rule and file. It becomes the
   rules' first version.
2. **Shadow mode:** routes call `decide` beside their existing checks and log every disagreement
   (`authz.disagree`), acting only on the existing check, for two weeks of real traffic.
3. **Enforce:** routes use `decide` alone, and the scattered checks are removed. A CI test lists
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
- The rules are Python, so the policy can't be changed without a release. That's intended for now.
- Revisit Cedar if policies become customer-editable.
