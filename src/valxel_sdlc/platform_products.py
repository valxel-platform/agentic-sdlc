"""A product's file in the platform's infrastructure repo, so its telemetry is kept apart and its data
class is the reviewed one (platform-foundation docs/grafana.md, docs/mlflow.md).

    gitops/apps/grafana/products/<PRODUCT>.json
        {"product", "project", "data_class", "planes": {"nonprod": {...}, "prod": {...}}}

The platform reads it for the product's Grafana organization and metrics reader, and for the data
class its agent traces get in MLflow (only `general` keeps prompts). The data class is the
registry's, the one reviewed with the product's architecture; nothing a product team or an app
says changes it.

The platform's generator (scripts/grafana-products.py) turns every product's file into what Grafana
and the collector read, and CI fails until they match. So the tool runs that same generator, the one
in the infrastructure repo's default branch, on the repo's product files plus this one, and commits
its outputs with the file: one pull request the platform's CI passes as it stands. The generator is
the platform's own code from the repo the tool deploys the platform from; it runs in a scratch
directory with no network or credentials, and only its outputs are kept.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

PRODUCTS_DIR = "gitops/apps/grafana/products"
GENERATOR = "scripts/grafana-products.py"
# What the generator writes. The data classes moved to product-telemetry/mlflow/ when every cloud got
# MLflow; an infrastructure repo from before writes them under aws/, and whichever it writes is kept.
OUTPUTS = ("gitops/apps/grafana/products.yaml", "gitops/apps/product-telemetry/mlflow/data-classes.yaml",
           "gitops/apps/product-telemetry/aws/data-classes.yaml")
PLANES = {"nonprod": "non_production", "prod": "production"}


class NotPossible(Exception):
    """The product's file can't be written yet; the message says why."""


def product_file(product_id: str, data_class: str, cloud: dict | None, workspace: str = "",
                 azure_plane: Callable[[str, str], dict] | None = None,
                 dashboards: list[dict] | None = None, alerts: list[dict] | None = None) -> dict:
    """The file for a product, from product.yaml's runtime.cloud (where each plane's account is). On
    AWS the workspace names the role Grafana reads metrics as there (valxel-<workspace>-grafana-reader,
    deploy/customer-stack.yaml); the platform's own products have none. On Azure `azure_plane(account,
    kind)` says where a plane's metrics are (azure_plane below); it raises NotPossible until they are.
    `dashboards` and `alerts`: the product's own, rendered from its G4 plan (ops/observability.py):
    the platform's sync puts the dashboards in its Product folder and runs the rules, which notify
    the tool's incident flow."""
    from .cloud import onboarding
    from .environments import names

    c = cloud or {}
    provider, region = c.get("provider", ""), c.get("region", "")
    accounts = onboarding.plane_accounts(c)
    if not data_class:
        raise NotPossible(f"{product_id} has no data class in the registry")
    planes = {plane: _plane(product_id, provider, region, account, key, azure_plane)
              for plane, key in PLANES.items() if (account := accounts.get(key, ""))}
    if not planes:
        raise NotPossible(f"{product_id}'s runtime.cloud has no accounts yet")
    out = {"product": product_id, "project": names(product_id)["project"], "data_class": data_class,
           "planes": planes}
    if workspace and provider == "aws":
        out["workspace"] = workspace
    if dashboards:
        out["dashboards"] = dashboards
    if alerts is not None:
        out["alerts"] = alerts
    return out


def _plane(product_id: str, provider: str, region: str, account: str, key: str,
           azure_plane: Callable[[str, str], dict] | None) -> dict:
    """Where Grafana reads one plane's metrics."""
    if provider == "aws":
        if not region:
            raise NotPossible(f"{product_id}'s runtime.cloud has no region")
        return {"account": account, "region": region}
    if provider == "gcp":
        return {"project": account}
    if provider == "azure":
        if azure_plane is None:
            raise NotPossible("Azure connections aren't set up on this Valxel: add the product's file by hand "
                              "(platform-foundation docs/grafana.md)")
        return azure_plane(account, key)
    raise NotPossible(f"{product_id}'s runtime.cloud has no provider")


def azure_plane(services, product_id: str, cloud: dict | None) -> Callable[[str, str], dict] | None:
    """Where Grafana reads an Azure plane's metrics: its Azure Monitor workspace's query endpoint (the
    workspace the plane's build made, named for the plane), and, when the subscription's connect
    template made Grafana an identity there, the tenant and that identity's client ID."""
    azure = getattr(getattr(services, "connections", None), "azure", None)
    if azure is None:
        return None
    from .dataplanes import plane_name
    from .product_metrics import NoStore, azure_query_endpoint

    def where(account: str, kind: str) -> dict:
        name = plane_name(product_id, kind, cloud)
        try:
            endpoint = azure_query_endpoint(account, name, azure.token(account, "agents"))
        except NoStore as exc:
            raise NotPossible(f"{name} isn't built yet ({exc}): the tool proposes the file once it is") from exc
        except RuntimeError as exc:  # no connection for the subscription
            raise NotPossible(str(exc)) from exc
        reach = azure.reach_of(account) or {}
        out = {"query_endpoint": endpoint}
        if reach.get("grafana_client_id") and reach.get("tenant"):
            out.update(tenant=reach["tenant"], client_id=reach["grafana_client_id"])
        return out

    return where


def current_g4(gh, repo: str, product_id: str) -> dict:
    """What G4 put in the product's file on the platform's main branch (its dashboards and alert
    rules), so a file proposed for another reason (a new plane) keeps them."""
    try:
        text = gh.get_file(repo=repo, path=f"{PRODUCTS_DIR}/{product_id}.json", ref="")
        got = (json.loads(text) or {}) if text else {}
    except (ValueError, AttributeError):
        return {}
    return {k: got[k] for k in ("dashboards", "alerts") if isinstance(got, dict) and k in got}


def render(gh, repo: str, mine: dict, *, timeout: int = 60) -> dict[str, str]:
    """The files to commit: the product's own and the generator's outputs as they change. Raises
    NotPossible when the repo has no generator, or it refuses the file (its message says why)."""
    script = gh.get_file(repo=repo, path=GENERATOR, ref="")
    if not script:
        raise NotPossible(f"{repo} has no {GENERATOR}: is it the platform's infrastructure repo?")
    name = f"{mine['product']}.json"
    text = json.dumps(mine, indent=2, sort_keys=True) + "\n"
    with tempfile.TemporaryDirectory(prefix="valxel-products-") as tmp:
        root = Path(tmp)
        (root / "scripts").mkdir()
        (root / GENERATOR).write_text(script)
        products = root / PRODUCTS_DIR
        products.mkdir(parents=True)
        for other in gh.list_dir(repo=repo, path=PRODUCTS_DIR, ref=""):
            if other.endswith(".json") and other != name:
                (products / other).write_text(gh.get_file(repo=repo, path=f"{PRODUCTS_DIR}/{other}", ref="") or "")
        (products / name).write_text(text)
        env = {"PATH": os.environ.get("PATH", ""), "HOME": tmp, "PYTHONDONTWRITEBYTECODE": "1"}
        done = subprocess.run([sys.executable, "-I", str(root / GENERATOR)], cwd=tmp, env=env,  # noqa: S603
                              capture_output=True, text=True, timeout=timeout, check=False)
        if done.returncode != 0:
            raise NotPossible(f"the platform's generator refused it: {(done.stderr or done.stdout).strip()[:500]}")
        out = {f"{PRODUCTS_DIR}/{name}": text}
        for path in OUTPUTS:
            made = root / path
            if made.exists() and made.read_text() != (gh.get_file(repo=repo, path=path, ref="") or ""):
                out[path] = made.read_text()
    return out


def propose(services, *, product_id: str, cloud: dict | None, infra_repo: str, thread_id: str = "",
            dashboards: list[dict] | None = None, alerts: list[dict] | None = None) -> dict:
    """Opens (or updates) the pull request with the product's file and the generator's outputs.
    `dashboards` and `alerts` replace the product's own (after G4); None keeps what its file has."""
    registry = getattr(getattr(services, "settings", None), "registry", None) or {}
    entry = registry.get(product_id)
    data_class = getattr(entry, "data_class", "") if entry is not None else ""
    if not infra_repo:
        return {"skipped": True, "why": "VALXEL_INFRA_REPO isn't set: add the product's file by hand (docs/grafana.md)"}
    try:
        if dashboards is None or alerts is None:
            kept = current_g4(services.github, infra_repo, product_id)
            dashboards = kept.get("dashboards") if dashboards is None else dashboards
            alerts = kept.get("alerts") if alerts is None else alerts
        files = render(services.github, infra_repo,
                       product_file(product_id, data_class, cloud, getattr(entry, "workspace", "") or "",
                                    azure_plane=azure_plane(services, product_id, cloud), dashboards=dashboards,
                                    alerts=alerts))
    except NotPossible as exc:
        return {"skipped": True, "why": str(exc)}
    gh, branch = services.github, f"valxel/observability-{product_id.lower()}"
    for path, text in files.items():
        gh.put_file(repo=infra_repo, branch=branch, path=path, content=text,
                    message=f"{thread_id or product_id}: {path}")
    pr = gh.open_pr(repo=infra_repo, branch=branch, title=f"Telemetry for {product_id}", files=sorted(files),
                    labels=["valxel", "inception"],
                    body=(f"{product_id}'s file for the platform: its Grafana organization and metrics reader, its "
                          f"reviewed data class ({data_class}) for its agent traces"
                          + (", and its dashboards and alert rules as approved at G4" if dashboards else "")
                          + ", with the platform generator's outputs (scripts/grafana-products.py), so CI passes "
                          "as it is."))
    return {"url": pr["url"], "repo": infra_repo, "files": sorted(files), "data_class": data_class}
