"""Repeating designs become templates, so the next product doesn't rebuild what three already did.

Templates exist so a component doesn't re-plumb the platform's security, audit, observability and
business metrics each time. When a design needs something no template or catalog service covers,
it proposes it: a new kind of component ('(new: <role> as <kind>)' under New repos) or a service the
product provisions itself ('new <service>' under Resources). G4 approval records each in the
design catalog (`patterns` on the design's entry). Once the same kind has been approved in
THRESHOLD features, the tool files a feature to build it once:

- in one product only: in that product, for its own offerings (offerings.py), unless it already
  offers it (or its workspace does);
- in two or more products (one adopting another's offering counts): in the platform's own product
  (VALXEL_PLATFORM_PRODUCT), a template or a catalog type for everyone.

That feature runs like any other, with people at its gates.
"""

from __future__ import annotations

import logging
import os

log = logging.getLogger(__name__)

THRESHOLD = 3  # approved features with the same kind, across products (as lessons.REPEAT_FEATURES)


def of_design(hld: str) -> list[dict]:
    """The design's new kinds of component and self-provisioned services: [{kind, type, base, repo}]."""
    from .agents.parse import parse_new_repos
    from .resources import self_provisioned

    out = [{"kind": r["kind"], "type": "component", "base": r["role"], "repo": r["name"], "why": r.get("why", "")}
           for r in parse_new_repos(hld) if r.get("new") and r.get("kind")]
    out += [{"kind": e["type"], "type": "service", "base": "",
             "repo": next((c for c, a in sorted(e["access"].items()) if "write" in a), ""), "why": ""}
            for e in self_provisioned(hld)]
    return out


def repeating(catalog, patterns: list[dict], product_id: str = "",
              offered: set[str] | frozenset = frozenset()) -> list[dict]:
    """The design's patterns now approved in THRESHOLD features or more, each with where it's used and
    where to build it: 'platform' across products, 'product' (this one) within one, unless offered."""
    out = []
    for p in patterns:
        uses = [{"product_id": d["product_id"], "feature": d.get("feature", ""),
                 "repo": next((x.get("repo", "") for x in d.get("patterns") or [] if x.get("kind") == p["kind"]), "")}
                for d in catalog.with_pattern(p["kind"]) if d.get("status") != "abandoned"]
        if len({u["feature"] for u in uses}) < THRESHOLD:
            continue
        if len({u["product_id"] for u in uses}) >= 2:
            out.append({**p, "uses": uses, "scope": "platform"})
        elif p["kind"] not in offered and product_id:
            out.append({**p, "uses": uses, "scope": "product", "product_id": product_id})
    return out


def request(p: dict) -> dict:
    """The feature that builds it: its title and description."""
    where = "\n".join(f"- {u['product_id']} {u['feature']}: {u['repo']}" for u in p["uses"])
    if p.get("scope") == "product":
        if p["type"] == "component":
            return {"title": f"Product template: {p['kind']}", "description": (
                f"This product has designed the '{p['kind']}' kind of component in {len(p['uses'])} features:\n"
                f"{where}\n\nBuild one template repo for it, on the {p['base']} template, from what those repos "
                f"share, keeping every capability the platform asks of the {p['base']} role; then offer it in the "
                "governance repo's offerings.yaml (a pull request people approve), so the next design uses it.")}
        return {"title": f"Product service: {p['kind']}", "description": (
            f"This product provisions {p['kind']} itself in {len(p['uses'])} features:\n{where}\n\nWrite one "
            "OpenTofu module for it, keeping the guarantees those designs state, and offer it in the governance "
            "repo's offerings.yaml (a pull request people approve), so the next design uses the module.")}
    if p["type"] == "component":
        what = (f"Build a template for the '{p['kind']}' kind of component, designed in {len(p['uses'])} features "
                f"so far, each on the {p['base']} template and beyond it:\n{where}\n\n"
                f"Start a new template repo (valxel-platform/template-{p['kind']}) from what those repos share, "
                f"keeping every capability the platform contract asks of the {p['base']} role (security, audit, "
                "observability, business metrics), and register its role in the tool (config/repos.yaml, "
                "config/template-contract.yaml) so later designs fit to it instead of building it again.")
        return {"title": f"Template: {p['kind']}", "description": what}
    what = (f"Add {p['kind']} to the platform catalog: {len(p['uses'])} features so far provision it themselves:\n"
            f"{where}\n\nWrite its Crossplane composition (platform-resources) with encryption, least-privilege "
            "workload identities, audit logging, metrics and alarms, and its catalog.yaml entry with sizes and "
            "planning costs, so later designs take it from the catalog instead of each product provisioning it.")
    return {"title": f"Catalog service: {p['kind']}", "description": what}


def promote(engine, requests: list[dict]) -> list[str]:
    """File each request once: in the product for a product offering, in the platform's product for
    the platform (without one configured, only logged)."""
    platform = os.environ.get("VALXEL_PLATFORM_PRODUCT", "")
    started = []
    for p in requests:
        target = p.get("product_id", "") if p.get("scope") == "product" else platform
        key = f"template-request:{p.get('scope', 'platform')}:{target}:{p['type']}:{p['kind']}"
        if not engine.cluster.claim(key):  # shortcut: claims are pruned after 30 days; a repeat then asks again
            continue
        r = request(p)
        if not target:
            log.warning("%s repeats in %d features; set VALXEL_PLATFORM_PRODUCT for the tool to build it",
                        p["kind"], len(p["uses"]))
            continue
        try:
            started.append(engine.create(product_id=target, title=r["title"], description=r["description"],
                                         created_by="valxel", background=True))
        except Exception as exc:  # noqa: BLE001 - asked again on the next repeat
            engine.cluster.unclaim(key)
            log.warning("couldn't file %s in %s: %s", r["title"], target, exc)
    return started
