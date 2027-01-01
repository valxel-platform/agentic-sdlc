"""Signing with a key the tool may never hold: the GitHub Apps' JWTs, and the tool's tokens for Estate Mapper.

A `Signer` signs bytes with RSASSA-PKCS1-v1_5 and SHA-256 (RS256, what GitHub requires):

    KmsSigner     AWS KMS, with the App key imported as a sign-only key: the key never leaves KMS,
                  so nothing that reads the tool's memory or files can take it.
    GcpKmsSigner  Cloud KMS, the same on Google Cloud (VALXEL_CLOUD=gcp): the *_KMS_KEY_ID settings
                  then name a key version, projects/.../cryptoKeyVersions/<n>.
    AzureKeyVaultSigner  Key Vault (an RSA-HSM key), the same on Azure (VALXEL_CLOUD=azure): the
                  *_KMS_KEY_ID settings name a key version, https://<vault>.vault.azure.net/keys/<k>/<v>.
    RsaKeySigner  a PEM key in memory, for laptops and small self-hosted installs.

Vault's Transit engine signs RS256 the same way: it would be
another `Signer` with `sign(message)`.

`github_app_signer(app=...)` picks one for each of the two GitHub Apps (valxel_sdlc.provision_queue):

    delivery     VALXEL_GITHUB_APP_ID with VALXEL_GITHUB_APP_KMS_KEY_ID (a KMS key id or ARN), else the
                 PEM VALXEL_GITHUB_APP_PRIVATE_KEY in the secret store, else the file
                 VALXEL_GITHUB_APP_PRIVATE_KEY_FILE
    provisioner  VALXEL_GITHUB_PROVISIONER_APP_ID with VALXEL_GITHUB_PROVISIONER_APP_KMS_KEY_ID, else
                 VALXEL_GITHUB_PROVISIONER_PRIVATE_KEY, else VALXEL_GITHUB_PROVISIONER_PRIVATE_KEY_FILE

`estate_mapper_signer()` is the same choice for the tokens Estate Mapper takes, with a key of its own:
VALXEL_ESTATE_MAPPER_KMS_KEY_ID, else VALXEL_ESTATE_MAPPER_PRIVATE_KEY, else its _FILE.
"""

from __future__ import annotations

import base64
import json
import os
from collections.abc import Mapping
from pathlib import Path

from .cloud.ports import Signer  # the port (ADR 0010)


class RsaKeySigner:
    def __init__(self, pem: str) -> None:
        from cryptography.hazmat.primitives import (
            serialization,  # pip install .[github]
        )

        self._key = serialization.load_pem_private_key(pem.encode(), password=None)

    def sign(self, message: bytes) -> bytes:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding

        return self._key.sign(message, padding.PKCS1v15(), hashes.SHA256())


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def jwt_rs256(claims: dict, signer: Signer) -> str:
    """A compact RS256 JWT, signed by `signer`."""
    head = _b64(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode())
    body = _b64(json.dumps(claims, separators=(",", ":")).encode())
    signing_input = f"{head}.{body}".encode()
    return f"{head}.{body}.{_b64(signer.sign(signing_input))}"


# The two GitHub Apps (valxel_sdlc.provision_queue): their settings' names.
APPS = {
    "delivery": "VALXEL_GITHUB_APP",
    "provisioner": "VALXEL_GITHUB_PROVISIONER_APP",
}


def _names(app: str) -> dict:
    base = APPS[app]
    key = base.replace("_APP", "") if app == "provisioner" else "VALXEL_GITHUB_APP"
    return {"id": f"{base}_ID", "kms": f"{base}_KMS_KEY_ID", "pem": f"{key}_PRIVATE_KEY",
            "file": f"{key}_PRIVATE_KEY_FILE"}


def github_app_configured(env: Mapping[str, str] | None = None, *, app: str = "delivery") -> bool:
    from .secret_ring import current

    env = env if env is not None else os.environ
    n = _names(app)
    return bool(env.get(n["id"])) and bool(env.get(n["kms"]) or env.get(n["file"]) or current(n["pem"], env))


def github_app_signer(env: Mapping[str, str] | None = None, *, app: str = "delivery") -> Signer:
    return _signer(_names(app), env, f"The {app} GitHub App")


def estate_mapper_signer(env: Mapping[str, str] | None = None) -> Signer:
    base = "VALXEL_ESTATE_MAPPER"
    return _signer({"kms": f"{base}_KMS_KEY_ID", "pem": f"{base}_PRIVATE_KEY", "file": f"{base}_PRIVATE_KEY_FILE"},
                   env, "Estate Mapper")


def _signer(n: dict, env: Mapping[str, str] | None, what: str) -> Signer:
    from .secret_ring import current

    env = env if env is not None else os.environ
    key_id = env.get(n["kms"], "")
    if key_id:
        from .cloud import provider

        if provider(env) == "gcp":
            from .cloud.gcp.signing import GcpKmsSigner

            return GcpKmsSigner(key_id)
        if provider(env) == "azure":
            from .cloud.azure.signing import AzureKeyVaultSigner

            return AzureKeyVaultSigner(key_id)
        from .cloud.aws import signing as aws

        return aws.KmsSigner(key_id, region=env.get("AWS_REGION", ""))
    pem = current(n["pem"], env)
    if not pem and env.get(n["file"]):
        pem = Path(env[n["file"]]).read_text()
    if not pem:
        raise RuntimeError(f"{what} needs {n['kms']}, {n['pem']} in the secret store, or {n['file']}")
    if "\n" not in pem and "\\n" in pem:  # one line in an env file (valxel dev github-apps)
        pem = pem.replace("\\n", "\n")
    return RsaKeySigner(pem)


def github_app_tokens(*, api: str, permissions: dict[str, str] | None = None, env: Mapping[str, str] | None = None,
                      app: str = "delivery"):
    """A GitHub App's token provider, signing with whichever signer is configured for it."""
    from .governance.sources import GitHubAppTokenProvider

    env = env if env is not None else os.environ
    return GitHubAppTokenProvider(env[_names(app)["id"]], github_app_signer(env, app=app), api=api,
                                  permissions=permissions)


def provisioner_key_reachable(env: Mapping[str, str] | None = None) -> list[str]:
    """Settings through which this process could sign for the Provisioning App."""
    from .secret_ring import current

    env = env if env is not None else os.environ
    n = _names("provisioner")
    out = [k for k in (n["kms"], n["file"]) if env.get(k)]
    try:
        if current(n["pem"], env):
            out.append(n["pem"])
    except Exception:
        pass  # the store refuses this process: as it should
    return out


def __getattr__(name: str):
    """Names that moved to valxel_sdlc.cloud.aws.signing (ADR 0010), still importable from here."""
    if name in ("KmsSigner",):
        from .cloud.aws import signing

        return getattr(signing, name)
    raise AttributeError(name)
