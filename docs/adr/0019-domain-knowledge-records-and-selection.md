# 0019. Domain knowledge is typed records in Git, selected for each task

Date: 2026-12-22
Status: Accepted
Deciders: Sunil Vallabhaneni

## Context

Agents learn what a product has built and decided from the knowledge pack (`knowledge/`): every
source is collected, rendered as one text and cut at 12,000 characters. A review of the code and a
synthetic test found:

- **The cut drops what matters.** Decisions come first, in id order, so a long record pushes out API
  contracts, capabilities and incidents. With 100 unrelated decisions, none of four relevant facts
  reached the prompt. Losses began at about 30 to 40 decisions, sooner when they are long. The agent
  is told only "[... truncated]".
- **Every role in a phase gets the same text**, whatever its task. The critic gets none of it, and neither
  do the release and operations phases.
- **Founding decisions couldn't be used.** Inception wrote the approved architecture to
  `architecture/product-architecture.md`, which the pack doesn't read. Its ADRs never became files under
  `architecture/decisions/`, so a design that cited one was told it "is not in the architecture record".
- **Business rules have no record.** An approved PRD is filed under `features/<feature>/`, but the pack
  doesn't read it, and `context.md` is written at inception and not updated by later features.
- **Decisions lose their reasoning.** After release, an ADR file gets its title as its decision and
  "See the feature HLD" as its consequences unless an API changed. The alternatives aren't kept.
- **Links exist but aren't joined.** Endpoints say who calls whom, data contracts name their consumers,
  the domain map says which domain depends on which. Nothing answers "what does this change affect?"
- **Release evals don't watch this code.** `knowledge/` isn't among the triggers in sdlc-config's
  `evals.yaml`, so a change to what agents are told can ship without them.

Nothing is in production, so record formats can still change without migrating anyone's history.
That is the reason to settle them now. How records are selected can change at any time.

## Decision

Rebuild the knowledge layer and keep what surrounds it: the phases, gates, governance repos, seams
and Estate Mapper. Four parts: records, links, a selector and write-back.

### 1. Git holds the records

Git stays the system of record. Any database copy is derived and can be deleted and rebuilt.

| Record | Where | Change |
| --- | --- | --- |
| Business rule | `rules/<id>.yaml` in the governance repo | New |
| Decision | `architecture/decisions/` | Same format, full content |
| API and data contracts | API repos, `datasets/` | None |
| Capability, feature, incident | The tool's stores | None |
| Lesson | `lessons/` | None |
| Term | `glossary.yaml` in the governance repo: term, meaning, feature | New |
| Domain | `domains/` in the estate repo | None; now also read by the pack |

**A business rule** says what the business requires, whatever the implementation. How an agent should
work is a lesson; how the system is built is a decision.

```yaml
# rules/BR-CLN-FEAT-12-1.yaml
id: BR-CLN-FEAT-12-1
status: in_force            # in_force | superseded | retired
statement: A patient can hold one active membership at a time.
why: Two memberships billed the same visit twice.
applies_to:
  capabilities: [CAP-CLN-MEMBERSHIPS]
  repos: [acme-clinic/cln-membership-api]
verified_by: [CLN-FEAT-12/AC-3]
motivated_by: [CLN-INC-3]   # optional: the incident or decision behind it
feature: CLN-FEAT-12
approved: {by: alice, at: 2027-01-14, gate: g2}
supersedes: []
superseded_by: ""
```

**Ids** follow the ADRs: `BR-<feature id>-<n>`, or `BR-<product id>-<n>` for rules set at inception.
Two features in flight can't take the same id. An id is never reused, and a rule is never rewritten
to mean something else: a new rule supersedes it. Criteria are always cited with their feature
(`CLN-FEAT-12/AC-3`), because `AC-3` alone repeats in every PRD.

**Decisions** keep their format. The HLD's ADR lines gain three indented fields, `context:`,
`alternatives:` and `consequences:`, and write-back copies them into the ADR file.

**Inception starts the record.** When the product gate approves, setup also writes:

- one file per founding ADR under `architecture/decisions/`, with its alternatives and consequences;
- `architecture/overview.md`, from the approved architecture's context, components and NFRs, naming the
  full document;
- the rules the brief states, as `BR-<product id>-<n>`.

The first two are built with this record; the rules come with section 2. An existing product's inception adds its
new decisions under new numbers, and leaves its overview alone.

### 2. Rules are approved with the spec

The PRD gains a section:

```markdown
## Business rules
- BR-CLN-FEAT-12-1: A patient can hold one active membership at a time (AC-3)
- BR-CLN-FEAT-12-2: Family plans cover up to three patients (AC-4). Supersedes BR-CLN-FEAT-4-1
- Relies on BR-CLN-2
```

or `- None: <why>`. New terms go under `## Terms`, one line each, and are approved the same way.

- **G2 approves rules** with the PRD. In the express profile, where G4 approves the spec, G4 does. There
  is no new gate. Rules set at inception are approved at its product gate. A hotfix can't add or change a rule.
- **Until release**, an approved rule is kept in the capability catalog from G2 on, as designs are from G4,
  and other features see it as "approved, in flight". It has an entry of its own there, so the feature's design and
  release entries don't replace it, and it counts until the record has a rule with that id.
- **At release**, the tool writes the rule files and merges them, as it does feature records: the gate was
  the review. If the rules to write differ from what G2 approved, or a rule they supersede has changed
  since, the pull request stays open for a person.
  A change between that check and the merge can't slip in: the branch starts at the checked commit, and a
  superseded file is written so that it shares no line with the old one, so any other edit to it conflicts.
- **Code checks** that every cited rule exists and is in force, that a replacement says `Supersedes`, and
  that every new rule names a criterion.
- **The critic judges contradictions**, as a must-have item: does the PRD conflict with a rule in force
  without superseding it? This is a model's judgement and can miss. G2 therefore also shows the
  approver the rules closest to the request.

### 3. The authority of a record is stated

| Label | Meaning | An agent may |
| --- | --- | --- |
| Approved | A person approved it at a gate | Rely on it; change it only by superseding it |
| Implemented | Read from merged code or contracts | Rely on it as today's behavior |
| Observed | From production, or inferred by Estate Mapper; not approved | Use it as evidence and say so |

Every labelled fact names its evidence: the commit and path, or the production source and time read. A fact
Estate Mapper reads directly from code or a contract at a known commit is `implemented`.

What Estate Mapper infers from existing code is `observed` and never becomes a rule without a gate. The
domain's owner accepts it by merging it into the domain's own governance repo. From then on that repo is the
authority: a later mapping can propose a change but never overwrites an approved or corrected record, and the
domain works from its record whether or not Estate Mapper is running.
When labels disagree (the rule says three retries, the code does five), or two approved records
contradict each other, the agent reports it and the gate shows it. No agent picks a winner.

### 4. A selector replaces the cut

One function in `knowledge/` chooses what an agent sees:

```python
select(pack: dict, task: dict, role: str, budget: int) -> Selection
# task       {"title", "description", "repos": [...], "changing": [...]}; repos empty before architecture
# Selection  .text        the prompt section
#            .shown       [{"id", "kind", "full": bool}]   full is False when only its id and title fit
#            .left_out    [{"id", "kind", "title", "where"}]
#            .unread      [{"source", "error"}]            sources that couldn't be read
#            .unresolved  bool                             the always-in ids and titles alone don't fit
# id         the record's own id; for an API operation, "<repo> POST /refunds"
# kind       rule | term | decision | contract | dataset | capability | feature | incident | roadmap | domain
#            | overview (a section of architecture/overview.md)
```

1. **Always in:** rules and accepted decisions that apply to the repos in scope, and the contracts being
   changed. If these alone exceed the budget, every one keeps its id and title, and the full text goes to
   the closest matches. A changed API is always named with its version; its operations are ranked, so a
   large API can't use up the budget. If even the ids and titles don't fit, the selection is unresolved: the
   agent isn't run on part of them, and a person is asked to split the work or raise the budget.
2. **Ranked:** everything else, by words shared with the request (the matcher in `duplicates.py`) and repos
   in common. No weighted score until the evals show a need. A merged `context` lesson (ADR 0018) raises
   the records it names, for requests like the one they were missing from; it never makes one always-in.
3. **A minimum per section**, so no kind of record can crowd out another.
4. **Left out and unread:** named in the prompt and at the gate. An always-in record that can't be read is a
   finding the approver has to accept.

| Role | Section minimums favor |
| --- | --- |
| Discovery, spec | Rules, terms, capabilities, features |
| Designer | Rules, capabilities, features (the design record keeps its own share) |
| Architect | Decisions, contracts, incidents, rules |
| Planner | Contracts, decisions, rules |
| Coder, reviewer | Rules, decisions and contracts of the task's repo |
| Critic | What the writer was shown, and any rule in scope the writer wasn't |
| Release | Contracts being changed and their consumers, incidents, rules |
| Operations | Incidents, capabilities, decisions of the affected component |

Intake, the strategist and the program orchestrator gain theirs with the links in section 5.

The stop for an unresolved selection is at the start of a phase, where a person can answer it. A helper
between phases, or an incident's triage, isn't stopped: it gets every always-in id and title, over budget.

The budget is the smaller of `max_chars` and what the prompt layer (`context_caps` L4) has left after the
product's own facts. Nothing cuts a selection afterwards: the product's context.md makes room for it, and the
prompt names the sections left out. A role can be given more where its model, its own limits and the money
allow (`adaptive_context`, off by default; `context_budget.py`). So what is kept and shown at the gate is what the agent was given.

Titles and causes that began outside the tool (requests, alerts, repo content) go in as untrusted text.

Before the architecture phase the repos in scope aren't known, so earlier phases rely on ranking.

**Each selection is kept** in Postgres (`valxel_knowledge_selections`): product, feature, phase, role, task,
the record's commit, ids shown, ids left out. Ids only, never content, under row-level security. It answers
whether a bad result came from missing knowledge or a bad decision.

The design check before G4 keeps reading the full pack, never the selection. Its list of accepted
decisions the HLD didn't mention goes back to the architect as well as to G4's reviewers. The architect
cites each one or says why it doesn't apply.

### 5. Links use a short, fixed list

Each type comes from something already recorded. No model infers a link.

| Link | From -> to | Read from |
| --- | --- | --- |
| `governs` | rule -> capability, repo | The rule |
| `verified_by` | rule -> criterion -> test | The rule, the plan |
| `motivated_by` | rule -> incident, decision | The rule |
| `decides` | decision -> repo | The ADR |
| `supersedes` | rule -> rule, decision -> decision | Both |
| `calls` | repo -> repo | HLD Endpoints; what Estate Mapper read, once merged into `catalog.yaml` |
| `publishes`, `reads` | repo -> dataset | Data contracts |
| `writes` | repo -> table | HLD Data, when the design has one API repo |
| `implements` | repo -> capability | HLD Affected repos |
| `affects` | incident -> repo | The incident |
| `depends_on` | domain -> domain | The domain map |

They are kept in two Postgres tables, items and links, each row naming the repo, path and commit it came
from. Row-level security applies as to every product table, and a link across products is visible only
when both are in the workspace in scope. One command rebuilds the tables.

Where Estate Mapper has mapped the code, its consumer and impact lookups are asked too, and each link keeps
its label from section 3: `implemented` when read directly at a known commit, `observed` when inferred.

Built in `knowledge/links.py`: rebuilt daily, or by `valxel links rebuild`. What can't be read, and what isn't
recorded (a design that lists no calls, an API without a contract), is kept beside the links as a gap.

**One domain asks another** through `knowledge/answers.py`. The answer is the closest of that domain's rules,
terms, accepted decisions, contracts and capabilities, plus what its owner keeps in `catalog.yaml`, each with
its label and source. No model writes it. It never includes incidents, features or plans, nor what the domain
knows of a third one, and only someone who can see the domain may ask.

An impact lookup answers with what is known and what isn't: "five consumers recorded; two repos have
no contract". It never says a change is safe because nothing was found.

### 6. Built in order, measured as it lands

1. Founding decisions reach the record (section 1, inception).
2. Eval cases score today's renderer: which expected ids appear in its text. Once `select` exists they grade
   `Selection.shown` the same way, by kind and id, counting records shown in full apart from those shown by
   title only. `left_out` and `unread` are checked on their own; an id listed there is never a hit. Neither
   needs a model, so they can run on every pull request.
3. The selector, behind `selector: on` in `knowledge.yaml`, off until those evals pass. sdlc-config also adds
   `knowledge/` to the eval triggers and the section budgets.
4. Rules, terms, full ADRs and write-back.
5. The links, then the impact lookup.

Evals and the code they grade change in separate pull requests (ADR 0018). The cases cover: 10, 40, 100 and
200 decisions; a relevant API operation past the 25th; an older relevant incident; a request worded
differently from the record; a superseded decision; two records that contradict each other; and a source
that can't be read.

**Only if the cases call for it.** Semantic search, if reworded requests still miss (it needs a Postgres image
with pgvector, which `postgres:16-alpine` lacks). A code index, if coders miss callers that search in the
checkout doesn't find.

## Alternatives

- **Raise the character limit.** The layer has room (about 3,400 of 10,000 tokens used), and 30,000
  characters kept more at 40 decisions, but lost all four facts at 200. It delays the problem.
- **Overhaul the platform around a knowledge service.** The gaps are in one package. A service adds a
  deployment, an API and a second source of truth, and none of ADR 0005's reasons to split apply.
- **A graph database, vector store and event stream now.** More to run for every self-hoster, before
  any case shows Postgres falling short.
- **A folder per kind of knowledge** (entities, workflows, constraints, assumptions). Most are a rule, a
  decision or a term. A new kind is added when a case shows something that fits none of them.
- **Rules in `context.md`.** Free text has no ids, status or approver, so nothing can cite, supersede or
  check a rule.
- **Rules as lessons.** Lessons tell agents how to work and are pinned at intake. Rules describe the
  business and must be current.
- **A search tool for agents instead of a prepared selection.** An agent doesn't search for a rule it
  doesn't know exists. It could be added beside the selection later.
- **A completeness score ("8 of 8 rules found").** It needs the number that should exist, which nobody
  knows. The left-out list says only what is true.

## Consequences

- A product's rules accumulate, so people stop explaining their business again for each feature.
- G2 takes more care: approving a PRD now approves rules that bind later features.
- Agents no longer all see the same facts, which was a deliberate property. Recording what each was
  shown and left out, and checking designs against the full pack, takes its place.
- Word matching misses synonyms. In the test, "give customers their money back" found two of four
  refund facts. The cases measure this, and the left-out list makes it visible.
- The index holds copies of product records. They are design records, not end users' data, and must
  be deleted when the workspace is.
- Two new document sections mean changing the format contracts, stub templates and parsers together.
- Revisit when the baseline is in, and when a workspace's records outgrow an index in Postgres.

## Settled in review

- `Selection` is enough for the evals to grade before the selector exists.
- Three labels are enough, as long as every fact carries its evidence.
- Rules merge by themselves at release only when nothing has changed since they were approved.
