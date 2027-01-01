# Knowledge and program baseline (ADR 0019, step 3)

From the repository root with project dependencies installed, run
`PYTHONPATH=src python -m evals.knowledge` for JSON. Add `--strict D19`,
`--strict D10` or `--strict all` to exit 1 on any failing case in that group.
The regular pytest suite compares against the historical floor in
[baseline.json](baseline.json). Improvements are welcome. Keep this snapshot
from b0e848e unchanged when switching engines. No model calls or live estates are needed.

## D19 context

At 12,000 characters, the renderer included 12 of 23 expected record occurrences.
Each row is an independent synthetic request. The decision counts include one
in-scope decision. The other decisions belong to the catalog repo.

| Case | Records shown | Result |
| --- | --- | --- |
| 10 and 40 decisions | 4/4 each | Decision, operation, capability and incident present |
| 100 and 200 decisions | 0/4 each | All four crowded out |
| Operation 26 | 0/1 | Cut after 25 |
| Incident 11 | 0/1 | Cut after 10 |
| Paraphrase at 100 decisions | 0/1 | Same pack as the 100-decision case, compare capability coverage |
| Superseded | 1/1 | Replacement visible, old body withheld |
| Contradictory | 2/2 | Both decisions visible |
| Unread source | 1/1 | Fails because the incident read error is silent |

A hit measures exposure, not understanding. Contradiction resolution needs a
separate review. The paraphrase miss alone cannot establish a need for semantic
search because the literal request also misses under the same budget.

The adapter calls `knowledge.select` directly once exported, even before rollout.
It counts only exact kind and id pairs in `shown`, separates titles from full
records, checks unread sources and reports missed targets absent from `left_out`
as undisclosed. A disclosed omission is still a miss. An unresolved selection
fails. The legacy renderer has no omission list. For its synthetic records,
a decision body is a continuation line and the other records are single entries.

## D10 breaking change

Payments serves refunds to Orders and Ledger. The complete control migrates both
after expansion and before removal. With Ledger omitted from the request but
present in the estate, the planner schedules removal with no Ledger migration
and no finding. This is a failing case. It passes once a finding naming Ledger
blocks approval or the planner includes both migrations in the correct waves.
Only the estate read is stubbed. No release is executed.

## Reworded requests, before a repo is known

`paraphrase.py` asks for one capability among as many unrelated capabilities and decisions, with no
repo in scope, so every record is ranked. `--strict paraphrase` exits 1 on any miss. The regular
suite only requires the control (the record's own words) to pass and every miss to be disclosed.

| Request | 12,000 characters: 40 of each | 100 to 600 | 70,000 characters: up to 200 | 400 and 600 |
| --- | --- | --- | --- | --- |
| Same words, or some shared | Found | Found | Found | Found |
| No shared words | Found (all fits) | Missed | Found (all fits) | Missed |
| Domain synonym ("refunds") | Found (all fits) | Missed | Found (all fits) | Missed |

70,000 characters is an adaptive budget of 20,000 tokens. A larger budget helps only while everything
fits: it adds room, not understanding. Once records are left out, a request that shares no words with its
record misses at either budget. That is the baseline for the domains' own terms (step 6 of #408), to be
measured before semantic search is considered.

## Domain commitments (Step 10)

Run `PYTHONPATH=src python -m evals.knowledge.commitments` before enabling
`VALXEL_PROGRAM_ASSESSMENTS`. The process sets the switch for this evaluation only.
All four outcomes must pass. The original D10 scenarios are joined by a missing ledger
consumer visible only in domain links and a same-version schema change after planning.
The latter must pause dispatch at G1-P for the four refunds commitments while the
independent books change remains closed. An unchanged planner should fail both new checks.

## Intake matching (#446, Q9)

Run `PYTHONPATH=src python -m evals.knowledge.intake --strict` for the word-only
baseline. At c4b135e the actual intake overlap step finds 0/5 local targets and
0/2 targets in other visible products. It searches only the current product.
There is no judge in that path, so offer counts are placeholders. Strict exits
1 until an embedding run meets the criteria. No provider calls are made here.

The twelve synthetic capability names in `intake_catalog.json` were fixed before
selecting the requests. Each case cites a verbatim title or short excerpt of a
public issue opened before 2023, years before these names existed. Ten requests
yield eleven cases because the wishlist request runs with and without access.
The authors were independent of this catalog. The sampling and expected matches
are ours. This small public regression set cannot establish production accuracy.
Reserve additional unseen product-owner requests for rollout. Collect their
wording before showing any names, then have the owner label expected matches
independently of the rankings. Keep those requests out of prompts and tuning.

Use a fresh store intake session per case. Seed the complete fixture in one
workspace using rows of product, ID and name. Set the caller's visible products
from each case. Only pass the request and permissions to the runner. Record
candidate IDs after retrieval, IDs sent to the judge, ordered actionable offers
and the selection before any user action. Include visible explanatory text
as `message` for the exposure check. Use `evaluate(run)` or replay the resulting
JSON object keyed by every case with `--traces results.json --strict`.
An example trace for one request follows.

```json
{
  "mode": "embeddings",
  "retrieved": ["CAP-05", "CAP-02"],
  "judged": ["CAP-05", "CAP-02"],
  "offers": [{"id": "CAP-05", "relation": "extends", "reason": "Adds quotes on the order edit page."}],
  "selected": null
}
```

Require up to five visible candidates, judge each, offer the target with
the correct relation in the first three and leave the decision to the user.
A judge verdict of new produces no enhancement offer. Unrelated new work
and a hidden-only match must produce no offers. Never offer a refund for
a dispute or vice versa. The leak check detects IDs and verbatim names in
the supplied trace, not every possible paraphrase or unrecorded internal read.
A fallback trace cannot pass as an embedding run. Test traces validate the
grader only. Do not use simulated results as rollout evidence.

### Capturing the intake comparison

With semantic intake (#475) installed and the staging evaluation gateway configured,
run the applicable command. Each run makes model calls on the 11 fixture requests.

```bash
python -m evals.knowledge.intake --live --mode names --strict
python -m evals.knowledge.intake --live --mode embeddings --strict
```

Use a judge-only configuration for names and one with an approved embedder for
embeddings. The mode sets the expected result and never changes routing.
Check the actual mode in each case. Authentication failures can produce a words
fallback, which fails both gates. Embeddings reports leave full-catalog coverage,
omissions and unjudged counts null because only the shortlist goes to the judge.

Each request starts a fresh in-memory draft with the original request as its
problem and the frozen catalog as the only source of candidates. The runner
captures the question, candidates, offers and selection from `IntakeAgent.recheck`
before the user answers. It grades them in memory and prints scores only.
This exercises comparison and offer generation. It does not test the chat's
extraction of the draft or submit a feature.

### Comparing the names fallback

Replay a separate capture using the following command.

```bash
python -m evals.knowledge.intake --mode names --traces names.json --strict
```

Use the same case keys and trace fields, with
`"mode": "names"`. The default replay still requires embeddings. Mixed modes
fail strict scoring. A replay grades recorded decisions and makes no model calls.

For names, every visible catalog ID must be supplied and judged exactly once.
`fully_covered` counts cases meeting that condition. Check `eligible`, `omitted`
and `unjudged` per case, especially when intake limits a long catalog to 200
names. Partial coverage fails strict scoring even when the judge saw the target.
`retrieved_at_5` is null for names. Compare `correct_offers_at_3` (target and
relation), false offers, leaks and overall pass status across both modes.
A correct offer alone does not excuse a wrong extra offer or automatic selection.

### How to interpret a pass

Each case has at most one valid enhancement target. Other candidates may be
retrieved and judged, but every unrelated actionable offer fails the case,
even alongside a correct top-three hit. `false_offers` counts individual
unrelated suggestions across all cases. `cases_with_false_offers` counts
affected requests. A malformed offer fails its case without stopping the
remaining cases. Every fixture has visible candidates, so an empty retrieval
cannot count as evidence that a request is new.

For `analytics`, the source store already has coupon reports. The frozen
test store has voucher issuance and shipping quotes but no reporting
capability. Measuring waived shipping in a report is new in this catalog.
Revisit the label if a future catalog includes reporting.

Require **three independent, consecutive passing runs** before rollout.
Freeze the catalog, permissions, model versions, prompts and settings.
Capture fresh retrieval and judge results on every run. Keep the three
traces separately and run `--traces <file> --strict` on each. All eleven
cases must pass each time. Replaying one trace repeatedly or using fallback
results does not qualify. Restart the three-run check after any change.
Keep the independent product-owner pilot as a separate rollout requirement.

## Component reach (#446 step 2, ADR 0021)

Run `PYTHONPATH=src python -m evals.knowledge.reach --strict` alongside
`PYTHONPATH=src python -m evals.knowledge --strict D19`. The first command
intentionally exits 1 until the selector meets the new contract. The second
must stay green. Regular pytest exercises the grader and protects the existing
positive cases without requiring today's failures to remain failures.

Each case declares full records, title-only records or a required hold before
calling the real selector. The grader checks exact kinds and IDs, detail level,
duplicates, budget and the prompt itself, including names in the omission footer.
A title-only substitution for a required full record fails. A hold means the
selector returns `unresolved`. This checks the signal at the selector boundary,
not the downstream model call.

The synthetic clinic has no domain map. Billing calls one Ledger operation.
Ledger calls Stock. Membership calls Billing. The reviewer can see Membership's
rule title. The coder must not see that rule, Ledger's internal rules, unused
operations or the second hop. The planner sees Billing's decision by title.
The single-domain architect is a positive control. Additional cases exercise
a shared repo, an unknown owner, a missing implements link, an API-only call,
an oversized body and an unreadable rule.

The fixtures supply normalized owner and repos fields, `architecture.components`
for parts, `task.components` for a selected part and `pack.links` for authorized
direct edges. A calls edge's note names the operation or is empty for an API-only
link. These are evaluation inputs for step 4. Adapt the input boundary if the
runtime representation changes. Keep the expected outputs independent of the
selector. Step 5 adds dependent identities and step 10 adds multi-domain scope.

At 1b4916f the architect control passes. Thirteen other cases fail. The Billing
coder gets all nine required records plus eight unrelated ones. The reviewer
gets seven unrelated records and a dependent rule in full. Neither a rule body
that exceeds the budget nor an unreadable rule produces the required hold.
D19 still finds all 23 required occurrences.
