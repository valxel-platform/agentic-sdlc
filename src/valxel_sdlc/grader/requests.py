"""Work the tool asks of the grader (ADR 0018, T-208): nothing evaluates in the serving tool.

The tool queues a request in its notes; the grader fetches it with its bearer, does it on the eval
key in its own deployment, and posts the result; the tool acts on it with its own credentials:

  safe_mode    replay a product's tripped phases (drift.replay_scoped): the result is a safe-mode check
  governance   a product's governance pull request: its locked cases replayed with the base and the
               head commit, never on the cases its lessons came from; the result is the pull
               request's `valxel / product evals` status, which the tool posts with its App
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

NOTE = "grader:requests"
KINDS = ("safe_mode", "governance")
STATUS = "valxel / product evals"
MAX = 200


def enqueue(cluster, kind: str, **fields) -> dict:
    if kind not in KINDS:
        raise ValueError(kind)
    queue = list(cluster.get(NOTE) or [])
    req = {"id": uuid.uuid4().hex[:12], "kind": kind, "at": datetime.now(UTC).isoformat(), **fields}
    cluster.put(NOTE, [*queue, req][-MAX:])
    return req


def pending(cluster) -> list[dict]:
    return list(cluster.get(NOTE) or [])


def take(cluster, req_id: str) -> dict | None:
    """Remove a request once its result is in; None when it isn't queued (already done, or unknown)."""
    queue = list(cluster.get(NOTE) or [])
    got = next((r for r in queue if r["id"] == req_id), None)
    if got is not None:
        cluster.put(NOTE, [r for r in queue if r["id"] != req_id])
    return got
