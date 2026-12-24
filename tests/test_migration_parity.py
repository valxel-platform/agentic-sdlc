import json
from copy import deepcopy

import pytest

from scripts.migration_parity import PINS, digest, loads, report


def row(text):
    return {"status": 200, "headers": {"content-type": "application/json"}, "trace": [], "body": text}


def inputs(old="{}", new="{}", **options):
    case = {"expected": row(old), "covers": ["rule"], **options}
    pins = {key: key for key in PINS}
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


@pytest.mark.parametrize(
    ("sent", "received", "match"),
    [
        ("100.00000000000000001", "100.0", False),
        ("9007199254740993.0", "9007199254740992.0", False),
        ("120", "120.0", True),
        ("1.2e2", "120", True),
        ("1", "true", False),
        ("120", '"120"', False),
    ],
)
def test_numeric_trace_through_files(sent, received, match):
    manifest, bundle = inputs(compare=["status", "trace"])

    def encoded(value, number):
        return json.dumps(value).replace('"trace": []', '"trace": [{"amount":' + number + "}]")

    manifest = loads(encoded(manifest, sent))
    bundle["manifest"] = digest(manifest)
    raw = encoded(bundle, sent)
    before, after = raw.split('"candidate": [')
    bundle = loads(before + '"candidate": [' + after.replace('"amount":' + sent, '"amount":' + received))
    result = report(manifest, bundle)
    assert result["passed"] is match
    assert result["cases"]["C"]["changes"] == ([] if match else ["trace/0/amount"])


def test_trace_repeatability_preserves_numeric_spelling():
    manifest, bundle = inputs()
    a, b = bundle["cases"]["C"]["candidate"]
    a["trace"] = loads("[1.20e2]")
    b["trace"] = loads("[120.0]")
    assert report(manifest, bundle)["cases"]["C"]["error"] == "unstable candidate"


def test_same_application_is_inconclusive_even_with_consistent_pins():
    m, b = inputs()
    m["pins"]["candidate"] = b["pins"]["candidate"] = m["pins"]["legacy"]
    b["manifest"] = digest(m)
    assert report(m, b)["result"] == "inconclusive"


def test_two_stable_identical_sides_can_disagree_with_the_owner():
    m, b = inputs()
    m["cases"]["C"]["expected"] = row("[]")
    b["manifest"] = digest(m)
    assert report(m, b)["cases"]["C"]["error"] == "unexpected baseline"


def test_second_candidate_capture_is_checked():
    m, b = inputs()
    b["cases"]["C"]["candidate"][1] = row("[]")
    assert report(m, b)["cases"]["C"]["error"] == "unstable candidate"


def test_unexpected_case_cannot_pass():
    m, b = inputs()
    b["cases"]["extra"] = deepcopy(b["cases"]["C"])
    assert report(m, b)["error"] == "unexpected cases"


def test_unknown_rule_cannot_pass():
    m, b = inputs()
    m["cases"]["C"]["covers"] = ["unknown"]
    b["manifest"] = digest(m)
    assert report(m, b)["error"] == "invalid coverage"


def test_rounding_preserves_large_integer_part():
    whole = "123456789012345678901234567890"
    opts = {"/amount": {"scale": 2, "mode": "HALF_UP"}}
    m, b = inputs('{"amount":' + whole + ".125}", '{"amount":' + whole + ".13}", rounding=opts)
    result = report(m, b)
    assert result["passed"]
    assert result["cases"]["C"]["numbers"][0]["compared"] == [whole + ".13"] * 2


def test_cli_round_trips_trace_without_losing_precision(tmp_path, monkeypatch, capsys):
    from scripts.migration_parity import dumps, main

    manifest, bundle = inputs()
    amount = "9007199254740993.00000000000000001"
    trace = loads('[{"amount":' + amount + '}]')
    manifest["cases"]["C"]["expected"]["trace"] = trace
    bundle["manifest"] = digest(manifest)
    for pair in bundle["cases"]["C"].values():
        for observation in pair:
            observation["trace"] = trace
    files = [tmp_path / "manifest", tmp_path / "bundle"]
    for file, data in zip(files, [manifest, bundle], strict=True):
        file.write_text(dumps(data))
    monkeypatch.setattr("sys.argv", ["compare", *map(str, files)])
    assert main() == 0
    raw = capsys.readouterr().out
    assert raw.count(amount) == 4
    assert loads(raw)["passed"]
