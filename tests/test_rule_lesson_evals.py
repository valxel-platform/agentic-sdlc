"""O6 regression checks for selector exposure. No model or live product required."""

import sys
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from evals.knowledge import rule_lessons as suite


def test_every_rule_and_lesson_case_passes():
    rows = suite.report()
    assert len(rows) == 8
    assert {name: row for name, row in rows.items() if not row["pass"]} == {}


def test_grader_checks_prompt_and_metadata_independently():
    case = next(c for c in suite.cases() if c.name == "unavailable-id")
    real = suite.select
    for fault in ("body", "metadata", "leak"):
        def corrupted(*args, fault=fault):
            selection = real(*args)
            if fault == "body":
                return replace(selection, text=selection.text.replace("Keep the original payment trail", ""))
            if fault == "metadata":
                return replace(selection, shown=[])
            return replace(selection, text=selection.text + suite.ABSENT)

        with patch.object(suite, "select", corrupted):
            assert not suite.evaluate(case)["pass"], fault
