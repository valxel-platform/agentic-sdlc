"""Keep the initial floor while leaving every failed outcome visible in the report."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from evals.knowledge import paraphrase, score
from evals.knowledge.cases import ADR, OP, Case, cases


@pytest.fixture(scope="module")
def current():
    return score.report()


def test_context_floor(current):
    baseline = json.loads(Path(score.__file__).with_name("baseline.json").read_text())
    assert current["D19"].keys() == baseline["D19"].keys()
    for name, old in baseline["D19"].items():
        new = current["D19"][name]
        assert new["expected"] == old["expected"], name
        assert set(old["full"]) <= set(new["full"]), name
        assert set(new["missed"]) <= set(old["missed"]), name
        assert set(new["undisclosed"]) <= set(old["undisclosed"]), name
        assert not new["stale_full"] and not new["overlap"] and not new["unresolved"], name
        assert new["unread_ok"] or not old["unread_ok"], name


def test_program_control_and_known_gap(current):
    assert current["D10"]["complete"]["pass"]
    omitted = current["D10"]["omitted"]
    if not omitted["pass"]:
        assert omitted["missing_migrations"] == ["ledger"]
        assert not omitted["findings"]


def test_renderer_requires_record_and_exact_operation():
    case = Case("boundary", {}, {ADR, OP})
    text = (
        "- ADR-1 (superseded; superseded by ADR-9000): old\n"
        "- shop/orders: API 1 (api.yaml): POST /refunds\n"
        "- shop/payments: API 1 (api.yaml): POST /refunds/preview"
    )
    assert score.rendered(case, text)["missed"] == score.names({ADR, OP})


def test_selection_counts_only_shown_by_kind_and_id():
    case = Case("selection", {}, {ADR, OP}, unread={"incidents"})
    selection = SimpleNamespace(
        text="ADR-9000 shop/payments POST /refunds",
        shown=[{"kind": "decision", "id": ADR[1], "full": False}, {"kind": "feature", "id": OP[1], "full": True}],
        left_out=[{"kind": "contract", "id": OP[1]}],
        unread=[{"source": "incidents", "error": "timeout"}],
        unresolved=False,
    )
    result = score.selected(case, selection)
    assert result["title_only"] == score.names({ADR})
    assert not result["full"] and not result["pass"]
    assert result["missed"] == score.names({OP})
    assert result["unread_ok"] and not result["undisclosed"]
    selection.shown.append({"kind": "contract", "id": OP[1], "full": True})
    assert not score.selected(case, selection)["pass"]
    selection.left_out.clear()
    assert score.selected(case, selection)["pass"]
    selection.unresolved = True
    assert not score.selected(case, selection)["pass"]


def test_superseded_body_fails():
    case = next(c for c in cases() if c.name == "superseded")
    text = "- ADR-9000 (accepted): Current\n  Require approval\n- ADR-0001 (superseded): Old\n  Skip approval"
    assert not score.rendered(case, text)["pass"]


def test_reworded_requests_are_measured_and_every_miss_is_disclosed(current):
    got = current["paraphrase"]
    assert len(got) == 2 * len(paraphrase.SIZES) * len(paraphrase.REQUESTS)
    assert all(v["disclosed"] for v in got.values())
    # The control: a request in the record's own words is always found.
    assert all(v["pass"] for k, v in got.items() if k.startswith("same words"))
    # It measures ranking only where not everything fits.
    crowded = [v for k, v in got.items() if "200 unrelated, 12000" in k or "400 unrelated, 70000" in k
               or "600 unrelated, 70000" in k]
    assert len(crowded) == 3 * len(paraphrase.REQUESTS) and all(v["omitted"] for v in crowded)
