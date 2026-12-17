"""Where seeding and the test approver may run (ADR 0018, T-203).

The driver creates features from cases, seeds them at the phase a case tests, and decides their gates
as the case says people did. That's a way to decide a gate without a person, so it exists only in an
install the evals own and throw away: staging (its own cluster), the rehearsal and the drift job (a
database copy or an empty one). All three must hold, so one wrong setting isn't enough:

  VALXEL_EVAL_INSTALL   staging, rehearsal or drift: the install says it's one
  VALXEL_DELIVERY=stub  nothing reaches GitHub, OpenChoreo or a product's environment
  no audit sink         no VALXEL_AUDIT_SINK or VALXEL_AUDIT_KAFKA_BOOTSTRAP: nothing reaches the real
                        record, and no hash chain is anchored in its bucket (VALXEL_AUDIT_ANCHOR_BUCKET)

The serving install never sets the first; strict mode refuses to start one that does (strict.py).
"""

from __future__ import annotations

import os

INSTALLS = ("staging", "rehearsal", "drift")
TEST_APPROVER = "eval-test-approver"
DRIVER = "eval-driver"


def why_not(env=None) -> str:
    """'' when this install may seed and decide as the test approver; else why it may not."""
    e = env if env is not None else os.environ
    kind = e.get("VALXEL_EVAL_INSTALL", "")
    if kind not in INSTALLS:
        return "this isn't an eval install (VALXEL_EVAL_INSTALL)"
    if e.get("VALXEL_DELIVERY", "") != "stub":
        return f"an eval install delivers nothing: VALXEL_DELIVERY must be stub in the {kind} install"
    real = [n for n in ("VALXEL_AUDIT_SINK", "VALXEL_AUDIT_KAFKA_BOOTSTRAP", "VALXEL_AUDIT_ANCHOR_BUCKET") if e.get(n)]
    if real:
        return f"an eval install writes no real record: {', '.join(real)} is set"
    return ""


def allowed(env=None) -> bool:
    return not why_not(env)
