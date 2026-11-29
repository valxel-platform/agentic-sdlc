"""The Azure adapters against a real subscription (ADR 0010, CP-122): the nightly cloud-conformance
workflow runs this with the sandbox non-production subscription's settings (platform-foundation
tofu/live/azure-sandbox). Skipped anywhere else.

VALXEL_AZURE_LIVE=1, AZURE_SUBSCRIPTION_ID, VALXEL_AZURE_CONFORMANCE_VAULT (https://<vault>.vault.azure.net,
RBAC, purge protection on), VALXEL_AZURE_CONFORMANCE_KEY (an RSA 2048 key's version,
https://<vault>.vault.azure.net/keys/signing/<version>) and VALXEL_AZURE_CONFORMANCE_CONTAINER
(https://<account>.blob.core.windows.net/<container>, version-level immutability on). Signed in as
the nightly identity through GitHub's OIDC token (azure/login): DefaultAzureCredential finds it."""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from valxel_sdlc.cloud import conformance

pytestmark = pytest.mark.skipif(os.environ.get("VALXEL_AZURE_LIVE") != "1", reason="the nightly job's own")

ARM_SCOPE = "https://management.azure.com/.default"


class _OwnToken:
    """The adapters' connect.token(subscription, role), with the job's own credentials: in the
    sandbox, the nightly identity reads the subscription it was granted, no connection needed."""

    def __init__(self) -> None:
        from valxel_sdlc.cloud.azure import credential

        self.cred = credential()

    def token(self, subscription: str, role: str) -> str:
        return self.cred.get_token(ARM_SCOPE).token


def test_key_vault_secrets():
    from valxel_sdlc.cloud.azure.secrets import AzureSecretStore, _client, kv_name
    from valxel_sdlc.secret_ring import secret_id

    vault = os.environ["VALXEL_AZURE_CONFORMANCE_VAULT"]
    client = _client(vault, None)
    prefix = f"conformance-{uuid.uuid4().hex[:8]}"
    store = AzureSecretStore(vault_url=vault, prefix=prefix, client=client, ttl=0)
    made: set[str] = set()

    def rotate(name: str, value: str) -> None:
        kv = kv_name(secret_id(name, prefix))
        client.set_secret(kv, value, tags={"valxel-kind": "conformance"})
        made.add(kv)

    try:
        assert conformance.secret_store(store, set_value=rotate) == []
    finally:
        # Purge protection keeps them soft-deleted for the vault's retention (7 days), then they go.
        for kv in made:
            client.begin_delete_secret(kv).wait()


def test_key_vault_signing():
    from azure.keyvault.keys import KeyClient
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicNumbers

    from valxel_sdlc.cloud.azure import credential
    from valxel_sdlc.cloud.azure.signing import AzureKeyVaultSigner

    key_id = os.environ["VALXEL_AZURE_CONFORMANCE_KEY"]
    vault, _, rest = key_id.partition("/keys/")
    name, _, version = rest.partition("/")
    jwk = KeyClient(vault_url=vault, credential=credential()).get_key(name, version).key
    public = RSAPublicNumbers(int.from_bytes(jwk.e, "big"), int.from_bytes(jwk.n, "big")).public_key()
    pem = public.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    assert conformance.signer(AzureKeyVaultSigner(key_id), public_pem=pem) == []


def test_blob_storage_locked_objects():
    from valxel_sdlc.cloud.azure.storage import AzureBlobImmutable

    account, _, container = os.environ["VALXEL_AZURE_CONFORMANCE_CONTAINER"].rpartition("/")
    store = AzureBlobImmutable(container, account_url=account)
    assert conformance.immutable_store(store, prefix=f"conformance/{uuid.uuid4().hex[:8]}/") == []


def test_cost_management_answers():
    """CP-204 against the sandbox subscription: the query runs, and a day's rows have the shape."""
    from valxel_sdlc.cloud.azure.costs import AzureCosts, cost_query

    src = AzureCosts(cost_query(_OwnToken()))
    end = datetime.now(UTC)
    rows = src.cloud_costs_daily(product_id="CONFORMANCE", account=os.environ["AZURE_SUBSCRIPTION_ID"],
                                 start=end - timedelta(days=3), end=end)
    assert all({"day", "service", "feature_id", "usd"} <= set(r) for r in rows)


def test_resource_graph_answers():
    """CP-205: the inventory query runs in the sandbox subscription."""
    from valxel_sdlc.cloud.azure.inventory import AzureResources, resource_graph

    got = AzureResources(resource_graph(_OwnToken())).resources(
        account=os.environ["AZURE_SUBSCRIPTION_ID"], product_id="conformance")
    assert all(r["id"] for r in got)
