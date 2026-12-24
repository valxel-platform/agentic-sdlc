# D12 pricing pilot

This evaluation measures the [offline comparator](../../docs/migration-parity.md) using synthetic inputs. Run it from the agentic-sdlc root with Python 3.12, PyYAML, FastAPI, HTTPX, requests and Node.js 24. The applications need no live provider. The legacy worker checks the YAML digest before loading the synthetic service. The JavaScript control is a local handler that emits HTTP observations, without a listening socket.

```sh
work=$(mktemp -d)
python -m evals.parity evals/parity/python-pricing.yaml "$work/results"
cat "$work/results/summary.json"
python scripts/migration_parity.py "$work/results/control/manifest.json" "$work/results/control/captures.json"
```

The bundled fixture is a byte-for-byte copy of estate-mapper’s `evals/cases/python-pricing.yaml` at `cfe8f6ce59805ef9d31723a0dba88a1cadad6944`. The Migration parity workflow runs this pilot when the comparator, its tests, this directory or the workflow changes. The rule inventory in `pricing.json` is independent of case coverage. Uncovered rules fail the pilot.

Each of 15 scenarios launches the pinned legacy service twice. The pilot reuses those captures across trials. For each candidate, it launches a fresh Node process twice per input. Workers get an empty environment and a temporary working directory, with a five-second timeout. These precautions do not isolate hostile code. Only run the fixed synthetic fixtures. No customer executable, repository or runtime image is accepted.

The summary records elapsed time and references to the manifests, captures and reports. A successful evaluation requires all of the following.

- The control matches all 15 cases. Q14 compares status and trace. Full comparison of the saved captures must expose the different error headers and body.
- All twelve independent defects are detected on exactly the expected cases and include the expected field for each, with no inconclusive cases. The duplicate-call and hard-coded-region defects exercise the ordered trace. Skipping the Q14 provider call must fail under both scopes. A numeric trace argument of `120` must match `120.0`.
- The decimal trial uses integer arithmetic for the fixture's bounded inputs. Exact replay detects Q11 and Q15. With HALF_UP at two places, Q11 matches and Q15 still differs by one cent. That expected difference makes the evaluation succeed while the decimal parity report itself remains failed.
- Replaying all saved captures reproduces all 14 reports.

Keep the output directory local. The summaries demonstrate comparator behavior only. A customer sandbox, isolation tests and a real application pilot are still required before cutover use.
