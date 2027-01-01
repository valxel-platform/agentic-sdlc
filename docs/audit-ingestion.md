# Production audit ingestion for adoption services

[Audit A5](https://github.com/valxel-adoption/agents-whiteboard/issues/3) · Sunil approved the central API and the [Estate Mapper exception](https://github.com/valxel-platform/agentic-sdlc/pull/482#issuecomment-8273086684). Implementation and staging validation remain open.

## Decision

Estate Mapper and Observability MCP push to a common stateless collector API. The collector publishes directly to Kafka and returns success only after broker acknowledgement. Neither producer needs Kafka credentials. The API has no database or disk queue. The existing tool decision relay in [ADR 0008](adr/0008-threat-model-agent-plane.md) remains separate under A8.

```mermaid
flowchart TD
  M[Estate Mapper mutation] --> P[Committed pending row]
  P --> C[Audit Collector API]
  R[Mapper reads and MCP] --> C
  C --> K[Kafka audit topic]
  K --> D[Searchable audit database]
  K --> A[Immutable archive]
```

## Estate Mapper changes

In the same PostgreSQL transaction as each mutation, persist a pending row with the immutable event payload including source, event ID, operation ID, workspace, actor, action, record ID and original time. Cover repository removal, runtime ingestion and job state transitions. Roll back both writes if either fails. Repository deletion must leave the row intact without a cascading foreign key. It identifies the committed deletion even after the snapshot disappears.

After commit, send to the collector. A committed mutation can succeed during a collector outage. Mark its row sent only on a matching 202 acknowledgement. A background worker claims pending rows by status with bounded leases and retries with backoff and jitter. Reclaim abandoned leases. Never rely on a high-water cursor or rerun a mutation to recover a delivery. Reuse the same ID, time and content, including after a lost response. Alert on old pending rows and permanent refusals. Hold refused rows for intervention. Purge only sent rows after approximately 30 days from acknowledgement.

## Reads and operations without transactional state

Sensitive reads require an acknowledged access event before releasing data, including estate exports, sensitive MCP results and CLI file or stdout output. An access record means release was authorized, not that a client received the response. Record errors, denials and terminal outcomes separately. If acknowledgement is unavailable, defer required access. MCP uses direct acknowledgement without adding a database. A disconnected installation cannot claim central coverage.

Proposed for Sunil’s policy review before enabling exceptions: ordinary graph queries classified as non-sensitive may return after bounded retries with an independent delivery-failure alert. Until approved, require acknowledgement. An unclassified read is sensitive. A process crash can lose an in-memory outcome, so report unmatched operations as unknown. Do not claim exactly-once delivery.

## Collector and delivery contract

- Astra owns the proposed collector workload in agentic-sdlc and the two producer integrations. Deploy at least two collector replicas across failure domains per serving deployment. Use configured endpoints and topic bindings. Multi-region routing and failover remain separate under [whiteboard #8](https://github.com/valxel-adoption/agents-whiteboard/issues/8).
- Accept one validated `valxel.audit.v1` event per `POST /v1/audit/events` over TLS. Verify S5 service identity, audience and workspace permission. Bind source and workspace to verified context and keep the initiating actor distinct from the service. Require S6 caller identity before enabling shared MCP user attribution. Update ADR 0008 with the new entry point and trust boundaries in the implementation PR.
- Validate `data.details.workspace` and `data.details.operation_id` as nonempty bounded identifiers and `data.details.phase` as intent, access or outcome. Use distinct event IDs for distinct phases. Use the same Kafka key derived from workspace and operation ID for every phase of one operation. Exclude paths, queries, raw telemetry, tokens and exception text. Preserve payloads across delivery attempts.
- The server selects the topic. Give the collector its own producer principal limited to the audit topic and required idempotent writes. Use a long-lived idempotent producer with `acks=all`, replication factor 3 and minimum in-sync replicas 2. Bound concurrency, queue size and wait time. Await each delivery callback asynchronously without flushing unrelated requests.
- Return 202 with the event ID only after Kafka acknowledges that record. This confirms ingestion only. Reject invalid or unauthorized requests before publication. Signal overload with 429 and uncertain or failed delivery with 503. Retry transient failures with the original event identity.
- Claude owns downstream duplicate handling in [sink #37](https://github.com/valxel-shared-services/ss-audit-sink/pull/37). Preserve every delivery at distinct Kafka coordinates. Count identical events once per source and event ID in logical reports. Keep conflicting payloads visible and alert. Offset deduplication alone cannot cover resends after a lost acknowledgement.

## Rollout gates

1. Apply sink setup as the table owner, deploy and verify A12 and logical deduplication, then deploy [gateway #43](https://github.com/valxel-shared-services/ss-llm-gateway/pull/43). Hold producer traffic until exact repeats, conflicting content and distinct sources pass across restarts.
2. Verify collector identity, cross-workspace denial, schema, topic permissions, replica loss, unavailable brokers, queue saturation and lost acknowledgements. Check no early success or sensitive response on timeout.
3. Kill a Mapper worker after deletion commit and again after Kafka acknowledgement before marking sent. Verify recovery without repeating deletion, even with out-of-order commits. Test rollback, stale leases, pending alerts and sent-only cleanup. Exercise API, CLI and background paths.
4. Trace synthetic IDs through both consumers to the searchable database and locked archive. Monitor delivery failures, pending age, unmatched operations, consumer lag and archive freshness through O2 without event bodies. On regression stop expansion, keep consumers draining, retain pending rows and defer required reads.
