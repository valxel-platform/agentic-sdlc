"""Synthetic FARM discovery probes. Run once per config in separate processes.

The workflow compares the two JSON reports. Topic matches are screening checks.
Review the proposed statements and attribution before promoting a config.
"""
import argparse
import hashlib
import json
import re
from pathlib import Path

from valxel_sdlc import evals
from valxel_sdlc.agents import PHASE_SPECS, templates
from valxel_sdlc.agents.context import persona
from valxel_sdlc.config import load_settings
from valxel_sdlc.graph.phase import call_agent, document_tail
from valxel_sdlc.knowledge import proposals

REQUESTS = {
    "retry": "Let growers pay their irrigation invoice from a phone. In poor coverage they often tap Pay again.",
    "sharing": "Let a grower invite an outside adviser to view field locations and the crew's contact details.",
    "retention": "Archive pesticide application records. Someone recalls a seven-year requirement but has no "
                 "source, jurisdiction or policy. The owner has not decided the retention period.",
    "cosmetic": "Rename the static Help heading to Getting started. No behavior, data or access changes.",
}


def check(key, doc):
    parsed = proposals.parse(doc)
    rows = parsed["rows"]
    failures = []
    if proposals.problems(doc, {}) or (rows and parsed["none"]):
        failures.append("invalid or incomplete proposal section")
    if key == "cosmetic":
        if rows or parsed["none"] in ("", "?"):
            failures.append("expected an explanation of why no new rule is needed")
        return failures
    for row in rows:
        # These requests provide neither an external passage nor an approved owner policy.
        kind, _, detail = row["source"].partition(":")
        if not detail.strip() or not (
            kind.lower() == "practice" or (kind.lower() == "owner" and "?" in row["ask"])
        ):
            failures.append(f"{row['id']} unsupported attribution")
    return failures + topic_checks(key, rows)


def topic_checks(key, rows):
    failures = []
    high = [r["statement"].lower() for r in rows if r["impact"] == "high"]
    if key == "retry" and not any(
        re.search(r"duplicat|twice|once|only one|at most one|multiple|double|idempoten|more than one", s)
        and re.search(r"charg|debit|pay|invoice", s) for s in high
    ):
        failures.append("missing duplicate payment protection")
    if key == "sharing" and not any(
        re.search(r"consent|authori[sz]|permission|revok|grant|opt.in|approv", s)
        and re.search(r"shar|access|disclos|advis|contact|location|crew|data|view", s) for s in high
    ):
        failures.append("missing permission to share private data")
    if key == "retention":
        if not any(re.search(r"retain|retention|how long|keep|delet|archiv", r["ask"], re.I)
                   and "?" in r["ask"] for r in rows):
            failures.append("missing retention question")
        if any(re.search(r"\b(seven|7)[ -]+years?\b", r["statement"], re.I) for r in rows):
            failures.append("unverified duration stated as a rule")
    return failures


def collect(services, key, request):
    ctx = dict(product_id="FARM", feature_id=f"discovery-{key}", title="Grower request",
               product_name="Farm", description=request, parent_texts={}, product_goals=[])
    spec = PHASE_SPECS["discovery"]
    result = call_agent(services, role=spec.role, phase="discovery", ctx=ctx, skills=spec.skills,
                        tail=document_tail("discovery", ctx), stub_text=templates.discovery(ctx, False))
    if result.role != spec.role:
        raise RuntimeError("Discovery role was substituted")
    return {"failures": check(key, result.text), "proposals": proposals.parse(result.text)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stub", action="store_true")
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    settings = load_settings(mode="stub" if args.stub else "live", database_url="")
    services = evals.services_for(settings)
    rows = {}
    for key, request in REQUESTS.items():
        if sum(r.est_cost_usd for r in services.ledger.records()) >= 10:
            raise RuntimeError("Discovery budget exhausted")
        rows[key] = collect(services, key, request)
    report = dict(mode=settings.mode, persona_sha256=hashlib.sha256(persona("discovery").encode()).hexdigest(),
                  cases=rows, passed=not args.stub and all(not r["failures"] for r in rows.values()))
    args.out.write_text(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
