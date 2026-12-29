"""What the critic checks in each phase's document: yes/no items, each answered with a quote from
the document. A document passes when every must-have item is met with a quote that is really in
it; should-have items are reported but don't block. The deterministic checks (checks.py) run
first; these are the judgments only a reader can make. The readiness questions (could QA test it,
could a developer build it without asking) come from AWS's AI-DLC reviewers."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Item:
    id: str
    text: str
    must: bool = True


RUBRICS: dict[str, tuple[Item, ...]] = {
    "discovery": (
        Item("problem", "States the problem and who has it, in the users' terms"),
        Item("metrics", "Each success metric has a number or threshold that can be measured after release"),
        Item("evidence", "Names the evidence or assumptions behind the problem"),
        Item("options", "Considers at least one alternative or existing capability", must=False),
        Item("assumptions", "Every assumption the brief relies on is listed under Agent notes as 'Assumed:' "
                            "(none presented as fact)"),
        Item("rules", "Proposed rules names the rules this request needs whose absence would be costly (money, harm, "
                      "law, private data), each source says what it is cited for and applies here, and common practice "
                      "or an owner's preference isn't presented as a requirement; or it says why none is needed"),
    ),
    "spec": (
        Item("observable", "Every acceptance criterion describes behavior a user or caller can observe"),
        Item("goals", "The goals follow from the brief's problem and success metrics"),
        Item("errors", "Acceptance criteria cover what happens when input is wrong or a dependency fails"),
        Item("testable", "QA could write a test from every acceptance criterion without asking the author"),
        Item("scope", "Non-goals rule out at least one thing a reader might expect", must=False),
        Item("assumptions", "Every assumption the PRD relies on is listed under Agent notes as 'Assumed:' "
                            "(none presented as fact)"),
    ),
    "design": (
        Item("coverage", "Every acceptance criterion in the PRD has a screen or state that shows it"),
        Item("states", "Screens cover empty, loading and error states"),
        Item("access", "Accessibility notes are specific (labels, focus order, contrast or keyboard use)"),
        Item("copy", "Interface text is plain, written out word for word, and names actions by what they do"),
        Item("flow", "The flow says how a person gets to each screen, what moves them on, and how they leave or cancel"),
    ),
    "architecture": (
        Item("changes", "Says what changes in each affected repo"),
        Item("contracts", "Contract changes stay compatible for existing callers (expand before contract)"),
        Item("data", "Says how the product's data class is protected in the new flow"),
        Item("adrs", "Each ADR states the decision, the alternatives considered and the consequences"),
        Item("buildable", "A developer could build each repo's change from this document without asking the architect"),
        Item("failure", "Describes what happens when a new dependency is slow or down"),
        Item("threats", "Each threat says how it is prevented and how it is detected, and each Authorization line "
                        "says which records a caller may touch, not only who may call"),
        Item("stride", "Every way in the design adds or changes (endpoint, consumed topic, webhook, upload, outbound "
                       "call) has its spoofing, tampering, disclosure and privilege threats addressed in Threats, or "
                       "says why one can't apply"),
        Item("data", "The Data section says what happens to data written by the new version if the release is "
                     "rolled back, and a destructive change is split into expand and contract", must=False),
        Item("blast", "Says what else breaks if a new or changed component fails, and how that is contained",
             must=False),
        Item("performance", "States the expected load and whether the feature adds traffic or data volume",
             must=False),
        Item("simplest", "The recommended option is the simplest design that meets the requirements, expected load, "
                         "availability and data class, and every new component or cloud service it adds names the "
                         "requirement, policy or measured need behind it"),
    ),
    "plan": (
        Item("small", "Each task changes one repo and is small enough for one pull request"),
        Item("tests", "Each task names the tests that prove its acceptance criteria"),
        Item("order", "Task order lets providers ship before the consumers that need them"),
        Item("risks", "Names the riskiest task and how to reduce the risk", must=False),
    ),
    "release": (
        Item("rollback", "The rollback plan lists concrete steps in order"),
        Item("signals", "Names the signals (metrics, alerts, logs) that show the release is healthy"),
        Item("flag", "Says how the feature flag is used during the rollout", must=False),
    ),
    "operate": (
        Item("measured", "Compares each success metric from the brief with a measured value"),
        Item("followups", "Lists follow-ups for metrics that missed their target", must=False),
    ),
    # An incident's postmortem (ops/incident.py), written by the ops agent once it's quiet.
    "postmortem": (
        Item("blameless", "Blameless: says what happened and what let it happen, without blaming a person"),
        Item("cause", "The cause is supported by the timeline, the triage or the evidence it quotes; or the "
                      "postmortem says the cause is unknown"),
        Item("followups", "Each follow-up addresses the cause or how it was detected, not only the symptom, and "
                          "names the component or team that owns it"),
        Item("impact", "Says who or what was affected and for how long", must=False),
    ),
}


def for_phase(phase: str) -> tuple[Item, ...]:
    return RUBRICS.get(phase, ())


BRIEF = Item("brief", "Follows the request's experience brief: the screen or flow it names, the main task shown "
                     "first, and the look it asks for; any part it leaves to the design agent is listed under Agent "
                     "notes as a choice made")


RULES = Item("rules", "Nothing in the PRD conflicts with a business rule in force that its Business rules section "
                      "doesn't say it supersedes (quote that section when it is met; name the rule and the "
                      "criterion when not)")


def for_request(phase: str, description: str, rules: bool = False) -> tuple[Item, ...]:
    """The phase's items, plus the experience brief's when the person gave one (intake), and `rules` when the
    product has any."""
    items = for_phase(phase)
    if phase == "spec" and rules:
        items = (*items, RULES)
    if phase == "design" and "Experience brief:" in (description or ""):
        items = items + (BRIEF,)
    return items


def as_text(items: tuple[Item, ...]) -> str:
    return "\n".join(f"- {i.id} ({'must' if i.must else 'should'}): {i.text}" for i in items)
