"""The grader's feed (ADR 0018, T-202): the cases the tool captured and labelled, read-only, in the
order they were written, so a label reaches the grader as well as the first capture. The grader keeps
its cursor: down for a while, it falls behind and catches up, and misses nothing still kept.

The bearer is derived from VALXEL_GRADER_KEY (64 hex characters, from the secret store; the grader's
mount names the file), which only the tool and the grader hold; without it the route isn't there.
Network policy lets only the grader reach it, as for the egress proxy's /internal/sessions/ended.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import urllib.request

PATH = "/internal/grader/cases"
LIMIT = 200


def key(env=None) -> bytes:
    e = env if env is not None else os.environ
    f = e.get("VALXEL_GRADER_KEY_FILE", "")
    if f:
        with open(f, encoding="utf-8") as fh:
            raw = fh.read().strip()
    else:
        from ..secret_ring import current

        raw = (current("VALXEL_GRADER_KEY", e) or "").strip()
    try:
        k = bytes.fromhex(raw)
    except ValueError:
        return b""
    return k if len(k) == 32 else b""


def token(k: bytes) -> str:
    return hmac.new(k, b"valxel grader feed v1", hashlib.sha256).hexdigest()


def allowed(header: str, k: bytes) -> bool:
    got = header.removeprefix("Bearer ").strip()
    return bool(k) and hmac.compare_digest(got.encode(), token(k).encode())


def page(store, after: int, limit: int = LIMIT) -> dict:
    cases, cursor = store.since(max(0, int(after)), max(1, min(int(limit), LIMIT)))
    return {"cases": [c.as_dict() for c in cases], "cursor": cursor}


def fetch(base_url: str, after: int, k: bytes, opener=urllib.request.urlopen) -> dict:
    """One page from the tool, as the grader reads it."""
    url = f"{base_url.rstrip('/')}{PATH}?after={int(after)}"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token(k)}"})  # noqa: S310 - the tool's own URL
    with opener(req, timeout=30) as r:
        return json.loads(r.read())


def propose(base_url: str, proposals: list[dict], k: bytes, opener=urllib.request.urlopen) -> list[str]:
    """Flag cases for the tool's owners (/internal/grader/proposals); the ids the tool took."""
    url = f"{base_url.rstrip('/')}/internal/grader/proposals"
    req = urllib.request.Request(url, data=json.dumps({"proposals": proposals}).encode(), method="POST",  # noqa: S310
                                 headers={"Authorization": f"Bearer {token(k)}", "Content-Type": "application/json"})
    with opener(req, timeout=30) as r:
        return list(json.loads(r.read()).get("flagged") or [])


def floors(base_url: str, below: dict[str, float], k: bytes, opener=urllib.request.urlopen) -> None:
    """Tell the tool which products' critics are below their floor (/internal/grader/floors); {} clears it."""
    url = f"{base_url.rstrip('/')}/internal/grader/floors"
    req = urllib.request.Request(url, data=json.dumps({"below": below}).encode(), method="POST",  # noqa: S310
                                 headers={"Authorization": f"Bearer {token(k)}", "Content-Type": "application/json"})
    with opener(req, timeout=30):
        pass


def requests(base_url: str, k: bytes, opener=urllib.request.urlopen) -> list[dict]:
    """What the tool asks of the grader (/internal/grader/requests)."""
    req = urllib.request.Request(f"{base_url.rstrip('/')}/internal/grader/requests",  # noqa: S310
                                 headers={"Authorization": f"Bearer {token(k)}"})
    with opener(req, timeout=30) as r:
        return list(json.loads(r.read()).get("requests") or [])


def result(base_url: str, req_id: str, result: dict, k: bytes, opener=urllib.request.urlopen) -> bool:
    """A request's result, for the tool to act on (/internal/grader/results)."""
    req = urllib.request.Request(f"{base_url.rstrip('/')}/internal/grader/results", method="POST",  # noqa: S310
                                 data=json.dumps({"id": req_id, "result": result}).encode(),
                                 headers={"Authorization": f"Bearer {token(k)}", "Content-Type": "application/json"})
    with opener(req, timeout=30) as r:
        return bool(json.loads(r.read()).get("taken"))
