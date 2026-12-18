"""What a product offers to its own designs and its workspace: templates and services of its own.

The platform's templates and catalog serve every product. A product can add its own, for what is
specific to it or not yet worth the platform's: a template for a kind of component (built on a
platform role, with that role's capabilities) or a cloud service it provisions with a module of its
own, with the platform's guarantees written out. It declares them in `offerings.yaml` in its
governance repo, changed by reviewed pull request like the rest of its governance:

    templates:
      - kind: claims-adjudicator           # what designs call it: '(new: event-worker as claims-adjudicator)'
        base: event-worker                 # the platform role it's built on
        repo: acme-clinic/cln-template-adjudicator
        use_for: adjudicating claims against plan rules, with an audit trail of each decision
        not_for: payments
        data_classes: [phi]
    services:
      - service: opensearch                # what designs call it: '- <name>: new opensearch'
        module: acme-clinic/cln-infra-modules//opensearch
        use_for: full-text search with facets
        data_classes: [general, phi]
        security: ...; audit: ...; observability: ...; metrics: ...; cost: ...

Who sees it (workspaces don't see each other): the product's own designs, and those of the other
products in its workspace, for their data class. Never another workspace's: across workspaces,
only what the platform adopts into its own templates and catalog.
"""

from __future__ import annotations

import logging
import re

import yaml

log = logging.getLogger(__name__)

FILE = "offerings.yaml"
GUARANTEES = ("security", "audit", "observability", "metrics", "cost")
_KIND = re.compile(r"^[a-z][a-z0-9-]{1,60}$")
_REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+$")


class OfferingsError(ValueError):
    pass


def load(text: str, data_classes: tuple[str, ...] = ("general", "payments", "phi")) -> dict:
    """Parse and check a product's offerings.yaml: {templates: [...], services: [...]}."""
    from .repo_roles import ROLES

    raw = yaml.safe_load(text or "") or {}
    if not isinstance(raw, dict):
        raise OfferingsError(f"{FILE} must be a mapping with 'templates' and 'services'")
    problems: list[str] = []
    templates = [_template(t, data_classes, problems, ROLES) for t in raw.get("templates") or []]
    services = []
    for s in raw.get("services") or []:
        name = str(s.get("service", ""))
        if not _KIND.match(name):
            problems.append(f"service {name!r}: the cloud service's name, lowercase words joined by '-'")
        if not s.get("module"):
            problems.append(f"service {name}: the OpenTofu module that provisions it ('module:')")
        missing = [g for g in GUARANTEES if not s.get(g)]
        if missing:
            problems.append(f"service {name}: say how it keeps the platform's guarantees: {', '.join(missing)}")
        services.append(_common(s, name, data_classes, problems)
                        | {"service": name, "module": s.get("module")} | {g: str(s.get(g, "")) for g in GUARANTEES})
    if problems:
        raise OfferingsError(f"{FILE}: " + "; ".join(problems))
    return {"templates": templates, "services": services}


def _template(t: dict, data_classes, problems: list[str], roles) -> dict:
    kind = str(t.get("kind", ""))
    if not _KIND.match(kind):
        problems.append(f"template kind {kind!r}: lowercase words joined by '-'")
    if t.get("base") not in roles:
        problems.append(f"template {kind}: base {t.get('base')!r} isn't a platform role")
    if not _REPO.match(str(t.get("repo", ""))):
        problems.append(f"template {kind}: repo must be <org>/<repo>")
    return _common(t, kind, data_classes, problems) | {"base": t.get("base"), "repo": t.get("repo")}


def _common(item: dict, name: str, data_classes, problems: list[str]) -> dict:
    if not item.get("use_for"):
        problems.append(f"{name}: say what it's for ('use_for:')")
    classes = [str(c) for c in item.get("data_classes") or []]
    if not classes or any(c not in data_classes for c in classes):
        problems.append(f"{name}: data_classes from {list(data_classes)}")
    return {"kind": name, "use_for": str(item.get("use_for", "")), "not_for": str(item.get("not_for", "")),
            "data_classes": classes}


def available(services, product_id: str) -> dict:
    """The offerings this product's designs may use: its own and its workspace's, for its data class.
    Each carries its owner. Read at each governance repo's head, like design knowledge."""
    settings = services.settings
    me = settings.entry(product_id)
    data_class = me.data_class
    out: dict = {"templates": [], "services": []}
    for entry in settings.registry.values():
        if entry.product_id != product_id and (not me.workspace or entry.workspace != me.workspace):
            continue  # workspaces don't see each other
        offered = _read(services, entry)
        for key in ("templates", "services"):
            out[key] += [o | {"owner": entry.product_id} for o in offered[key] if data_class in o["data_classes"]]
    return out


def _read(services, entry) -> dict:
    g, src = entry.governance, services.governance.source
    try:
        return load(src.read(g.org, g.repo, FILE, src.resolve(g.org, g.repo, g.ref), optional=True) or "")
    except Exception as exc:  # noqa: BLE001 - another product's broken file doesn't stop this design
        log.warning("%s/%s %s: %s", g.org, g.repo, FILE, exc)
        return {"templates": [], "services": []}


def template_for(offers: dict, kind: str, base: str) -> dict | None:
    """The offered template a new kind of component starts from, if one is offered on the same base."""
    return next((t for t in offers.get("templates", []) if t["kind"] == kind and t["base"] == base), None)


def service_for(offers: dict, service: str) -> dict | None:
    return next((s for s in offers.get("services", []) if s["service"] == service), None)


def render(offers: dict, product_id: str) -> str:
    """The architect's view: what it may build on before proposing anything new."""
    if not offers.get("templates") and not offers.get("services"):
        return ""
    lines = ["Offered in this product and its workspace (look here after the platform's templates and catalog, "
             "before proposing anything new):"]
    for t in offers["templates"]:
        who = "this product" if t["owner"] == product_id else t["owner"]
        lines.append(f"- template '{t['kind']}' ({who}, on {t['base']}): {t['use_for']}"
                     + (f"; not for {t['not_for']}" if t["not_for"] else "")
                     + f". Use it as '(new: {t['base']} as {t['kind']})': the repo starts from {t['repo']}.")
    for s in offers["services"]:
        who = "this product" if s["owner"] == product_id else s["owner"]
        lines.append(f"- service '{s['service']}' ({who}): {s['use_for']}"
                     + (f"; not for {s['not_for']}" if s["not_for"] else "")
                     + f". Use it as '- <name>: new {s['service']}': its module ({s['module']}) and its "
                       "guarantees come with it.")
    return "\n".join(lines)
