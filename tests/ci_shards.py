"""Deterministic pytest partitions and a coverage-independent execution check for CI."""

import hashlib
import json
import math
import statistics
import sys
from collections import Counter
from pathlib import Path


def history(path):
    if not path:
        return {}
    try:
        data = json.loads(Path(path).read_text())
        if isinstance(data, dict) and all(
            type(value) in (float, int) and math.isfinite(value) and value >= 0 for value in data.values()
        ):
            return data
    except (OSError, ValueError, OverflowError, RecursionError):
        pass
    return {}


def partition(ids, count, timings):
    """Longest first onto the lightest shard. Keep collection order within each shard."""
    known = [timings[key] for key in ids if key in timings]
    if not known:
        return {key: i % count for i, key in enumerate(ids)}
    default = statistics.median(known)
    loads = [0.0] * count
    sizes = [0] * count
    result = {}
    for key in sorted(ids, key=lambda k: (-timings.get(k, default), k)):
        index = min(range(count), key=lambda i: (loads[i], sizes[i]))
        result[key] = index
        loads[index] += timings.get(key, default)
        sizes[index] += 1
    return result


def fingerprint(ids):
    return hashlib.sha256(json.dumps(sorted(ids)).encode()).hexdigest()


class WorkerReport:
    """xdist collects on every worker. Keep one file per worker, including idle workers."""

    def __init__(self, directory, worker, ids, selected):
        self.path = Path(directory) / f"{worker}.json"
        self.suite = fingerprint(ids)
        self.selected = fingerprint(selected)
        self.times = Counter()
        self.finished = []

    def pytest_runtest_logreport(self, report):
        self.times[report.nodeid] += report.duration
        # Includes legitimate skips in setup. A crash before teardown cannot count as finished.
        if report.when == "teardown":
            self.finished.append(report.nodeid)

    def pytest_sessionfinish(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(
                {
                    "suite": self.suite,
                    "selected": self.selected,
                    "finished": self.finished,
                    "times": self.times,
                }
            )
        )


def combine(root, count):
    times = {}
    suites = set()
    for i in range(1, count + 1):
        if not (root / f"coverage-{i}.data").stat().st_size:
            raise ValueError(f"Empty coverage file for shard {i}")
        finished = []
        selections = set()
        for path in sorted((root / f"shard-{i}").glob("*.json")):
            report = json.loads(path.read_text())
            suites.add(report["suite"])
            selections.add(report["selected"])
            finished.extend(report["finished"])
            if times.keys() & report["times"].keys() or set(report["finished"]) != set(report["times"]):
                raise ValueError("Duplicate or unfinished test in worker reports")
            times.update(report["times"])
        if not finished or selections != {fingerprint(finished)} or len(set(finished)) != len(finished):
            raise ValueError(f"Shard {i} did not finish its selection exactly once")
        print(f"Shard {i}: {len(finished)} tests, {sum(times[k] for k in finished):.1f} worker-seconds")
    if suites != {fingerprint(times)}:
        raise ValueError("Inconsistent collections or incomplete suite")
    return times


if __name__ == "__main__":
    result = combine(Path.cwd(), int(sys.argv[1]))
    print(f"Verified {len(result)} tests")
    Path("timings.json").write_text(json.dumps(result, sort_keys=True))
