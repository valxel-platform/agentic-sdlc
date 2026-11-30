"""The AWS adapters against a real account (ADR 0010, CP-133): the nightly cloud-conformance workflow
runs this in the sandbox non-production account (platform-foundation tofu/live/aws-sandbox), signed
in as its gh-nightly role through GitHub's OIDC token. Skipped anywhere else.

VALXEL_AWS_LIVE=1, AWS_REGION, VALXEL_AWS_CONFORMANCE_KEY (an RSA 2048 sign-only KMS key's ARN),
VALXEL_AWS_CONFORMANCE_BUCKET (Object Lock on, KMS encryption) and VALXEL_AWS_SANDBOX_ACCOUNT. The
role may make and use secrets named conformance-* only."""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from valxel_sdlc.cloud import conformance

pytestmark = pytest.mark.skipif(os.environ.get("VALXEL_AWS_LIVE") != "1", reason="the nightly job's own")


def _client(service: str):
    import boto3

    return boto3.client(service, region_name=os.environ["AWS_REGION"])


def test_secrets_manager():
    from valxel_sdlc.cloud.aws.secrets import AwsSecretsManagerStore
    from valxel_sdlc.secret_ring import secret_id

    client = _client("secretsmanager")
    prefix = f"conformance-{uuid.uuid4().hex[:8]}"
    store = AwsSecretsManagerStore(prefix=prefix, client=client, ttl=0)
    made: set[str] = set()

    def rotate(name: str, value: str) -> None:
        sid = secret_id(name, prefix)
        if sid in made:
            client.put_secret_value(SecretId=sid, SecretString=value)
        else:
            client.create_secret(Name=sid, SecretString=value, Tags=[{"Key": "valxel:kind", "Value": "conformance"}])
            made.add(sid)

    try:
        assert conformance.secret_store(store, set_value=rotate) == []
    finally:
        for sid in made:
            client.delete_secret(SecretId=sid, ForceDeleteWithoutRecovery=True)


def test_kms_signing():
    from cryptography.hazmat.primitives import serialization

    from valxel_sdlc.cloud.aws.signing import KmsSigner

    key = os.environ["VALXEL_AWS_CONFORMANCE_KEY"]
    kms = _client("kms")
    der = kms.get_public_key(KeyId=key)["PublicKey"]
    pem = serialization.load_der_public_key(der).public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    assert conformance.signer(KmsSigner(key, client=kms), public_pem=pem) == []


def test_s3_locked_objects():
    """Compliance-mode locks for a day; the bucket's lifecycle clears them after three."""
    from valxel_sdlc.cloud.aws.storage import S3Immutable

    store = S3Immutable(os.environ["VALXEL_AWS_CONFORMANCE_BUCKET"], s3=_client("s3"))
    assert conformance.immutable_store(store, prefix=f"conformance/{uuid.uuid4().hex[:8]}/") == []


def test_cost_explorer_answers():
    """CP-204 in the sandbox account: the query runs, and a day's rows have the shape. Needs member
    accounts allowed Cost Explorer (the management account's Cost Management preferences)."""
    from valxel_sdlc.cloud.aws.costs import CostExplorerSource

    end = datetime.now(UTC)
    rows = CostExplorerSource(client=_client("ce")).cloud_costs_daily(
        product_id="CONFORMANCE", account=os.environ["VALXEL_AWS_SANDBOX_ACCOUNT"],
        start=end - timedelta(days=3), end=end)
    assert all({"day", "service", "feature_id", "usd"} <= set(r) for r in rows)


def test_tagging_api_answers():
    """CP-205: the inventory query runs in the sandbox account, with the job's own role."""
    from valxel_sdlc.cloud.aws.inventory import AwsTags

    region = os.environ["AWS_REGION"]
    got = AwsTags(client_for=lambda account, r: _client("resourcegroupstaggingapi")).tagged(
        product_id="conformance", account=os.environ["VALXEL_AWS_SANDBOX_ACCOUNT"], region=region)
    assert all(r["arn"] for r in got)
