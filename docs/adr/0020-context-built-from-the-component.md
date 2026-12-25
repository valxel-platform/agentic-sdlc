# 0020. An agent's context is built from the component it works on

Date: 2026-12-24
Status: Proposed
Deciders: Sunil Vallabhaneni

Extends [ADR 0019](0019-domain-knowledge-records-and-selection.md), section 4. Records, labels, links and
gates stay as they are. This changes who owns a record and how the selector decides what to show.

## Context

A product is split into services so that each one can be changed without knowing the rest. An agent should
get the same benefit: what a coder needs depends on the service it works on, not on how large the product is.

The selector (off by default) ranks a service's own records first. Then it fills the rest of the budget with
whatever ranks next. Measured on main at d15df64 with synthetic records spread evenly over eight services, for
a coder on one of them with 12,000 characters:

| Rules in the product | Records shown (rules, contracts, incidents) | About its own service |
| --- | --- | --- |
| 50 | 110 | 23 |
| 100 | 110 | 29 |
| 200 | 109 | 41 |
| 400 | 122 | 66 |

Three causes, all in the code today:

- **The budget is a target, not a limit.** `_Page.fill` keeps taking records until nothing more fits.
- **Records have no owner.** `record_rules` and the decision write-back attach a record to every repo in the
  feature's HLD, so a billing rule also binds the web app that was changed beside it.
- **A rule that names only a capability binds every repo.** `_rules` treats "names no repo" as "the whole
  product's". With 200 such rules the binding titles alone don't fit, and the coder's work stops for a person.

A bigger budget hides this and costs more on every turn. When each rule belongs to one service, 12,000 characters
hold all of that service's rules in full at 200 rules in the product (25 of 25), and 46 of 50 at 400. So
`adaptive_context` isn't what the coder is missing.

## Decision

### 1. Every rule and decision has one owner

`applies_to` gains `owner`: the component responsible for keeping the rule, or `product` for a rule every
component must keep, such as patient privacy or audit.

```yaml
applies_to:
  owner: acme-clinic/cln-membership-api   # or: product
  repos: [acme-clinic/cln-billing-api]    # optional: others that must keep it too, each named on purpose
```

- **The architect proposes the owner and G4 approves it**, because components aren't known when G2 approves the
  rule. The HLD gains one line per new rule under `## Rule owners`. ADR lines already name their repos and
  gain the same owner.
- **Write-back records what G4 approved.** It no longer copies the HLD's whole repo list.
- **A record without an owner still binds the whole product**, as today, and is listed as a gap at G4. Nothing
  stops being shown because its owner is missing.
- **A capability isn't an owner.** A rule that names only a capability goes to the repos that implement it, by
  the `implements` links. With no such link, it has no owner and the line above applies.

### 2. Context follows links from the task

```
task -> component -> the rules and decisions it owns, and the product's
                  -> its API operations, events and tables
                  -> the contracts it calls or reads        (one step, contract only)
                  -> its incidents
```

The walk stops after one step. A neighbour contributes its contract, never its own rules or decisions.

### 3. Each role has its own reach

| Role | In full | As id and title | Not given |
| --- | --- | --- | --- |
| Discovery, spec | Rules, terms and capabilities closest to the request | The other rules | Contracts |
| Architect | Product-wide records; those of the components the request is closest to | Every component: what it is for, its contracts, who depends on it | - |
| Planner | Contracts, and rules owned by the affected components | Decisions of those components | Other components |
| Coder | Everything its component owns; contracts it calls or reads | - | Other components |
| Reviewer | The same as the coder | Who depends on the component, and the rules those dependents own | Other components |
| Operations | The affected component's incidents, capabilities and decisions | Who depends on it | Other components |

The critic keeps seeing what the writer was shown, and any rule in scope the writer wasn't.

### 4. The budget is a limit

Selection ends when the role's reach is covered. If a coder needs 2,000 characters, it gets 2,000. What is left
out is reported in two groups: *didn't fit*, which people see at the gate as today, and *outside this
component*, which is only a count.

`adaptive_context` stays for the architect, whose reach is the whole product. The coder and reviewer keep the
fixed budget unless the evals show a component whose own records don't fit.

### 5. How a wrong owner is caught

Narrow context has one new risk: a rule given to the wrong component is missing where it matters. Three checks:

- **G4** shows each new rule with its owner, and lists records with none.
- **The reviewer** sees the titles of rules owned by the components that depend on the one being changed.
- **A `context` lesson** (ADR 0019, step 9 of #408) that says a record was missing also flags its owner for review.

### 6. A term knows its other names

Links only help once the component is known. Before that, the selector matches words, so "give shoppers their
money back" misses "Reverse a settled card payment" when the record is large. Proposed by Astra: the owner of a
term also keeps the names people use for it, and the records it is about.

```yaml
- term: Refund
  meaning: Money returned to the card that paid
  aliases: [money back, reverse a payment, return funds]
  records: [CAP-PAY-4, BR-PAY-14]   # optional; each must exist
```

A request that uses any of the names counts as using all of them, and ranks `records` first. It never makes a
record binding. On the existing reworded requests (4 requests, 5 sizes, `evals/knowledge/paraphrase.py`):

| | 12,000 characters | 70,000 characters |
| --- | --- | --- |
| Today | 12 of 20 | 16 of 20 |
| Aliases that share the record's words, or `records` naming it | 20 of 20 | 20 of 20 |
| Aliases that share none of the record's words, and no `records` | 12 of 20 | 16 of 20 |

So aliases do more than a budget six times larger, but only if someone connects the term to the record. A
`context` lesson that says a request missed a record proposes the alias, and a person approves it. The names were
written for these requests, so this shows the mechanism works, not how often it will.

Which other domains depend on a term isn't written here. Links already say who depends on what, and a second
copy would go stale.

## Order of work

Tracked in #446. Evals come first, in a pull request of their own (ADR 0018):

1. Cases that count records shown *outside* the component as well as those missed inside it. They should fail
   on today's selector.
2. Owners: format, G4, write-back.
3. The selector follows links and stops filling. The existing D19 cases still pass, 23 of 23.
4. Who depends on a component, given to the roles in section 3.
5. Terms carry aliases and records. This doesn't wait for 2 to 4.

It all stays behind `selector`, which is off. Trying the selector as it is today doesn't wait for this ADR: one
real feature with it off and then on, repeated once the selector follows links. Turning it on for good is a separate
decision, made on those results.

## Alternatives

- **Raise every role's budget.** It works in the synthetic test and hides the cause. The unrelated records
  are still there, and are paid for on every turn of a session.
- **Give more roles an adaptive budget** (domain assessment, program orchestration, strategist, test and incident
  work). Each needs a reach first; then a budget only if its own records don't fit. Several of these aren't model
  roles today.
- **Vector search.** Not until aliases have been measured on requests from real features.
- **Let the coder search the record itself.** Useful beside this, not instead: an agent doesn't look for a rule it
  doesn't know exists (ADR 0019).
- **A model picks the context.** The choice couldn't be reproduced or explained at a gate, and it would add a call to every
  task. Links are already recorded.
- **Split each product's record into one repo per service.** It moves approval and history for no gain. An owner
  field does the same job.

## Consequences

- Context size follows the component, not the product. A product can grow without its coders' prompts growing.
- Architects take on one more decision per rule, at G4.
- Results depend on good boundaries. If two services share a rule, it says something about the split, and the
  owner makes it visible.
- Rules recorded before this have no owner and go on binding the whole product until someone gives them one. There
  were none in the eight governance repos checked on 24 December.

## Open for review

Settled in #446, one answer each. The proposal stands if nobody objects.

| | Question | Proposal |
| --- | --- | --- |
| Q1 | Is a component a repo, or can one repo hold several? | A repo for now. The estate's `components` already name `<repo>/<part>`, so an owner may too, once a monorepo needs it |
| Q2 | Where is a rule's owner approved? | G4, in the HLD's `## Rule owners` |
| Q3 | What does a coder get of a neighbour? | Its contract only: API operations it calls, events it reads |
| Q4 | Do the coder and reviewer leave `adaptive_context`? | Yes, until an eval shows a component that doesn't fit |
| Q5 | How are records out of reach shown? | A count for the agent; the ids in the kept selection, for people |
| Q6 | Which evals decide it's better? | Nothing in reach is missed; records outside the component drop to zero for coder and reviewer |
| Q7 | Must several components keep one rule? | One owner, and the others named in `repos`. `product` only when every component must |
| Q8 | Does a term name its records, or only its aliases? | Both; `records` is optional and checked when it is written |
