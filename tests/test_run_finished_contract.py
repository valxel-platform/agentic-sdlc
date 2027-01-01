"""Shared O5 wire contract. Window ordering and duplicate suppression belong to the evaluator."""
import json
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator

from valxel_sdlc.repo_files import standard_file

END = "2026-11-02T10:00:00+00:00"
EVENT = dict(type="run.finished.v1", workspace="ws", product="orders", environment="staging",
             component="orders-job", workload="daily", window_start="2026-11-01T10:00:00Z",
             window_end=END, run_id=8, attempt=1, manual=False, outcome="succeeded",
             covered_through=END, watermark=END)


@pytest.fixture
def contract():
    cfg = yaml.safe_load((Path(__file__).parents[1] / "config/repos.yaml").read_text())
    path = cfg["defaults"]["contracts"]["contracts/events/run.finished.v1.schema.json"]
    assert (Path(__file__).parents[1] / "contracts/events/run.finished.v1.schema.json").read_text() == standard_file(path)
    schema = json.loads(standard_file(path))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=Draft202012Validator.FORMAT_CHECKER)


def test_scoped_success_and_missing_measurement(contract):
    contract.validate(EVENT)
    contract.validate(dict(EVENT, manual=True, watermark=None))
    for field in EVENT:
        assert not contract.is_valid({k: v for k, v in EVENT.items() if k != field})
    for change in [dict(error="private"), dict(workspace=" "), dict(window_end="2026-01-01T01:02:03"),
                   dict(attempt=0), dict(run_id=-1), dict(outcome="unknown"), dict(covered_through=None)]:
        assert not contract.is_valid(dict(EVENT, **change))


@pytest.mark.parametrize("outcome", ["failed", "stopped", "dry_run"])
def test_nonpublishing_outcomes_cannot_advance_freshness(contract, outcome):
    event = dict(EVENT, outcome=outcome, covered_through=None, watermark=None)
    contract.validate(event)
    for key in ("watermark", "covered_through"):
        assert not contract.is_valid({**event, key: END})
