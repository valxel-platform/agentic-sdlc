"""The observability MCP's runtime publisher (valxel-obs runtime --push): who it is, and its one permission.

The publisher sends what it saw in live traffic straight to Estate Mapper, never through the tool. The tool only
says it may: the publisher's pod shows the cluster's short-lived token for its own service account, and gets a
4-minute token that can publish to one workspace and do nothing else. The chart's `observabilityMcp.publishers`
says which service account publishes for which workspace; a request never names the workspace."""

from __future__ import annotations

import json
import os
from typing import Any
from urllib.parse import urlsplit

from .estate_mapper import ISSUER_ENV

AUDIENCE = "urn:valxel:sdlc:estate-publisher"  # the chart projects the pod's token for this and nothing else
PUBLISHERS_ENV = "VALXEL_ESTATE_MAPPER_PUBLISHERS"  # {"system:serviceaccount:<namespace>:<name>": "<workspace>"}


def publishers() -> dict[str, str]:
    return json.loads(os.environ.get(PUBLISHERS_ENV) or "{}")


def public(host: str) -> bool:
    """Whether a request came in by the tool's public address. The gateway routes by that name, so one from
    outside always carries it; the publishers call the tool's in-cluster name."""
    return host == urlsplit(os.environ.get(ISSUER_ENV, "")).hostname


def identify(authorization: str, known: dict[str, str], kube: Any) -> str:
    """The known service account whose token this is, as the cluster's API says, or ''."""
    token = authorization.removeprefix("Bearer ").strip()
    if not token:
        return ""
    got = kube._call("POST", "/apis/authentication.k8s.io/v1/tokenreviews", {
        "apiVersion": "authentication.k8s.io/v1", "kind": "TokenReview",
        "spec": {"token": token, "audiences": [AUDIENCE]}}) or {}
    status = got.get("status") or {}
    who = (status.get("user") or {}).get("username", "")
    return who if status.get("authenticated") and AUDIENCE in (status.get("audiences") or []) and who in known else ""
