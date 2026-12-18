"""Repository roles. A role says what a repo is for, which template creates it, which checks
guard it and in which order a feature's changes to it merge and deploy (dependencies first).

  library     packages other repos use; no runtime
  provider    a service with a versioned API; changes records by publishing events to Kafka first
  event-worker  applies a product's events to a data store (Postgres, a search index), once and in order
  notifications  emails people through Amazon SES, by their preferences and quiet hours
              (template-notifications)
  webhooks    outbound webhooks: the product's messages to partners' URLs, signed per subscription,
              retried, only to public addresses (template-webhooks)
  ledger      the product's money: double-entry postings applied from events, append-only, balances
              as views; a transfer posts whole or not at all (template-ledger)
  search      a full-text index (Postgres) kept from the product's events; every query filtered by
              the caller's tenant and readers (template-search)
  knowledge   retrieval over the product's own records for its agents: an index kept from the
              product's events, searched as MCP tools, filtered by who is asking (valxel_sdlc.retrieval)
  reporting   the product's data contracts into reporting tables and filtered topics (template-reporting)
  transform   dbt models over reporting's tables into marts, run on a schedule and published only when
              every test, control total and data-class check passes; after the reporting repos whose
              tables it reads (template-transform, valxel_sdlc.pipelines)
  job         work that runs on a schedule and exits: a CronJob with a run lock, run history and
              catch-up after missed runs; job.yaml holds its schedule (valxel_sdlc.jobs)
  workflow    a durable business process (Temporal): steps that survive restarts, timers that wait
              days, compensation when a later step fails, and a person's decision as a signal
              (template-workflow)
  document-intake  takes documents from people: checked uploads (size, format by content, malware),
              fields read through the LLM gateway, a review queue (valxel_sdlc.documents)
  channel     people talk to the product over Slack, Teams, SMS or email: provider signatures,
              identity linking, consent and opt-out (valxel_sdlc.channels)
  connector   the only component that talks to a third party: signed webhooks in, allowlisted calls
              out, as data contracts on Kafka; integration.yaml holds what's allowed (valxel_sdlc.connectors)
  mcp-server  product capabilities as MCP tools (often over providers' APIs), for agents
  code-sandbox  runs code agents write, one fresh isolated sandbox per run, as the MCP tool run_code
              (valxel_sdlc.sandboxes)
  agent       a workflow agent: uses MCP tools, models through the LLM gateway, people approve changes
  realtime    live updates: the product's Kafka messages to browsers as Server-Sent Events, through
              the BFF, only to callers who may read them (template-realtime)
  consumer    a web app or other client of the APIs and agents
  bff         the product's backend-for-frontend: browser sign-in, server-side tokens, its only
              external endpoint for the web app and its mobile apps
  api-edge    the product's public API for partners: OAuth client credentials, scopes per route,
              quotas per plan, usage for billing; its one external endpoint (template-api-edge)
  site        a public, server-rendered site search engines index: storefront, marketing, docs
              (template-site, Next.js)
  sdk         the public API's client libraries (TypeScript, Python), generated from the edge's
              contract and published by tag (template-sdk)
  mobile      an iOS and Android app (React Native, Expo): released through the stores in stages,
              not deployed (valxel_sdlc.store)
  acceptance  the product's end-to-end tests across repos (one per product); runs after each deploy
"""

from __future__ import annotations

ROLES = ("library", "provider", "event-worker", "notifications", "webhooks", "ledger", "search", "knowledge",
         "reporting", "transform", "job", "workflow", "connector", "document-intake", "channel", "mcp-server",
         "code-sandbox", "agent", "realtime", "consumer", "bff", "api-edge", "site", "sdk", "mobile", "acceptance")
REPO_ORDER = {role: i for i, role in enumerate(ROLES)}
ROLE_PATTERN = "|".join(ROLES)
