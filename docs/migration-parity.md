# D12 · Migration parity check

**Proposed for #408, Step 11.** Approve the pilot, comparison rules and evidence requirements before building Step 12. The decision belongs to the migration owner. This proposal leaves release gates and ADR 0019 unchanged.

## Decision requested

Run a small set of identical synthetic requests against a pinned legacy application and its replacement. Compare what the caller receives and what each implementation asks its dependencies to do. A successful comparison supports the domain owner's migration decision. It cannot establish equivalence for untested inputs.

Start with the [pricing service in Estate Mapper](https://github.com/valxel-adoption/estate-mapper/blob/cfe8f6ce59805ef9d31723a0dba88a1cadad6944/evals/cases/python-pricing.yaml). This synthetic FastAPI application has a real HTTP handler, age bands, a premium floor and a geographic risk lookup. It runs locally without customer data, cloud accounts or a live provider. Its extraction labels remain proposed. The smoke test below uses only the application source. A stateful service with database writes or events needs a separate design for isolated state, transaction boundaries and replay before onboarding.

## Operating model

1. **The domain owner defines the comparison.** Start from the [reviewed migration package](migration-preparation.md), its component assignments, source commits, retained contracts and acceptance criteria. In the domain's governance repo, review a scenario manifest with stable case IDs, synthetic inputs, dependency responses, expected observable behavior and links to applicable rules and criteria. A catalog observation alone cannot authorize a behavior change.
2. **The runner binds a run to immutable inputs.** Record workspace, domain, package ID, mapping ID, component commits, both application image digests, scenario and stub digests, comparator version and run ID. Reject missing pins or a scope mismatch. Keep expected results and the grader outside the application processes. The tool's own seeded evaluation cases belong in a separate PR under ADR 0018.
3. **Run both applications independently.** Give each case fresh state, identical clock and locale settings, identical scripted responses, no credentials and no network egress. Use the same request against each side. Record ordered outbound method, destination, arguments and count at the stub. Fail closed on an unscripted dependency. Bound each case to five seconds per side and cap captured bodies at 64 KiB. A timeout or truncated capture invalidates the comparison.
4. **Establish a repeatable baseline.** Run the legacy side twice. If either result differs from its peer or an owner-approved expectation, report an inconclusive case for owner review. Repeat the candidate as well. Never discard a failed attempt. Preserve both observations if a retry differs.
5. **Compare and report.** Compare HTTP status, JSON field presence, types, values, array order and the outbound trace. Ignore object key order. Compare premium values as exact decimal numbers without rounding or tolerance. Treat null and absent as different. Exclude transport-generated headers only. A newly added ignored field requires a reviewed manifest revision. The same response with a different outbound call still fails.

## Evidence and decisions

| Outcome | Example | Action |
| --- | --- | --- |
| Match | Both return 120 and call the same stub once | Count the case toward the reviewed scope |
| Difference | Candidate returns 100 or calls the provider twice | Show field path, expected and actual values and both traces |
| Inconclusive | Missing case, unstable baseline, unapproved input, timeout or missing evidence | Repair the run or resolve the rule conflict and rerun |

A run passes only when the manifest is nonempty and every required case matches. Report differences and inconclusive cases separately, even if both occur. An intentional behavior change stays visible as a difference. Its disposition needs a separate owner decision linked to the approved change. Never rewrite the baseline to make the comparison pass.

Keep detailed evidence in the domain's access-controlled artifact store. Store synthetic requests, redacted observations, case outcomes, input pins and a digest of the report. Link the immutable report from the package's existing evidence references. Send only the scoped summary and reference to the program. At cutover, recheck the pins and access to the report. Changed source, candidate, contract, scenario or comparator invalidates the affected evidence. Unrelated commits leave it valid. A missing or stale report cannot support sign-off. The initial implementation is advisory and the owner retains release authority.

## Pilot observations

The baseline ran with Python 3.12.16, FastAPI 0.141.1, HTTPX 0.29.0, requests 2.34.2 and PyYAML 6.0.5. Each row uses region TX. Each accepted request made exactly one GET to the stub. Each rejected request made zero calls and returned the detail `age outside the insurable range`.

| Case | Age | Base | Risk | Status | Premium |
| --- | ---: | ---: | ---: | ---: | ---: |
| Q01 | 17 | 100 | 1 | 422 | — |
| Q02 | 18 | 100 | 1 | 200 | 160 |
| Q03 | 25 | 100 | 1 | 200 | 160 |
| Q04 | 26 | 100 | 1 | 200 | 120 |
| Q05 | 65 | 200 | 1 | 200 | 200 |
| Q06 | 66 | 200 | 1 | 200 | 280 |
| Q07 | 80 | 200 | 1 | 200 | 280 |
| Q08 | 81 | 200 | 1 | 422 | — |
| Q09 | 26 | 200 | 1.25 | 200 | 250 |
| Q10 | 26 | 120 | 1 | 200 | 120 |

### Reproduce the baseline

Run in an isolated test environment from a checkout of Estate Mapper containing the pinned commit. This smoke test checks that the proposed application runs. It does not compare a replacement.

```sh
python - <<'PY'
import hashlib
import subprocess
from unittest.mock import patch

import yaml
from fastapi.testclient import TestClient

ref = "cfe8f6ce59805ef9d31723a0dba88a1cadad6944:evals/cases/python-pricing.yaml"
raw = subprocess.check_output(["git", "show", ref])
if hashlib.sha256(raw).hexdigest() != "6234995ebc07b5eb35c664f3a0bf27424d18a890d8730d1295f67ed755398400":
    raise SystemExit("Unexpected pricing source")
source = yaml.safe_load(raw)["files"]["pricing/api.py"]
scope = {"__name__": "pricing.api"}
exec(compile(source, "pricing/api.py", "exec"), scope)
cases = [(17,100,1), (18,100,1), (25,100,1), (26,100,1), (65,200,1),
         (66,200,1), (80,200,1), (81,200,1), (26,200,1.25), (26,120,1)]
for i, (age, base, risk) in enumerate(cases, 1):
    with patch("requests.get") as stub, TestClient(scope["app"]) as client:
        stub.return_value.json.return_value = {"factor": risk}
        result = client.post("/quotes", params={"age": age, "base": base, "region": "TX"})
        print(f"Q{i:02}", result.status_code, result.json(), stub.call_count)
        if result.status_code == 200:
            stub.assert_called_once_with("https://geo-risk.example.com/regions/TX")
        else:
            stub.assert_not_called()
PY
```

## Step 12 acceptance

- A control replacement with identical behavior matches all ten cases twice. A reordered JSON object produces no false positive.
- Seed four independent changes. Reject age 18 (Q02), shift the upper band to 67 (Q06), remove the floor (Q04), and duplicate the provider call without changing the premium (Q09). Detect all four and identify the relevant field or trace.
- Show that missing Q08, a timeout, an unstable stub, an empty manifest and a stale candidate digest cannot pass. Confirm no external request escapes and no raw evidence crosses the domain boundary.
- Publish the control results, seeded differences, inconclusive cases, elapsed time and artifact references. Review pilot results before proposing any automatic release enforcement.
