"""Test design at the plan: case levels, integration cases for the design's interactions, and the
product owners' critical journeys (agents.parse, evaluators.checks, acceptance)."""

from valxel_sdlc import acceptance
from valxel_sdlc.agents.parse import parse_cases, parse_critical_acs
from valxel_sdlc.agents.roles import PHASE_SPECS
from valxel_sdlc.evaluators.checks import _integration_cases, _level

PRD = """# PRD
## Acceptance criteria
- AC-1 (G1): Given a patient, when they check in, then they are in the queue
- AC-2 (G1, critical): Given a patient with consent, when staff open the chart, then it shows
"""

HLD = """# HLD
## Affected repos
- acme-clinic/cln-bff (consumer)
- acme-clinic/cln-intake-api (provider)
## Endpoints
- acme-clinic/cln-bff: external; calls cln-intake-api
- acme-clinic/cln-billing-api: internal; calls cln-ledger
## Events
- valxel.consent.recorded.v1: published by cln-intake-api, applied by cln-consent-worker
"""


def plan(cases: str, acc: str = "") -> str:
    return f"# Plan\n## Test cases\n{cases}\n## Acceptance tests\n{acc}\n"


def test_cases_carry_a_level_with_a_default_from_their_reference():
    cases = parse_cases(plan(
        "- TC-1 (AC-1, happy): queue -> TASK-1 tests/q.py::test_queue\n"
        "- TC-2 (AC-1, error, integration): cln-bff calls cln-intake-api -> TASK-2 tests/i.py::test_call\n"
        '- TC-3 (AC-2, happy): chart -> acceptance consent/chart.spec.ts "shows the chart"'))
    assert [c["level"] for c in cases] == ["unit", "integration", "acceptance"]
    assert [c["kind"] for c in cases] == ["happy", "error", "happy"]


def test_a_level_must_fit_its_test():
    bad, wrong = parse_cases(plan(
        "- TC-1 (AC-1, happy, smoke): q -> TASK-1 tests/q.py::t\n"
        "- TC-2 (AC-1, happy, acceptance): q -> TASK-1 tests/q.py::t"))
    assert "not one of" in _level(bad)[0]
    assert "runs at unit or contract or integration" in _level(wrong)[0]


def test_critical_criteria_come_from_the_spec():
    assert parse_critical_acs(PRD) == ["AC-2"]


def test_each_event_and_changed_call_needs_an_integration_or_acceptance_case():
    ctx = {"parent_texts": {"HLD": HLD}}
    out = _integration_cases(plan("- TC-1 (AC-1, happy): q -> TASK-1 tests/q.py::t"), ctx)
    assert any("valxel.consent.recorded.v1" in f for f in out)
    assert any("cln-bff calling cln-intake-api" in f for f in out)
    assert not any("cln-billing-api" in f for f in out)  # neither side changes in this feature
    # A unit case naming them doesn't count: they meet only in an integration or acceptance test.
    named_unit = plan("- TC-1 (AC-1, happy): cln-bff calls cln-intake-api -> TASK-1 tests/q.py::t")
    assert any("cln-bff calling" in f for f in _integration_cases(named_unit, ctx))
    good = plan("- TC-1 (AC-1, happy, integration): cln-bff calls cln-intake-api -> TASK-2 tests/i.py::t\n"
                '- TC-2 (AC-2, happy): valxel.consent.recorded.v1 applied -> acceptance consent/c.spec.ts "x"')
    assert _integration_cases(good, ctx) == []


def ctx(journeys=None):
    return {"parent_texts": {"PRD": PRD}, "critical_journeys": journeys or []}


def test_a_critical_criterion_names_a_listed_journey():
    j = [{"id": "chart", "name": "Staff open a chart"}]
    missing = acceptance.parse_plan(plan("", '- AC-2: extend consent/chart.spec.ts "shows the chart"'))
    assert any("AC-2 is critical" in f for f in acceptance.critical_findings(missing, ctx(j)))
    unknown = acceptance.parse_plan(plan("", '- AC-2: extend consent/c.spec.ts "shows the chart" critical: billing'))
    found = acceptance.critical_findings(unknown, ctx(j))
    assert any("isn't one of the product's critical journeys" in f for f in found)
    ok = acceptance.parse_plan(plan("", '- AC-2: extend consent/chart.spec.ts "shows the chart" critical: chart'))
    assert ok[0].journey == "chart" and ok[0].title == "shows the chart"
    assert acceptance.critical_findings(ok, ctx(j)) == []
    # With no list yet, the product owners haven't named journeys: any id is accepted.
    assert acceptance.critical_findings(unknown, ctx()) == []


def test_a_plan_cant_make_a_test_critical_for_a_criterion_the_spec_doesnt():
    spread = acceptance.parse_plan(plan("", "- AC-1: add intake/q.spec.ts covers: cln-bff GET /queue critical: chart"))
    assert spread[0].covers == ["cln-bff GET /queue"] and spread[0].journey == "chart"
    assert any("doesn't mark AC-1 critical" in f for f in acceptance.critical_findings(spread, ctx()))


def test_the_review_reports_unproven_journeys_and_stray_critical_tags():
    quality = {"acceptance": {"critical_journeys": [{"id": "chart", "name": "Staff open a chart"}, "checkin"]}}
    catalog = [{"file": "a.spec.ts", "title": "chart", "tags": ["@critical", "@journey-chart"]},
               {"file": "b.spec.ts", "title": "stray", "tags": ["@critical"]},
               {"file": "c.spec.ts", "title": "checkin", "tags": ["@journey-checkin"]}]  # not @critical
    gaps = acceptance.journey_gaps(catalog, quality)
    assert gaps == ["Critical journey checkin (checkin) has no @critical test",
                    'b.spec.ts "stray" is @critical but proves no listed journey']
    assert acceptance.journey_gaps(catalog, {}) == []


def test_the_plan_critic_judges_test_design_too():
    assert "valxel:test-design-critic" in PHASE_SPECS["plan"].critic_skills


def test_the_journeys_are_a_valid_part_of_the_products_acceptance_suite():
    from pathlib import Path

    from valxel_sdlc.quality import effective_policy, load_quality

    problems: list[str] = []
    effective_policy(load_quality(Path("config/quality.yaml")), "general",
                     {"acceptance": {"critical_journeys": [{"id": "chart", "name": "Staff open a chart"}]}}, problems)
    assert not [p for p in problems if "critical_journeys" in p]
