import json
from copy import deepcopy

import pytest

from scripts.migration_parity import PINS, digest, loads, report


def row(text):
    return {"status": 200, "headers": {"content-type": "application/json"}, "trace": [], "body": text}


def inputs(old="{}", new="{}", **options):
    case = {"expected": row(old), "covers": ["rule"], **options}
    pins = dict.fromkeys(PINS, "pin")
    manifest = {"pins": pins, "rules": ["rule", "untried"], "cases": {"C": case}}
    attempts = {"legacy": [row(old), row(old)], "candidate": [row(new), row(new)]}
    return manifest, {"pins": pins.copy(), "manifest": digest(manifest), "run": "run", "cases": {"C": attempts}}


def test_field_modes_and_exact_default():
    modes = {"/a": {"scale": 2, "mode": "HALF_UP"}, "/b": {"scale": 2, "mode": "HALF_EVEN"}}
    source = '{"a":1.005,"b":1.005,"c":120}'
    result = report(*inputs(source, '{"c":120.0,"b":1,"a":1.01}', rounding=modes))
    assert result["passed"] and result["uncovered"] == ["untried"]
    assert len(result["cases"]["C"]["numbers"]) == 2
    for c in ['"120"', "120.000000000000001", "null", "true"]:
        candidate = '{"a":1.01,"b":1,"c":' + c + "}"
        assert report(*inputs(source, candidate, rounding=modes))["cases"]["C"]["changes"] == ["body/c"]


@pytest.mark.parametrize("old,new", [('{"n":null}', "{}"), ("[1,2]", "[2,1]"), ("true", "1"), ("[]", "{}")])
def test_distinct(old, new):
    assert report(*inputs(old, new))["counts"] == {"difference": 1}


def test_incomplete_stale_or_unstable_cannot_pass():
    manifest, bundle = inputs()
    for broken in ({}, {"pins": {**bundle["pins"], "candidate": "stale"}}, {"cases": {}}, {"manifest": "old"}):
        assert not report(manifest, {**bundle, **broken} if broken else {})["passed"]
    for bad in ({"error": "timeout"}, row("[]"), row("a" * 65537), row('{"x":1,"x":2}')):
        attempt = deepcopy(bundle)
        attempt["cases"]["C"]["legacy"][1] = bad
        assert report(manifest, attempt)["counts"] == {"inconclusive": 1}
    assert not report(*inputs(compare=[]))["passed"]
    assert not report(*inputs(rounding={"/x": {"scale": 2}}))["passed"]
    with pytest.raises(ValueError, match="duplicate"):
        loads('{"x":1,"x":2}')
    manifest["cases"].clear()
    assert not report(manifest, {**bundle, "manifest": digest(manifest), "cases": {}})["passed"]


def test_scope_keeps_status_and_trace():
    manifest, bundle = inputs("{}", "[]", compare=["status", "trace"])
    assert report(manifest, bundle)["passed"]
    for change in ({"status": 500}, {"trace": ["GET /unexpected"]}):
        attempt = deepcopy(bundle)
        for observed in attempt["cases"]["C"]["candidate"]:
            observed.update(change)
        assert report(manifest, attempt)["counts"] == {"difference": 1}


def test_owner_acceptance_cannot_turn_failure_green_or_transfer_to_a_new_run():
    manifest, bundle = inputs("1", "2")
    evidence = report(manifest, bundle)["evidence"]
    decisions = {"C": {"owner": "owner", "link": "review/42", "at": "2026-12-24", "evidence": evidence}}
    result = report(manifest, bundle, decisions)
    assert result["accepted"] == 1 and not result["passed"]
    assert report(manifest, {**bundle, "run": "other"}, decisions)["accepted"] == 0


def test_cli_reports_bad_json(tmp_path, monkeypatch, capsys):
    from scripts.migration_parity import main

    f = tmp_path / "broken"
    f.write_text("{")
    monkeypatch.setattr("sys.argv", ["compare", str(f), str(f)])
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["result"] == "inconclusive"
