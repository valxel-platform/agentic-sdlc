"""Exercise CI partitioning and the required check without depending on GitHub."""

import json
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from ci_shards import WorkerReport, combine, history, partition


def test_cold_start_and_stale_ids_use_round_robin():
    assert partition(list("abcdefg"), 3, {"deleted": 4}) == dict(zip("abcdefg", [0, 1, 2, 0, 1, 2, 0], strict=True))


def test_heavy_tests_are_split_and_new_tests_use_median():
    # Both long tests would fall on shard 1 in a round-robin split.
    times = {"a": 10, "b": 2, "c": 10, "d": 2, "removed": 100}
    result = partition(list("abcde"), 2, times)
    assert result == {"a": 0, "c": 1, "e": 0, "b": 1, "d": 1}
    assert result == partition(list("edcba"), 2, times)
    assert set(partition(list("abcdef"), 6, {"a": 0}).values()) == set(range(6))


@pytest.mark.parametrize("data", ["bad", "[]", '{"x": NaN}', '{"x": -1}', '{"x": true}', '{"x": "1"}'])
def test_bad_history_is_optional(tmp_path, data):
    path = tmp_path / "timings.json"
    assert history(path) == {}
    path.write_text(data)
    assert history(path) == {}


def worker(tmp_path, index, ids, selected, executed):
    (tmp_path / f"coverage-{index}.data").write_bytes(b"coverage")
    report = WorkerReport(tmp_path / f"shard-{index}", "gw0", ids, selected)
    for key in executed:
        for phase in ("setup", "call", "teardown"):
            report.pytest_runtest_logreport(SimpleNamespace(nodeid=key, when=phase, duration=1))
    report.pytest_sessionfinish()


def test_round_trip(tmp_path):
    worker(tmp_path, 1, "abc", "ac", "ca")
    worker(tmp_path, 2, "abc", "b", "b")
    path = tmp_path / "history"
    path.write_text(json.dumps(combine(tmp_path, 2)))
    assert history(path) == {"a": 3, "b": 3, "c": 3}
    (tmp_path / "coverage-2.data").unlink()
    with pytest.raises(FileNotFoundError):
        combine(tmp_path, 2)


@pytest.mark.parametrize(
    ("ids", "selected", "finished"),
    [
        ("abc", "bc", "b"),
        ("abc", "b", "b"),
        ("abc", "abc", "abc"),
        ("abc", "bc", "bbc"),
        ("abcd", "bc", "bc"),
    ],
)
def test_incomplete_duplicate_or_differing_collections_fail(tmp_path, ids, selected, finished):
    worker(tmp_path, 1, "abc", "a", "a")
    worker(tmp_path, 2, ids, selected, finished)
    with pytest.raises(ValueError):
        combine(tmp_path, 2)


def test_ci_passes_its_options_so_that_pytest_still_finds_the_tests(tmp_path):
    """An existing path after a space is taken for the tests, and tests/conftest.py, which adds the options, isn't
    read."""
    root = Path(__file__).resolve().parents[1]
    assert not re.search(r"--shard[\w-]*\s", (root / ".github/workflows/ci.yml").read_text())
    (tmp_path / "timings.json").write_text("{}")
    out = subprocess.run([sys.executable, "-m", "pytest", "--shard=1/6", f"--shard-history={tmp_path}/timings.json",
                          f"--shard-report={tmp_path}/out", "--fixtures", "--collect-only", "-p", "no:cacheprovider",
                          "--ignore-glob=*"], cwd=root, capture_output=True, text=True, check=False)
    assert "unrecognized arguments" not in out.stdout + out.stderr
