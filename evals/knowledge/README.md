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

| Request | 40 unrelated of each | 100 | 200 |
| --- | --- | --- | --- |
| Same words | Found | Found | Found |
| Some shared words | Found | Found | Found |
| No shared words | Found (everything fits) | Missed | Missed |
| Domain synonym ("refunds") | Found (everything fits) | Missed | Missed |

That is at 12,000 characters. At 70,000 (20,000 tokens, an adaptive budget) every request finds it at every
size, because everything fits. So a larger record budget answers this before semantic search does, up to
the size where the record outgrows that too.
