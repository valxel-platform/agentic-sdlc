"""Test the step 10 oracle independently of the selector's current readiness."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from evals.knowledge import domains as ev
from valxel_sdlc.knowledge.selector import Selection


def reference(case):
    """Synthetic complete view for testing the grader only."""
    view = Selection()
    for kind, key, wanted, markers in ev.expected(case):
        if wanted:
            view.shown.append(dict(kind=kind, id=key, full=True))
            if kind == "contract":
                repo, _, op = key.partition(" ")
                label = f"{repo} operations" if op else repo
                view.text += f"- {label}: {markers[0]}\n"
            else:
                view.text += f"{key} (full) " + " ".join(markers) + "\n"
    view.text += "\n".join(ev.summaries(case))
    return view


def test_fixture_and_boundaries():
    assert len(ev.DOMAINS) == 5
    assert len({r for d in ev.DOMAINS for r in ev.services(d)}) == 40
    cases = list(ev.cases())
    assert len({c.name for c in cases}) == len(cases)
    assert {c.focus for c in cases if c.role == "architect" and c.focus} == set(ev.DOMAINS)
    for case in cases:
        if not case.hold:
            assert ev.grade(case, reference(case))["pass"], case.name
    single = [c for c in cases if c.name.startswith("fit-")]
    assert len(single) == 2
    combined = next(c for c in cases if c.name == "combined-overflow")
    assert combined.hold and len(reference(combined).text) > combined.budget
    assert all(c.budget == combined.budget for c in single)


@pytest.mark.parametrize("fault", ["metadata", "body", "foreign", "duplicate", "contract", "summary", "budget"])
def test_architect_faults(fault):
    case = next(c for c in ev.cases() if c.name == "design-scheduling")
    view = reference(case)
    if fault == "metadata":
        view.shown[0]["full"] = False
    elif fault == "body":
        view.text = view.text.replace("Evidence for BR-SCHEDULING-01.", "")
    elif fault == "foreign":
        view.text += "Rationale for ADR-LABS-02."
    elif fault == "duplicate":
        view.shown.append(view.shown[0])
    elif fault == "contract":
        view.text = view.text.replace("POST /fees", "POST /other")
    elif fault == "summary":
        view.text = view.text.replace("Purpose-labs", "")
    else:
        view.text += "x" * case.budget
    assert not ev.grade(case, view)["pass"]


def test_spec_must_exclude_private_and_contract_text():
    case = next(c for c in ev.cases() if c.name == "combined-spec")
    for extra in ("POST /fees", "BR-LABS-02", "ADR-SCHEDULING-01", "Meaning-labs"):
        view = reference(case)
        view.text += extra
        assert not ev.grade(case, view)["pass"]
    assert view.text.count("BR-ALL-01 (") == 1


def test_missing_map_uses_real_single_domain_and_holds_cannot_pass_as_empty():
    legacy = next(c for c in ev.cases() if c.name == "no-map")
    assert "domains" not in legacy.pack
    assert ev.run(legacy)["pass"]
    for case in ev.cases():
        if case.hold:
            view = reference(case)
            assert not ev.grade(case, view)["pass"]
            view.unresolved, view.why = True, "Cannot fit"
            assert ev.grade(case, view)["pass"] == case.name.endswith("overflow")
            view.unread = [{"source": "architecture record rules/BR-BILLING-01.yaml", "error": "invalid"}]
            view.why = "Cannot read input"
            assert ev.grade(case, view)["pass"] == (case.name == "unreadable")
            view.unread = [{"source": "domains", "error": "invalid domains.yaml"}]
            assert ev.grade(case, view)["pass"] == (case.name == "unreadable-map")
            view.unread, view.why = [], "anything"
            assert not ev.grade(case, view)["pass"]


@pytest.mark.parametrize("owner", ["billing", "scheduling"])
@pytest.mark.parametrize("line", ["- clinic/billing-01: Interface-BILLING-01 v2",
                                  "- clinic/billing-01 operations: DELETE /fees"])
def test_both_architects_must_see_only_the_agreed_version_and_operation(owner, line):
    case = next(c for c in ev.cases() if c.name == "design-" + owner)
    view = reference(case)
    view.text += "\n" + line
    assert not ev.grade(case, view)["pass"]


@pytest.mark.parametrize("name", ["design-scheduling", "design-billing", "design-labs",
                                  "fit-scheduling", "fit-billing", "labs-spec"])
def test_additional_bindings_and_legacy_ownership(name):
    case = next(c for c in ev.cases() if c.name == name)
    for prefix in ("BR", "ADR"):
        applicable = prefix == "BR" or case.role == "architect"
        for suffix, local in [("CROSS-01", "labs" not in name), ("LEGACY-01", "scheduling" in name),
                              ("GLOBAL-01", True)]:
            key = f"{prefix}-{suffix}"
            view = reference(case)
            if applicable and local:
                assert key in view.text
                row = next(r for r in view.shown if r["id"] == key)
                row["full"] = False
            else:
                assert key not in view.text
                view.text += key
            assert not ev.grade(case, view)["pass"]


def test_bad_map_is_distinct_from_no_map():
    case = next(c for c in ev.cases() if c.name == "unreadable-map")
    assert "domains" not in case.pack and case.pack["errors"]["domains"]
    assert not ev.grade(case, Selection())["pass"]
