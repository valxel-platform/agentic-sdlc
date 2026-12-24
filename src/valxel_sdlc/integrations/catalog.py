"""Capability catalog: what has been built (live) and what is designed and in flight. In
production it can be mirrored to the Backstage catalog in the OpenChoreo portal; the pipeline's
own copy lives in the platform database."""

from __future__ import annotations

import threading
from typing import Protocol

NOT_CAPABILITIES = ("rules", "rules_withdrawn")


class CapabilityCatalog(Protocol):
    def lookup(self, product_id: str) -> list[dict]: ...
    # The business rules and terms approved with each feature's spec (knowledge/rules.py): entries of
    # their own, so the capability's changes through the pipeline never drop them.
    def rules(self, product_id: str) -> list[dict]: ...
    def register(self, capability: dict) -> dict: ...
    def with_pattern(self, kind: str) -> list[dict]: ...


class InMemoryCatalog:
    def __init__(self, seed: dict[str, list[dict]] | None = None) -> None:
        self._caps: dict[str, list[dict]] = {k: list(v) for k, v in (seed or {}).items()}
        self._lock = threading.Lock()

    def lookup(self, product_id: str) -> list[dict]:
        with self._lock:
            return [dict(c) for c in self._caps.get(product_id, []) if c.get("status") not in NOT_CAPABILITIES]

    def rules(self, product_id: str) -> list[dict]:
        with self._lock:
            return [dict(c) for c in self._caps.get(product_id, []) if c.get("status") == "rules"]

    def register(self, capability: dict) -> dict:
        with self._lock:
            caps = self._caps.setdefault(capability["product_id"], [])
            caps[:] = [c for c in caps if c["id"] != capability["id"]] + [dict(capability)]
            return dict(capability)

    def with_pattern(self, kind: str) -> list[dict]:
        """Designs, across products, with this new kind of component or self-provisioned service (patterns.py)."""
        with self._lock:
            return [dict(c) for caps in self._caps.values() for c in caps
                    if any(p.get("kind") == kind for p in c.get("patterns") or [])]


class PostgresCatalog:
    """The catalog in the platform database, so what was designed and released survives restarts."""

    DDL = (
        """CREATE TABLE IF NOT EXISTS valxel_capabilities (
             id TEXT PRIMARY KEY, product_id TEXT NOT NULL, status TEXT NOT NULL, data JSONB NOT NULL,
             updated_at TIMESTAMPTZ NOT NULL DEFAULT now())""",
        "CREATE INDEX IF NOT EXISTS valxel_capabilities_product ON valxel_capabilities (product_id)",
    )

    def __init__(self, pool) -> None:
        self.pool = pool
        with self.pool.connection() as conn:
            for statement in self.DDL:
                conn.execute(statement)

    def lookup(self, product_id: str) -> list[dict]:
        with self.pool.connection() as conn:
            rows = conn.execute("SELECT data FROM valxel_capabilities WHERE product_id = %s AND status <> ALL(%s) "
                                "ORDER BY updated_at", (product_id, list(NOT_CAPABILITIES))).fetchall()
        return [dict(r["data"]) for r in rows]

    def rules(self, product_id: str) -> list[dict]:
        with self.pool.connection() as conn:
            rows = conn.execute("SELECT data FROM valxel_capabilities WHERE product_id = %s AND status = 'rules' "
                                "ORDER BY updated_at", (product_id,)).fetchall()
        return [dict(r["data"]) for r in rows]

    def register(self, capability: dict) -> dict:
        import json

        with self.pool.connection() as conn:
            conn.execute(
                "INSERT INTO valxel_capabilities (id, product_id, status, data) VALUES (%s, %s, %s, %s::jsonb) "
                "ON CONFLICT (id) DO UPDATE SET status = EXCLUDED.status, data = EXCLUDED.data, updated_at = now()",
                (capability["id"], capability["product_id"], capability.get("status", "live"),
                 json.dumps(capability, default=str)))
        return dict(capability)

    def with_pattern(self, kind: str) -> list[dict]:
        import json

        with self.pool.connection() as conn:
            rows = conn.execute("SELECT data FROM valxel_capabilities WHERE data->'patterns' @> %s::jsonb",
                                (json.dumps([{"kind": kind}]),)).fetchall()
        return [dict(r["data"]) for r in rows]


def default_catalog() -> InMemoryCatalog:
    """Empty: capabilities enter the catalog when the pipeline approves a design (in flight) and
    releases it (live). Seed it only with capabilities that really exist."""
    return InMemoryCatalog()
