"""D12 advisory comparison of pinned observations. Never runs either application."""

import argparse
import hashlib
import json
import re
from collections import Counter
from decimal import Decimal, DecimalException, localcontext
from pathlib import Path

PARTS = ("status", "trace", "headers", "body")
PINS = ("workspace", "domain", "package", "mapping", "source", "legacy", "candidate", "stub")
MODES = {"HALF_UP": "ROUND_HALF_UP", "HALF_EVEN": "ROUND_HALF_EVEN"}
INVALID = (ValueError, KeyError, TypeError, DecimalException, RecursionError, OverflowError)


class _Number(Decimal):
    """Keep the original JSON token for evidence digests and repeatability."""

    def __new__(cls, token):
        value = super().__new__(cls, token)
        value.token = token
        return value


def dumps(value):
    """Sorted compact JSON without routing decimal tokens through binary floats."""
    if isinstance(value, dict):
        return "{" + ",".join(json.dumps(k) + ":" + dumps(value[k]) for k in sorted(value)) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(dumps(item) for item in value) + "]"
    if isinstance(value, Decimal):
        require(value.is_finite(), "non-finite number")
        return value.token if isinstance(value, _Number) else str(value)
    return json.dumps(value, allow_nan=False)


def digest(data):
    return hashlib.sha256(dumps(data).encode()).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate JSON key")
        result[key] = value
    return result


def invalid_number(token):
    raise ValueError("non-finite number")


def loads(text, **options):
    options.setdefault("parse_float", _Number)
    # JSON integers are exact in Python. Only negative zero loses its spelling.
    options.setdefault("parse_int", lambda raw: _Number(raw) if raw == "-0" else int(raw))
    try:
        return json.loads(text, object_pairs_hook=unique, parse_constant=invalid_number, **options)
    except DecimalException as exc:
        raise ValueError("invalid decimal") from exc


def policy(case):
    parts = case.get("compare", list(PARTS))
    require(isinstance(parts, list) and {"status", "trace"} <= set(parts) <= set(PARTS), "invalid scope")
    rounding = case.get("rounding", {})
    require(isinstance(rounding, dict), "invalid rounding")
    for path, rule in rounding.items():
        require("body" in parts and re.fullmatch(r"/(?:[^~*]|~[01])*", path), "invalid JSON pointer")
        require(isinstance(rule, dict) and set(rule) == {"scale", "mode"}, "incomplete rounding")
        require(type(rule["scale"]) is int and 0 <= rule["scale"] <= 100, "invalid scale")
        require(rule["mode"] in MODES, "invalid mode")
    return parts, rounding


def capture(row):
    require(isinstance(row, dict) and set(row) == set(PARTS), "missing observation or capture error")
    require(type(row["status"]) is int and 100 <= row["status"] <= 599, "invalid status")
    require(isinstance(row["trace"], list) and isinstance(row["headers"], dict), "invalid trace or headers")
    require(isinstance(row["body"], str) and len(row["body"].encode()) <= 65536, "invalid or oversized body")
    require(isinstance(row["headers"].get("content-type"), str), "missing content type")
    return row


def body(row):
    media = row["headers"]["content-type"].split(";")[0].strip().lower()
    if media == "application/json" or media.endswith("+json"):
        return loads(row["body"], parse_float=Decimal, parse_int=Decimal)
    return row["body"]


def rounded(value, rule):
    if not rule:
        return value
    require(abs(value.adjusted()) <= 65536, "unsupported decimal exponent")
    with localcontext() as ctx:
        ctx.prec = max(28, value.adjusted() + rule["scale"] + 2)
        return value.quantize(Decimal(1).scaleb(-rule["scale"]), rounding=MODES[rule["mode"]])


def leaves(value, path=""):
    # Keep container types so empty arrays, empty objects, absent keys and null remain distinct.
    if isinstance(value, (dict, list)):
        yield path, (type(value).__name__, "")
        for key, child in value.items() if isinstance(value, dict) else enumerate(value):
            token = str(key).replace("~", "~0").replace("/", "~1")
            yield from leaves(child, f"{path}/{token}")
    elif isinstance(value, (Decimal, int, float)) and not isinstance(value, bool):
        yield path, ("Decimal", Decimal(str(value)))
    else:
        yield path, (type(value).__name__, value)


def compare_rows(left, right, parts, rounding):
    a_trace, b_trace = (dict(leaves(row["trace"])) for row in (left, right))
    changes = ["trace" + k for k in sorted(a_trace.keys() | b_trace.keys()) if a_trace.get(k) != b_trace.get(k)]
    numbers = []
    for part in parts:
        if part not in ("body", "trace") and digest(left[part]) != digest(right[part]):
            changes.append(part)
    if "body" not in parts:
        return changes, numbers
    a, b = dict(leaves(body(left))), dict(leaves(body(right)))
    for path in sorted(a.keys() | b.keys()):
        old, new = a.get(path), b.get(path)
        if old and new and old[0] == new[0] == "Decimal":
            rule = rounding.get(path)
            x, y = rounded(old[1], rule), rounded(new[1], rule)
            if rule:
                numbers.append(
                    {"pointer": path, "policy": rule, "raw": [str(old[1]), str(new[1])], "compared": [str(x), str(y)]}
                )
            if x == y:
                continue
        if old != new:
            changes.append("body" + path)
    return changes, numbers


def grade(case, attempts):
    parts, rounding = policy(case)
    require(isinstance(attempts, dict) and set(attempts) == {"legacy", "candidate"}, "missing side")
    for side in ("legacy", "candidate"):
        pair = attempts[side]
        require(isinstance(pair, list) and len(pair) == 2, f"need two {side} captures")
        require(digest(capture(pair[0])) == digest(capture(pair[1])), f"unstable {side}")
    old, new = attempts["legacy"][0], attempts["candidate"][0]
    require(not compare_rows(capture(case["expected"]), old, PARTS, {})[0], "unexpected baseline")
    changes, numbers = compare_rows(old, new, parts, rounding)
    return {
        "result": "difference" if changes else "match",
        "changes": changes,
        "numbers": numbers,
        "excluded": sorted(set(PARTS) - set(parts)),
    }


def validate(manifest, bundle):
    pins = manifest["pins"]
    require(all(isinstance(pins[k], str) and pins[k].strip() for k in PINS), "missing pin")
    require(pins["legacy"].strip() != pins["candidate"].strip(), "identical application pins")
    require(bundle["pins"] == pins and bundle["manifest"] == digest(manifest), "stale inputs")
    require(isinstance(bundle["run"], str) and bundle["run"], "missing run")
    require(isinstance(bundle["cases"], dict), "missing captures")
    cases = manifest["cases"]
    require(isinstance(cases, dict) and cases and all(cases), "empty manifest")
    require(not bundle["cases"].keys() - cases.keys(), "unexpected cases")
    rules = manifest["rules"]
    require(isinstance(rules, list) and all(isinstance(r, str) and r for r in rules), "invalid rules")
    for case in cases.values():
        require(isinstance(case, dict), "invalid case")
        require(
            isinstance(case["covers"], list) and case["covers"] and set(case["covers"]) <= set(rules),
            "invalid coverage",
        )
        policy(case)


def report(manifest, bundle, decisions=None):
    """Keep owner disposition separate from the computed result and tied to this exact run."""
    try:
        validate(manifest, bundle)
        comparator = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        evidence = digest([manifest, bundle, comparator])
    except INVALID as exc:
        return {"passed": False, "result": "inconclusive", "error": str(exc)}
    rows, covered = {}, set()
    for name, case in manifest["cases"].items():
        attempts = bundle["cases"].get(name)
        try:
            row = grade(case, attempts)
            covered.update(case["covers"])
        except INVALID as exc:
            row = {"result": "inconclusive", "error": str(exc)}
        rows[name] = {**row, "observations": attempts, "covers": case["covers"]}
        decision = (decisions or {}).get(name)
        if row["result"] == "difference" and accepted(decision, evidence):
            rows[name]["accepted"] = decision
    counts = Counter(row["result"] for row in rows.values())
    return {
        "passed": counts["match"] == len(rows),
        "counts": dict(counts),
        "cases": rows,
        "accepted": sum("accepted" in row for row in rows.values()),
        "uncovered": sorted(set(manifest["rules"]) - covered),
        "evidence": evidence,
        "comparator": comparator,
        "run": bundle["run"],
        "pins": bundle["pins"],
        "manifest": bundle["manifest"],
    }


def accepted(decision, evidence):
    return (
        isinstance(decision, dict)
        and decision.get("evidence") == evidence
        and all(isinstance(decision.get(k), str) and decision[k].strip() for k in ("owner", "link", "at"))
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--decisions", type=Path)
    args = parser.parse_args()
    try:
        choices = loads(args.decisions.read_text()) if args.decisions else {}
        require(isinstance(choices, dict), "invalid decisions")
        result = report(loads(args.manifest.read_text()), loads(args.bundle.read_text()), choices)
    except (ValueError, OSError, RecursionError) as exc:
        result = {"passed": False, "result": "inconclusive", "error": str(exc)}
    print(dumps(result))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
