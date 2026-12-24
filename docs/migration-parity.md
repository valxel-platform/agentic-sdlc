# D12 · Migration parity check

**Proposed for #408, Step 11.** Approve the pilot, comparison rules and evidence requirements before building Step 12. The decision belongs to the migration owner. This proposal leaves release gates and ADR 0019 unchanged.

## Decision requested

Run a small set of identical synthetic requests against a pinned legacy application and its replacement. Compare what the caller receives and what each implementation asks its dependencies to do. A successful comparison supports the domain owner's migration decision. It cannot establish equivalence for untested inputs.

Start with the [pricing service in Estate Mapper](https://github.com/valxel-adoption/estate-mapper/blob/cfe8f6ce59805ef9d31723a0dba88a1cadad6944/evals/cases/python-pricing.yaml). This synthetic FastAPI application has a real HTTP handler, age bands, a premium floor and a geographic risk lookup. It runs locally without customer data, cloud accounts or a live provider. Its extraction labels remain proposed. The smoke test below uses only the application source. A stateful service with database writes or events needs a separate design for isolated state, transaction boundaries and replay before onboarding.

## Operating model

1. **The domain owner defines the comparison.** Start from the [reviewed migration package](migration-preparation.md), its component assignments, source commits, retained contracts and acceptance criteria. In the domain's governance repo, review a scenario manifest with stable case IDs, synthetic inputs, dependency responses, expected observable behavior and links to applicable rules and criteria. List the in-scope rules and branches, map each case to at least one, and report any with no case separately from the match count. A catalog observation alone cannot authorize a behavior change.
2. **The runner binds a run to immutable inputs.** Record workspace, domain, package ID, mapping ID, component commits, both application image digests, scenario and stub digests, comparator version and run ID. Reject missing pins or a scope mismatch. Keep expected results and the grader outside the application processes. The tool's own seeded evaluation cases belong in a separate PR under ADR 0018.
3. **Run both applications independently.** Give each case fresh state, identical clock and locale settings, identical scripted responses, no credentials and no network egress. Use the same request against each side. Record ordered outbound method, destination, arguments and count at the stub. Fail closed on an unscripted dependency. Bound each case to five seconds per side and cap captured bodies at 64 KiB. A timeout or truncated capture invalidates the comparison.
4. **Establish a repeatable baseline.** Run the legacy side twice. If either result differs from its peer or an owner-approved expectation, report an inconclusive case for owner review. Repeat the candidate as well. Never discard a failed attempt. Preserve both observations if a retry differs.
5. **Compare and report.** Compare HTTP status, JSON field presence, types, values, array order and the outbound trace. Ignore object key order. Use the numeric policy below for JSON numbers. For non-JSON responses compare the media type and body bytes exactly. Treat null and absent as different. Exclude transport-generated headers only. A newly added ignored field requires a reviewed manifest revision. The same response with a different outbound call still fails.

## Case-specific comparison scope

Compare the full response and dependency trace by default. Before execution, the domain owner may narrow a case to named observations in the reviewed manifest. For Q14, `compare: [status, trace]` requires HTTP 500 and exactly one GET to the TX risk endpoint. Framework-specific error text, media type and headers are then outside the comparison. Keep the raw observations and list the exclusions in the report. The baseline smoke test still checks the legacy error body.

Require status and trace in every scope. Reject empty or unknown selections and missing required observations as inconclusive. Include the scope in the manifest digest. Changing it requires review and a fresh run.

## Owner-defined numeric comparison

By default, parse JSON number tokens directly as decimal values and compare them exactly. JSON has a single numeric type, so `120` equals `120.0`. The string `"120"` and the boolean `true` remain distinct from numbers. Check presence and type before applying rounding.

The domain owner may specify a separate scale and mode for each numeric response field in the reviewed scenario manifest. This example applies only to the premium on successful quotes.

```yaml
operation: POST /quotes
response_status: 200
rounding:
  /premium: {scale: 2, mode: HALF_UP}
```

Each key is an exact JSON Pointer relative to the response body. Each entry requires a nonnegative integer scale (decimal places) and a mode. Support `HALF_UP` (ties away from zero) and `HALF_EVEN` (ties to the even digit). Reject duplicate pointers, wildcards, incomplete policies and unsupported modes before running. An invalid policy makes the run inconclusive. Within the selected scope, unlisted fields, statuses and provider traces retain exact comparison.

Round both original numeric values independently at comparison time. Keep raw values for repeatability checks. Include the pointer, policy, raw values and compared values in the domain report. Pin the policy in the manifest digest and rerun after any change. Never infer a scale from a response or choose one after seeing a difference.

For Q11, `160.01600000000002` and `160.016` differ under the default. Under the example policy both compare as `160.02`. A candidate already returning `160.02` also matches at that scale. Run the precision-loss tests under the exact default so they remain detectable.

Q15 shows why rounding can leave a real difference. At age 26, base `100.02` and risk `1.25`, the legacy service returns `125.02499999999999` and a decimal implementation returns `125.025`. At scale 2 with HALF_UP, these become `125.02` and `125.03`. Report the one-cent difference for the owner to decide. Do not add a tolerance or round the raw inputs first.

## Evidence and decisions

| Outcome | Example | Action |
| --- | --- | --- |
| Match | Both return 120 and call the same stub once | Count the case toward the reviewed scope |
| Difference | Candidate returns 100 or calls the provider twice | Show field path, expected and actual values and both traces |
| Inconclusive | Missing case, unstable baseline, unapproved input, timeout or missing evidence | Repair the run or resolve the rule conflict and rerun |

A run passes only when the manifest is nonempty and every required case matches. Report differences and inconclusive cases separately, even if both occur. An intentional behavior change stays visible as a difference. Its disposition needs a separate owner decision linked to the approved change. Never rewrite the baseline to make the comparison pass.

Show each disposition beside its difference, including case ID, field, raw and compared values, owner, decision timestamp and evidence link. For example, a summary might read “13 match, 2 differ, 0 inconclusive. Both differences accepted by the pricing owner (decision link).” Accepted differences remain in the difference count. Show owner sign-off separately from the computed result and require a new decision if the evidence pins change.

Keep detailed evidence in the domain's access-controlled artifact store. Store synthetic requests, redacted observations, case outcomes, input pins and a digest of the report. Link the immutable report from the package's existing evidence references. Send only the scoped summary and reference to the program. At cutover, recheck the pins and access to the report. Changed source, candidate, contract, scenario or comparator invalidates the affected evidence. Unrelated commits leave it valid. A missing or stale report cannot support sign-off. The initial implementation is advisory and the owner retains release authority.

## Pilot observations

The baseline ran with Python 3.12.16, FastAPI 0.141.1, HTTPX 0.29.0, requests 2.34.2 and PyYAML 6.0.5. Ages outside the permitted range return HTTP 422 with detail `age outside the insurable range` and make no provider calls. All other cases make exactly one GET for the listed region. Q14 supplies an empty JSON object from the provider. The legacy service responds with HTTP 500 and plain text `Internal Server Error`. This is an observed failure path, not an endorsement of that error policy.

| Case | Age | Base | Region | Risk | Status | Raw premium | Rule or branch |
| --- | ---: | ---: | --- | ---: | ---: | ---: | --- |
| Q01 | 17 | 100 | TX | 1 | 422 | — | Below minimum age |
| Q02 | 18 | 100 | TX | 1 | 200 | 160 | Minimum age |
| Q03 | 25 | 100 | TX | 1 | 200 | 160 | End of young band |
| Q04 | 26 | 100 | TX | 1 | 200 | 120 | Standard band and floor |
| Q05 | 65 | 200 | TX | 1 | 200 | 200 | End of standard band |
| Q06 | 66 | 200 | TX | 1 | 200 | 280 | Start of senior band |
| Q07 | 80 | 200 | TX | 1 | 200 | 280 | Maximum age |
| Q08 | 81 | 200 | TX | 1 | 422 | — | Above maximum age |
| Q09 | 26 | 200 | TX | 1.25 | 200 | 250 | Risk surcharge |
| Q10 | 26 | 120 | TX | 1 | 200 | 120 | Exactly at floor |
| Q11 | 18 | 100.01 | TX | 1 | 200 | 160.01600000000002 | Fractional base and precision |
| Q12 | 26 | 100 | TX | 1.25 | 200 | 125 | Floor after risk |
| Q13 | 26 | 300 | CA | 0.5 | 200 | 150 | Regional discount and routing |
| Q14 | 26 | 200 | TX | missing | 500 | — | Missing provider factor |
| Q15 | 26 | 100.02 | TX | 1.25 | 200 | 125.02499999999999 | Half-cent boundary |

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
# Age, base, region, provider factor, expected HTTP status and raw premium
cases = [
    (17, 100, "TX", 1, 422, None),
    (18, 100, "TX", 1, 200, 160),
    (25, 100, "TX", 1, 200, 160),
    (26, 100, "TX", 1, 200, 120),
    (65, 200, "TX", 1, 200, 200),
    (66, 200, "TX", 1, 200, 280),
    (80, 200, "TX", 1, 200, 280),
    (81, 200, "TX", 1, 422, None),
    (26, 200, "TX", 1.25, 200, 250),
    (26, 120, "TX", 1, 200, 120),
    (18, 100.01, "TX", 1, 200, 160.01600000000002),
    (26, 100, "TX", 1.25, 200, 125),
    (26, 300, "CA", 0.5, 200, 150),
    (26, 200, "TX", None, 500, None),
    (26, 100.02, "TX", 1.25, 200, 125.02499999999999),
]
for i, (age, base, region, risk, status, premium) in enumerate(cases, 1):
    with patch("requests.get") as stub, TestClient(scope["app"], raise_server_exceptions=False) as client:
        stub.return_value.json.return_value = {} if risk is None else {"factor": risk}
        result = client.post("/quotes", params={"age": age, "base": base, "region": region})
        print(f"Q{i:02}", result.status_code, result.text, stub.call_count)
        assert result.status_code == status
        if status == 422:
            stub.assert_not_called()
            assert result.json() == {"detail": "age outside the insurable range"}
            continue
        stub.assert_called_once_with(f"https://geo-risk.example.com/regions/{region}")
        if status == 500:
            assert result.text == "Internal Server Error"
            assert result.headers["content-type"].startswith("text/plain")
        else:
            assert result.json() == {"premium": premium}
PY
```

## Step 12 acceptance

- Build a control replacement in another language or framework. Reproduce the legacy numeric behavior and match all 15 cases twice under the reviewed scope. Exercise equivalent number encodings, JSON key order, error bodies and response headers.
- Run Q15 separately with a decimal replacement. Assert a difference of one cent under HALF_UP at scale 2 and route it to the owner without a tolerance.
- For Q14, vary the error body and content type. Require a difference under full comparison and a match under the preapproved status-and-trace scope. Under both scopes, changing the status or skipping the provider call must fail.
- Show accepted and pending differences side by side with the owner and decision link for each acceptance. Verify that accepting a difference leaves the computed result unchanged and that a stale decision cannot authorize new evidence.
- Run each side in a separate disposable, workspace-scoped sandbox outside the control plane. Add a row to [ADR 0008](adr/0008-threat-model-agent-plane.md) covering customer code execution, its isolation controls and the test that verifies them. From both sandboxes, verify that credentials, network egress, peer files and grader inputs are inaccessible and that teardown removes case state.
- Before relying on parity at cutover, complete a second pilot with a real legacy application. Demonstrate repeatable startup, dependency isolation, state reset, replay and teardown with owner-reviewed evidence. The synthetic pricing pilot exercises the comparator only.
- Seed four independent changes. Reject age 18 (Q02), shift the upper band to 67 (Q06), remove the floor (Q04), and duplicate the provider call without changing the premium (Q09). Detect all four and identify the relevant field or trace.
- Under exact comparison, seed seven more changes independently. Q11 must detect rounding to cents, rounding to whole units and truncating the base. Q12 must detect applying the floor before risk. Q13 must detect ignoring discounts and hard-coding TX, including a wrong destination even if the premium matches. Q14 must detect silently defaulting a missing factor to 1.
- Verify that the Q11 decimal replacement matches only with the reviewed rounding exception. At scale 2, `1.005` rounds to `1.01` under HALF_UP and `1.00` under HALF_EVEN. Exercise both modes on different fields in one response, keep a third field exact and verify that a number encoded as a string still fails.
- Show that missing Q08, a timeout, an unstable stub, an empty manifest and a stale candidate digest cannot pass. Confirm no external request escapes and no raw evidence crosses the domain boundary.
- Publish the control results, seeded differences, inconclusive cases, elapsed time and artifact references. Review pilot results before proposing any automatic release enforcement.

## Step 12 offline comparison

Run `python scripts/migration_parity.py manifest.json captures.json --decisions decisions.json > report.json` in the owning domain. Omit the decisions option for the first run. Exit zero means every supplied required case matched. A difference or inconclusive result exits one. Inspect `uncovered` before considering any sign-off. No program or release state changes.

- Supply a reviewed JSON manifest with `pins` (nonempty strings for workspace, domain, package, mapping, source, legacy, candidate and stub), a `rules` inventory and `cases` keyed by case ID. Use immutable source and artifact digests for application and stub pins. Each case has a nonempty `covers` list drawn from the inventory, one full `expected` observation and optional `compare` and `rounding` as above. Expand operation and status policies into the relevant cases before review.
- Captures have matching `pins`, a unique `run`, the manifest digest in `manifest` and a `cases` object. Each case contains `legacy` and `candidate` arrays of two fresh observations each. Each observation has integer `status`, ordered `trace`, lower-case `headers` including content-type, and raw UTF-8 `body` as a string. Remove transport-generated headers only. Preserve JSON number spelling inside the body. Use an error object for a failed capture. Missing or unstable observations are inconclusive. This version supports text and JSON responses only.
- Compute the manifest digest with `scripts.migration_parity.digest` over the parsed manifest. Capture producers must enforce deadlines, isolation and dependency allowlists and attest the real pins. The comparator checks consistency and cannot authenticate externally supplied captures or decisions. Only use trusted, redacted domain artifacts. Keep the full report local.
- Optional decisions are keyed by case ID. Each contains the report's `evidence` digest plus `owner`, `at` and `link` from a separately approved decision. An annotation applies to that case in that run only. Supply a new review when any input or comparator changes.

Use distinct legacy and candidate artifact pins. Comparing a build with itself is inconclusive.
Read both files with `scripts.migration_parity.loads` and write them with `dumps` to preserve
numeric tokens in the evidence. Repeated captures of one side must keep the same numeric
spelling. Across sides, outbound numbers compare as exact decimals, so `120` equals `120.0`.
Response rounding never applies to outbound arguments. A change such as `trace/0/amount`
identifies the field on the first call.
