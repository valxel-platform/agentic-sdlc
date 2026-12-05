# 0014. On Google Cloud, the tool reaches each workspace's projects as that workspace's own service account

Date: 2026-12-04
Status: Accepted
Deciders: Sunil Vallabhaneni

## Context

On AWS, each customer's connect roles require the workspace's external ID, so AWS itself refuses a
call made for workspace A into workspace B's account, whatever the tool's code does. Google Cloud
has no external ID. Today one service account, the tool's own (`VALXEL_GCP_SERVICE_ACCOUNT`), is
granted `roles/iam.serviceAccountTokenCreator` on the `valxel-deploy` and `valxel-agents` accounts
in every customer's project (`deploy/gcp-connect`). The only thing keeping workspace A's work out
of workspace B's project is the tool's code choosing the right project, plus a fingerprint check
of the account's description (`cloud/gcp/accounts.py`). A bug there, or an agent talked into
naming another project, and Google allows the call: the identity really has rights there (the
confused deputy; ADR 0008, fix 9).

Google can't know which workspace the tool is working for; it knows only the caller's identity.
So the caller's identity has to carry the workspace.

## Decision

**One service account per workspace**, in Valxel's own project: `vx-ws-<12 hex of sha256(workspace)>@<project>`,
labelled with the workspace. The connect template grants the customer's `valxel-deploy` and
`valxel-agents` accounts' token creator role to that account, and no other.

**Two impersonation hops**, done in one IAM Credentials call with `delegates`: the tool's own
identity → `vx-ws-…` (granted in Valxel's project) → the customer's `valxel-<job>` (granted by the
customer). Google checks each link: workspace B's account isn't on workspace A's accounts, so a
call for B into A's project is refused by Google, even with a bug in the tool.

**What Google can't check, the tool does in five places** (decision D9): the tool's own identity can
reach every `vx-ws-…`, so choosing the right one is code.

1. The workspace comes from the person's sign-in or the session, never from an agent or a request
   field.
2. The lookup of a workspace's connection runs under that workspace's row-level security.
3. One function names the account: `CloudAccounts.for_workspace(ws)`, from the workspace id alone;
   a test fails if other code builds or passes a service account name.
4. The customer's accounts carry the workspace's fingerprint (today's check), read back before a
   token is used; a mismatch refuses the token and alerts.
5. Sessions get only the final short-lived token, minted by the tool for their one workspace.

**Created on connect.** The tool makes the workspace's account when someone first connects Google
Cloud, through a provisioning job that alone holds `roles/iam.serviceAccountAdmin` on Valxel's
project (not the tool's pods), and grants the tool's identity token creator on it.

**Existing connections** keep working until the customer re-applies the connect template; the
hourly check marks them "connect template out of date" meanwhile.

**Limit.** Google allows 100 service accounts per project by default. That is about 100 connected
workspaces (customers), not products. Valxel asks Google for more at 50 (decision D4).

## Alternatives

- **Keep one account and rely on the fingerprint.** It's a real check, but in the tool's code: the
  thing that fails in a confused deputy. Google would still allow the call.
- **Per-workspace identities all the way** (decision D9's option): the code that makes cloud calls
  runs per workspace, in a namespace whose Kubernetes service account can impersonate only that
  workspace's `vx-ws-…`, so Google enforces the first hop too. It costs a namespace, a binding and
  workers per workspace. Kept as the next step, taken when a customer's contract or a regulator
  needs that isolation.
- **A Google project per workspace on Valxel's side.** The same isolation as per-workspace accounts,
  with far more to run (projects, billing links, quota) for no extra guarantee.

## Consequences

- Google enforces the boundary between customers on the second hop, as AWS does with external IDs.
- A provisioning job and its narrow role exist; account creation is one more step that can fail on
  connect, and it says so on the connections page.
- Every customer re-applies the connect template once.
- Revisit at 50 workspaces (the quota), and when per-workspace identities are asked for.
