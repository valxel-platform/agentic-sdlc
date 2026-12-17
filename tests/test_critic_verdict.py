"""ADR 0018 (T-205, T-209): the critic can't reject for a reason the document doesn't have, and the
design's synchronous calls never go round in a cycle."""

from __future__ import annotations

from valxel_sdlc.agents import structured
from valxel_sdlc.evaluators import critic, rubrics
from valxel_sdlc.evaluators.checks import call_cycles, run_checks

DOC = "## Acceptance criteria\n- AC-1: a nurse sees her patients\n## Endpoints\n- acme/a-api: internal\n"
ITEMS = (rubrics.Item(id="ac-roles", text="Every criterion names its role", must=True),)


def _reply(**item) -> structured.CriticReply:
    return structured.CriticReply(items=[structured.ChecklistItem(id="ac-roles", met=False, **item)], score=0.4)


def test_a_rejection_at_a_heading_or_id_in_the_document_blocks():
    passed, judged, findings = critic.judge(_reply(note="AC-1 names no role", location="AC-1", severity="high"),
                                            DOC, ITEMS)
    assert not passed and judged[0]["located"] == "there" and judged[0]["severity"] == "high"
    assert "AC-1" in findings[0]


def test_a_stated_absence_blocks():
    passed, judged, _ = critic.judge(_reply(note="no audit section", location="missing: an Audit section"), DOC, ITEMS)
    assert not passed and judged[0]["located"] == "missing"


def test_a_rejection_pointing_at_something_the_document_doesnt_have_doesnt_block():
    passed, judged, findings = critic.judge(_reply(note="AC-7 is untestable", location="AC-7"), DOC, ITEMS)
    assert passed and findings == [] and judged[0]["located"] == "nowhere" and not judged[0]["blocks"]


def test_a_rejection_with_no_location_still_blocks_and_is_flagged():
    passed, judged, _ = critic.judge(_reply(note="vague"), DOC, ITEMS)
    assert not passed and judged[0]["located"] == ""


def test_synchronous_calls_in_a_cycle_are_found_once():
    text = ("## Endpoints\n- acme/a-bff: external; calls a-api\n- acme/a-api: internal; calls a-store\n"
            "- acme/a-store: internal; calls acme/a-api\n")
    found = call_cycles(text)
    assert len(found) == 1 and "a-api -> a-store -> a-api" in found[0]
    assert call_cycles(text.replace("; calls acme/a-api", "")) == []
    assert any("cycle" in f for f in run_checks("architecture", text, {"repos": []}))
