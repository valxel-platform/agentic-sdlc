"""D12 synthetic pilot. Run with python -m evals.parity PINNED_YAML NEW_OUTPUT_DIRECTORY."""

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from scripts.migration_parity import digest, loads, report

from .legacy import PIN

HERE = Path(__file__).resolve().parent
SEEDS = {
    "reject-18": ("Q02", "status"),
    "band": ("Q06", "body/premium"),
    "no-floor": ("Q04", "body/premium"),
    "duplicate": ("Q09", "trace"),
    "cents": ("Q11", "body/premium"),
    "whole": ("Q11", "body/premium"),
    "truncate": ("Q11", "body/premium"),
    "floor-first": ("Q12", "body/premium"),
    "ignore-discount": ("Q13", "body/premium"),
    "fixed-region": ("Q13", "trace"),
    "fallback": ("Q14", "status"),
}


def capture(args, data):
    # Fresh working directory and empty inherited environment. Synthetic programs only.
    with tempfile.TemporaryDirectory() as folder:
        try:
            result = subprocess.run(  # noqa: S603 - fixed local synthetic programs only
                args, input=json.dumps(data), capture_output=True, text=True, cwd=folder, env={}, timeout=5, check=True
            )
            return loads(result.stdout)
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            return {"error": type(exc).__name__}


def save(directory, name, obj):
    (directory / f"{name}.json").write_text(json.dumps(obj, indent=2, sort_keys=True) + "\n")


def trial(out, name, cases, legacy, node):
    start = time.monotonic()
    folder = out / name
    folder.mkdir()
    script = HERE / "quotes.cjs"
    pins = {
        "workspace": "synthetic",
        "domain": "pricing",
        "package": "pricing-pilot",
        "mapping": "D12",
        "source": PIN,
        "legacy": digest([PIN, (HERE / "legacy.py").read_text()]),
        "candidate": digest([script.read_text(), name]),
        "stub": digest([v["input"]["provider"] for v in cases.values()]),
    }
    manifest = {"pins": pins, "rules": [v["covers"][0] for v in cases.values()], "cases": cases}
    bundle = {"run": name, "pins": pins, "manifest": digest(manifest), "cases": {}}
    for key, case in cases.items():
        data = {**case["input"], "defect": name}
        pair = [capture([node, str(script)], data) for _ in range(2)]
        bundle["cases"][key] = {"legacy": legacy[key], "candidate": pair}
    result = report(manifest, bundle)
    save(folder, "manifest", manifest)
    save(folder, "captures", bundle)
    save(folder, "report", result)
    return result, round(time.monotonic() - start, 3)


def success(name, result):
    if name == "control":
        return result["passed"] and result["counts"] == {"match": 15}
    if result.get("counts", {}).get("inconclusive") or "cases" not in result:
        return False
    if name == "decimal":
        return (
            result["cases"]["Q11"]["result"] == "match"
            and result["cases"]["Q15"]["numbers"][0]["compared"] == ["125.02", "125.03"]
            and result["counts"] == {"match": 14, "difference": 1}
        )
    key, field = SEEDS[name]
    return field in result["cases"][key]["changes"]


def replay(directory):
    """Verify persisted results and exercise strict policies on the same captures."""
    for name in ["control", *SEEDS, "decimal"]:
        folder = directory / name
        manifest, bundle, saved = [
            loads((folder / f"{file}.json").read_text()) for file in ("manifest", "captures", "report")
        ]
        if report(manifest, bundle) != saved:
            return False
        if name == "control":
            del manifest["cases"]["Q14"]["compare"]
            bundle["manifest"] = digest(manifest)
            if report(manifest, bundle)["cases"]["Q14"]["changes"] != ["headers", "body"]:
                return False
        if name == "decimal":
            for key in ("Q11", "Q15"):
                del manifest["cases"][key]["rounding"]
            bundle["manifest"] = digest(manifest)
            strict = report(manifest, bundle)
            if any(strict["cases"][k]["changes"] != ["body/premium"] for k in ("Q11", "Q15")):
                return False
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    start = time.monotonic()
    node = shutil.which("node")
    if not node or hashlib.sha256(args.fixture.read_bytes()).hexdigest() != PIN:
        parser.error("Node and the pinned pricing fixture are required")
    cases = loads((HERE / "pricing.json").read_text())
    args.output.mkdir(mode=0o700)
    command = [sys.executable, "-I", str(HERE / "legacy.py"), str(args.fixture.resolve())]
    legacy = {key: [capture(command, case["input"]) for _ in range(2)] for key, case in cases.items()}
    checks = {}
    for name in ["control", *SEEDS, "decimal"]:
        if name == "decimal":
            for key in ("Q11", "Q15"):
                cases[key]["rounding"] = {"/premium": {"scale": 2, "mode": "HALF_UP"}}
        result, elapsed = trial(args.output, name, cases, legacy, node)
        checks[name] = {
            "ok": success(name, result),
            "seconds": elapsed,
            "counts": result.get("counts"),
            "report": f"{name}/report.json",
            "evidence": result.get("evidence"),
        }
        print(name, checks[name]["ok"], checks[name]["counts"], flush=True)
    passed = all(v["ok"] for v in checks.values()) and replay(args.output)
    save(args.output, "summary", {"seconds": round(time.monotonic() - start, 3), "checks": checks, "passed": passed})
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
