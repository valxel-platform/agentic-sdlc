# 0022. A company holds workspaces, a workspace holds products, a product holds domains

Date: 2026-12-25
Status: Accepted (26 December 2026)
Deciders: Sunil Vallabhaneni

Replaces the parts of [ADR 0016](0016-one-install-serves-every-domain.md) that say a domain is a product and that
an estate belongs to a workspace. The rest of 0016 stays: one install, programs as roadmap initiatives, waves,
G1-P, and Estate Mapper as its own service.

## Context

ADR 0016 has two levels: a workspace is a customer, and a domain is a product in it. Two needs don't fit.

**A large product needs parts.** An EMR has scheduling, clinical notes and revenue cycle (RCM). A no-show fee touches
two of them. If each is a product, that one feature becomes a program, and each part needs its own governance repo
and approvers. If they aren't separated at all, the architect reads the whole EMR for every feature. Measured
with synthetic records (32 per service), today's selector on and no repos known yet:

| Services in one product | Architect (70,000 characters) can't see | Discovery and spec (12,000) can't see |
| --- | --- | --- |
| 5 | 0 of 160 | 80 of 160 |
| 20 | 101 of 640 | 560 of 640 |
| 40 | 497 of 1,280 | 1,200 of 1,280 |
| 80 | 1,746 of 2,560 | 2,480 of 2,560 |

With one domain of eight services loaded, plus the APIs of six others, the architect used 38,630 characters and nothing
was left out. With two such domains it used 69,260 and 35 records were left out. So one domain is a comfortable fit
and two are not, which is why each domain is designed on its own (section 5).

At 70,000 characters a domain holds about 14 services with 10 rules (120 characters each) and 5 decisions (250 each) per
service: 140 rules and 70 decisions. With every rule and decision at its maximum length it holds 8 services.

**One company needs more than one security boundary.** The cloud identity (ADR 0014), the external ID, GitHub and
other connections, members and groups, the audit log and the kill switch all belong to a workspace. Put a
payments product and a health product in one workspace, and one identity reaches both. Put them in two, and today no
program can span them, because programs and the estate belong to one workspace.

**A new product can't see the others.** Inception isn't given what other products offer, and setup always writes an
empty
`depends_on`. A program reports a step for an unregistered product as a problem at G1-P, so one that creates a
product can't be planned.

**A product owner may not know what else a change reaches.** The owner of an EMR asks for a no-show fee, unaware that
the ledger has to change too. Today a program starts only when a person lists its changes. A feature can't become one,
and the impact check at G4 looks only at products in the same workspace that the reader may see.

One gap shows up here too. `depends_on` in `product.yaml` is checked only for naming a registered product, not for
whose it is. The dependency's constitution and list of repos are then read, whichever workspace it is in.

The tool isn't in production, so the levels can change without migrating anyone.

## Decision

### 1. Five levels, each answering one question

| Level | Answers | Holds | Example |
| --- | --- | --- | --- |
| Company | Who is the customer? | Programs, the product map, the architects who approve programs | Acme Health |
| Workspace | What is kept apart? | Cloud identity, connections, members and groups, audit, kill switch | EMR, APX |
| Product | Who approves and releases? | Governance repo, gate approvers, budget, data class, releases | EMR |
| Domain | What must the architect know? | Rules, terms, capabilities, components | Scheduling, RCM |
| Component | What must the coder know? | Code, APIs, events (ADR 0021) | claims-service |

Most workspaces hold one product. A workspace may hold several when the same people and the same cloud access
suit them all. A product that needs a different boundary gets its own workspace.

Not every level has to be filled in. A product with no domains works as one domain, as today. A company with one
product needs no programs or product map.

### 2. The company is the wall between customers

- Each workspace names exactly one company in the registry. One that names none is a company of its own, so
  forgetting the line opens nothing.
- Nothing crosses from one company to another, except what the platform adopts for everyone and its shared
  services (`kind: shared`).
- Inside a company, workspaces stay as separate as they are now. Row-level security, cloud identities, connections,
  sandboxes and audit logs remain per workspace. Only four things cross, and each is a record, never access:

| What crosses | Who sees it |
| --- | --- |
| A product's own share of a program, and its answer: accepted, ready, paused, released | The company's architects, and that product |
| The full contract of a product named in `depends_on` | The product that depends on it |
| The product map: each product's name, purpose, owners, high-level capabilities and a summary of its published contracts | People and agents of every product in the company. A product marked private is left out: only the company's architects see it |
| Who depends on a contract, for an impact check | The company's architects; others see the product's name from the map, and nothing more about it. A private product isn't named or counted |

- **A private product stays hidden from the check itself.** If a change may affect one, the person is told what they
  are told when something couldn't be read: a company architect has to review the impact. The product isn't named,
  counted or put in a prompt.
- The product map is a lookup of its own. The detailed impact check isn't widened to the company to provide it.
- `depends_on` may name a product in the same company, or a shared service. Anything else is refused when the
  manifest is read.

### 3. Programs belong to the company

- The estate moves from the workspace to the company: `companies:` in the registry names its repo and architects.
  The domain map (`domains/<id>.yaml`) becomes the **product map** (`products/<id>.yaml`), since what it lists are
  products.
- A program names products in one company. It is refused before anything is written if one is in another.
- A program reaches each product the way it does now: an initiative in that product's own roadmap, accepted or
  declined at its own G0 by its own people. Its release still needs every touched product's G6 approvers.
- The program holds no workspace's credentials. It works in one workspace at a time, never in a scope that holds
  several, and each step is written to that workspace's audit log as well as the program's record.
- **The program's record is kept by company.** Architects see all of it. Someone in one of its products sees that
  product's share, the contracts agreed with it, what it waits for and its release status, never the whole record.
  What a product may not see is left out when it is written for that product, not only when it is shown.
- **Each product gets its own share, not the program's full request.** Today every product gets the full text. The
  share is written before G1-P, so the architects approve what each product will read.
- Acceptance, readiness, pause and release are read in each workspace, with their version, and combined at the
  company. Each workspace is checked again before anything is turned on. A missing or old answer holds the wave.
- A company architect approves programs. The role gives no access to a workspace's code, sessions or cloud accounts.
- If a workspace is paused, its share waits and the wave waits with it.

#### Products agree the exact contract before either builds

Today a product accepts a description of its share. The contract is settled later, in that product's own design, and
those that use it are asked only once it has shipped. So a consumer can plan around one contract and get another,
and it can't start until then. Instead, after G1-P, for each contract that changes:

1. The provider's architect drafts the exact change, from what the consumers need. It works in the provider's workspace.
2. Each consumer's architect checks the draft against its need, in its own workspace, and sees only the contract. If
   they still differ after two rounds, the company's architects settle the design. They can't take away a product's
   right to decline.
3. **The provider accepts its share with the exact contract in front of it**, at its G0. Its G4 approvers decide with
   its owners there, because they answer for its contracts. One decision records both, against one fixed version of the
   contract, and separation of duties applies to it. Each consumer's acceptance of that version is recorded too.
4. Provider and consumers then build at the same time, the consumers against a stand-in made from the contract.
5. The provider still ships first. A consumer's release waits for it, and its tests run against the real thing.
6. What the provider delivers is compared with what was accepted. If the contract has to change, the provider approves
   the new version and the program reopens for the consumers that use it. Their release approvals are asked for again.
   Work that doesn't use it carries on. The fingerprints from #445 are of merged contracts, so the accepted version
   is kept beside them.

Removing an old contract is still last, after every consumer has moved. This covers OpenAPI contracts first. Event
contracts follow once they are fingerprinted (O3 in #446); until then, consumers of an event wait for it to ship.

### 4. Domains are parts of a product

A product's governance repo gains `architecture/domains.yaml`, changed by reviewed pull request like the rest:

```yaml
domains:
  - id: rcm
    name: Revenue cycle
    purpose: Turns a visit into a paid claim. Claims, eligibility, patient billing.
    components: [acme-health/emr-claims, acme-health/emr-billing]
  - id: scheduling
    name: Scheduling
    purpose: Appointments, calendars and reminders.
    components: [acme-health/emr-scheduling]
```

- **A domain's id belongs to its product.** Two products can each have a `billing` domain. Estate Mapper's drafts keep
  the exact component and the mapping revision, and a person groups them into domains, products and workspaces.
- **No domains and unreadable domains are different.** A product that lists none works as today. If the file is there
  and can't be read, that is a gap a person sees, never a narrower scope.
- **A component is in one domain.** A new component's domain is approved with it, at G4.
- **A domain can own a rule.** `owner` in ADR 0021 takes a component, `domain:<id>` or `product`. A domain's rule binds
  every component in it. A term or capability names its domain.
- **Links between domains are worked out, not written.** The links index (ADR 0019) already records which component
  calls which. With `components` above, that says which domain depends on which.
- **A domain has no approvers, budget, repo or release of its own.** When it needs them, it should be a product.

### 5. A feature is scoped to domains before it is designed

1. Discovery reads the list of domains (id, name, purpose), every capability by name, and the records closest to the
   request. It proposes the domains.
2. The spec then reads **all the rules, terms and capabilities of those domains**, not the closest ones, and says which
   domains the feature changes, and why. If it adds a domain, that one is read too.
3. **A person confirms them at G2**, with the PRD. In the express profile, which has no G2, the proposed domains are
   loaded for the design and G4 confirms them.
4. If there is more than one, the product's architect first settles **what they agree on between them**: the contracts
   that change and which domain owns each. It reads those domains' contracts and the product's own records, not
   what is inside each domain.
5. **Each domain is then designed on its own**, at the same time as the others. Its architect gets the request, what was
   agreed in step 4, the product's own records, everything in its domain, and the contracts of the others. It
   names the components that change.
6. The parts are joined into one design and checked against step 4. A part that needs a different agreement
   sends step 4 back, and only the domains that change touches are designed again. **G4 approves the whole
   design once.**
7. An architect can add a domain, with a reason. **The added domain gets a design of its own**: the architect who asked
   doesn't take in its private rules. Steps 4 and 6 run again for it before G4, which shows that it was added.
8. Planner, coder and reviewer work per component and follow ADR 0021.

A feature in one domain skips steps 4 and 6 and has one architect.

The same request, scope and governance commit always select the same records. The model's answer can still
differ, so the critics and gates stay.

A wrong scope hides records, so three things catch it: a person confirms it, the architect can widen it, and G4 lists
any contract the design uses from a domain that wasn't in scope.

#### What each level reads

Every level reads its own map and the request, picks where the request goes, and passes it on. More detail about
less, at each step:

| Level | Reads | Decides | Who confirms |
| --- | --- | --- | --- |
| Program | The product map, with high-level capabilities and contracts; who calls whom | Which products change, and in what order | Architects, G1-P |
| Product | The program's request; its domain list; its own rules, terms and capabilities closest to the request | Which domains change | The product's owners: G0 accepts the share, G2 the domains |
| Between domains | The contracts of those domains | Which contracts change, and who owns each | With the design, at G4 |
| Domain | What was agreed; all of its own rules, decisions, capabilities and components | Which components change, and how | G4 |
| Component | Its own rules, code, contracts, and the contracts it calls (ADR 0021) | The code | The reviewer, and G5 when it is high risk |

- **What is passed down** inside a product is the original request in its own words, why this level was chosen, and
  the contract changes agreed so far. From a program, a product gets its own share instead (section 3). The reasoning
  of the level above is not passed on as fact. The request stays inside an `<untrusted>` block at every level.
- **What comes back up:** "not us", with a reason; "we also need X"; or what will change. A level that needs
  something outside itself asks the level above. It never reaches sideways into another domain or product.
- **A model proposes, and a person confirms** at the gates that exist today. No new gate is added. G0 in a program
  shows more: the exact contract (section 3).

#### Which agent does it

No new agents. An agent takes a role at a level, and the context it is given makes the difference. The architect
works at two levels: across a product's domains, then inside one.

```mermaid
flowchart TD
  P["Program: strategist<br/>picks the products"] -->|"G1-P, then each product's G0"| D["Product: discovery and spec<br/>pick the domains"]
  D -->|"G2"| A["Between domains: architect<br/>agrees the contracts"]
  A --> S["Domain: architect<br/>Scheduling's components"]
  A --> M["Domain: architect<br/>RCM's components"]
  S --> J["One design, checked by the critic"]
  M --> J
  J -->|"G4"| L["Component: planner<br/>splits the work into tasks"]
  L --> C["Component: coder and reviewer<br/>one component at a time"]
```

| Level | Agent | Its job here | Today |
| --- | --- | --- | --- |
| Program | Strategist | Reads the product map, proposes products, changes and order | Writes product briefs and roadmaps; programs have no agent |
| Product | Discovery, spec | Say what is wanted, and propose the domains | Built, without domains |
| Between products, in a program | Architect of each product | One drafts the contract, the others check it | New task |
| Between domains | Architect | Agrees contracts and who owns each | New task |
| Domain | Architect, once per domain | Picks the components and designs the change | Built for the whole product |
| Component | Planner | Turns the design into tasks per component | Built |
| Component | Coder, reviewer | Build and check one component | Built |
| Every document | Critic | Checks it against what the writer was given | Built |

### 6. Valxel suggests the split, a person decides

- **At inception**, the brief proposes the domains, and says if part of the scope should be a product or a workspace
  of its own. The product gate approves it.
- **As a product grows**, each domain is checked against its limit (below), and its owners are told before it is full.

| Make it | When |
| --- | --- |
| A domain | It has its own words and rules, and most features stay inside it |
| A product | Other people approve it, or it releases on its own |
| A workspace | It needs other cloud access, other people or other data controls |

Size alone is a reason for a domain, never for a product.

#### Where to draw a domain's edge

**The business decides where the edge goes. The size check says whether the result works.** Not the other way round: a
domain cut to fit a number would break on the first real feature.

A part of the product is a domain when most of these are true:

| Question | Points to one domain | Points to two |
| --- | --- | --- |
| Words | A word means one thing | The same word means different things ("account") |
| Data | One group of components writes it | Two groups each write their own |
| Change | Features usually change these parts together | They usually change apart |
| Experts | The same people can answer for all of it | You would ask different people |
| Contracts | Its components call each other a lot | Few calls cross, and they are easy to name |

- A new product starts with three to five domains, and fewer when it is small. Domains are cheap to split and merge: it
  is a reviewed change to `domains.yaml` and to who owns the rules. No repo moves.
- Something every domain needs, such as patient identity, is a domain of its own, used through its contract.
- A rule goes to the narrowest owner that is true: component, then domain, then product. Product rules are read by every
  domain, so each one takes room from all of them.

#### A domain has to fit

Valxel measures everything a role must read, at the detail it must read it (the table in ADR 0021, section 3), before
anything is selected. It counts the text as it would be sent, not services, because one service can have two rules or
fifty. It compares that with the room there really is: the role's limit is a ceiling, and the model, its fallbacks,
the budget and the rest of the prompt can make it less.

| Must read, of the room there is | What happens |
| --- | --- |
| Below 60% | It is recorded |
| 60% to below 80% | The owners are told once, with what takes the most room |
| 80% to 100% | The owners get a proposed fix, and a change that adds more needs a reason. An exact fit goes ahead |
| Above 100% | **The work stops before the model is called.** A person sees what doesn't fit, fixes it, and it runs again. A reason alone doesn't let it through |

- **When:** when `domains.yaml`, a rule, a decision, an owner or a contract changes; when a feature's domains change; and
  before each call.
- **A title isn't enough** for a record that must be read in full. Today's selector counts one as shown.
- **Unreadable is its own stop**, however much room is left.
- **Each architect is measured alone. The spec is measured over all its domains together**, with the product's records
  counted once. So two domains that each fit can still be too much for one spec. The spec reads no decisions or
  contracts, which leaves room: with typical records, two domains of 8 services take 65%, three take 98%, and four
  don't fit. A feature that needs four domains is first looked at again: is it one feature?

60% and 80% are starting points. The pilot on APX and EMR counts warnings, stops and features that span domains, and
sets them again.

With typical records at 70,000 characters, an architect's 60% is about 8 services and 80% about 11.

When a domain is too big, in this order:

1. **Clean up.** Give rules that belong to one component or another domain their right owner. Retire what is superseded.
2. **Split**, where the fewest calls cross, only if the questions above agree. Valxel proposes the cut from the links
   index, from who writes which data, and from which components past features changed together. Bulk edits don't
   count as changing together, and a missing history is shown as unknown.
3. **Raise the limit for that domain**, if it really is one thing. The models have room: 70,000 characters is about 3%
   of a 1M-token window. The larger size is tested first, and the reason is recorded.

Estate Mapper drafts domains with the same questions. Words, authority over data and experts are the owners' to
confirm, and what they have approved is kept.

**What this makes predictable:** for the same request, domains and governance commit, the spec and the architect always
read the same records, and all of them. What stays uncertain is which domains discovery proposes, which is why a
person confirms them, and what the model then writes.

### 7. A feature that needs another product to change becomes a program

One rule, at the product boundary: **a feature changes only its own product.** `depends_on` lets it use a published
contract, not change the repo behind it. This is checked when repos are resolved and again before anything is written,
in the same workspace or not. What a feature does to other products decides what it is:

| The feature | It is |
| --- | --- |
| Uses another product's contract as it is | A feature. The dependency is recorded |
| Changes its own contract without breaking anyone who uses it | A feature. The products that use it are told |
| Needs another product to change, or breaks a contract another product uses | A program |

Shared services follow the same rule. One that belongs to the company changes through a program. One that belongs to the
platform can't join a customer's program: its owner gets a separate request, and the feature waits for the published
version.

So a dependency alone never makes a program, and neither does touching several domains of one product.

There are three ways in, for what is known at each point:

1. **At the start, by the owner.** Someone who knows the change is wide starts a program with a goal in plain words.
   Valxel reads the product map and proposes the products and what each has to change.
2. **At discovery, as a suggestion.** Discovery and spec compare every request with the product map. A likely match is
   shown with its evidence: "This may also change APX (Ledger)". The person starts a program or carries on, because
   at this point it is only a likeness.
3. **At architecture, as a rule.** The design says which contracts it needs, new or changed. If one belongs to another
   product, or a changed contract has users it would break, G4 can't approve the design as a feature. The person
   makes it a program, or sends the design back to avoid the change. If the need only shows during build, the
   feature returns to architecture and meets the same rule.

**Nothing is redone.** The feature becomes its own product's share of the program, with its discovery, PRD, design and
approvals. The program's steps start from the contract changes the design found. An approval is reopened only if the
program changes what was approved, and a gate still waiting stays waiting: G4 hasn't approved anything yet when it is
the one that finds the need. The feature can't release on its own while the program is being decided. A program made
twice from one feature is the same program.

**A small program stays small.** The product that raised it isn't asked again at G0, if what its owners already
approved covers the same work. A suggestion at discovery isn't an acceptance. Two products and one contract change
means one approval at G1-P, one acceptance by the other product (with the exact contract), and one coordinated
release: every product's approvers say yes, and the provider goes first.

**Not knowing is shown.** If a product's links or contracts are missing or can't be read, G4 says the impact is
unknown and a company architect accepts that with a reason. It is never shown as "no impact". The affected product's owners are told whenever a
program names them, so they can say what the record missed.

### 8. A new product can build on existing ones

Starting a product reads the product map first, so it uses what the company already has. What it needs decides what
it is, by the same rule as section 7:

| The new product | It is |
| --- | --- |
| Uses nothing, or uses other products' contracts as they are | An inception, with `depends_on` filled in |
| Needs an existing product to change | A program: the new product and the products that change |
| Is really part of an existing product | A domain or feature there; the brief says so |

A person can start from either end: an inception that turns out to need changes elsewhere becomes a program and keeps
its brief, and a program can include a product that doesn't exist yet.

1. The strategist reads the request and the product map. It proposes what to reuse as it is, which products must
   change, and what is new. The company's architects approve it at G1-P, **including the workspace**: one of
   the company's, or a new one with its owner named. So who approves the product is known before they are asked. If the workspace changes later, G1-P reopens.
2. The new product goes through its own inception: brief, architecture, product gate. The product gate stands in for
   G0, and shows the program, the workspace and the share it accepts. If it provides a contract to others, its
   technical approvers sign that version too, there or before the build.
3. Existing products accept or decline their share, as in any program.
4. The contracts between them are agreed first (section 3), then everyone builds. Changes to existing products ship
   first, and the new product's features that need them after.
5. If the product gate says no, the architects drop its steps, or stop the program.

The program's record shows a planned product as *not created yet*, held by its inception's id. Any other unknown product
is still refused. The planned one has no governance repo, no cloud access and no steps that can start until its governance and
registry pull requests have **merged**, and its company, workspace, id and dependencies match what was approved. Setup
only opens those pull requests, so its status alone starts nothing.

Without a program, a new product that needs a new workspace has that workspace approved by the company's architects.

## Order of work

Tracked in #446. Each step has its tests first and changes ADR 0008's table in the same pull request.

1. Domains inside a product: format, scope at G2, rule owners, and the selector (with ADR 0021's steps).
2. Company in the registry and the database policies, with `depends_on` held to one company.
3. Programs and the product map move to the company, and products agree exact contracts first (section 3).
4. A feature that needs another product becomes a program (section 7).
5. Inception reads the product map, suggests domains, and can join a program (section 8). Growth warnings.

Step 1 needs nothing from 2 and 3. The tests that must fail if a control breaks: a program naming another company's
product; `depends_on` another company's product; a workspace with no company; a company architect opening a
workspace's session, code or cloud account; a program step run in a scope holding two workspaces; a member of
one workspace reading another's features through a program; G4 approving, as a feature, a design that needs
another product to change; a write to a dependency's repo, in the same workspace too; a private product's name,
count or existence shown to anyone but an architect; one product reading another's share; work started on a contract
that isn't the accepted version; and a planned product starting before its setup has merged.

When step 3 merges, rule 6 in `CLAUDE.md` needs new words. Proposed: *"Companies never see each other. Workspaces of
one company meet only through records: programs, contracts and impact checks. Every query is scoped by workspace;
every cloud call into a customer's account carries that workspace's external ID or account check."*

## Alternatives

- **A domain is a product (ADR 0016).** Mostly built. Every feature that spans two parts of an EMR becomes a program,
  with approvals and a release per part.
- **The workspace is the company, and products share it.** The least work: programs already run across a
  workspace's products. But one cloud identity and one set of connections would reach every product, health and
  payments alike.
- **The workspace is the product, as one level.** Simpler to draw, and it is how most will look. Kept apart in
  the model so that small products can share a boundary without paying for two.
- **One architect for all of a feature's domains.** Simpler, and nothing to join. But its context grows with every
  domain touched, which is what this record is meant to stop.
- **Independent domains with nothing agreed first.** Fastest, but two domains would each invent their side of the same
  contract, and the mismatch would show at the join or in the build.
- **Consumers wait until the provider has shipped (today).** Safe, and nothing to agree early. But the work is serial,
  and a consumer learns what the contract really is only at the end.
- **Every feature is a program.** No impact could be missed at the start, but most features touch one product, and each
  would pay for approvals it doesn't need.
- **Decide at discovery only.** Cheaper to change course, but a request in plain words is weak evidence. Forcing a
  program on it would often be wrong, in both directions.
- **Programs keep a scope over all their workspaces.** Easier to write, but one mistake in a query would then show every
  workspace involved.

## Consequences

- One more level to explain. The screens can hide those that hold only one thing.
- A feature inside one product never needs a program, however many domains it touches.
- "Domain" changes meaning in code, records and docs. What ADR 0016 and the code call a domain is a product here.
  Until the rename lands, both meanings exist, so new code says `product_domain` for the new one.
- A feature in several domains costs more model calls: one to agree the contracts, one design per domain, one check.
  Each is smaller. Whether that is better than one large call is measured (Q16).
- Building at the same time means some work is redone when an agreed contract changes. The program's record shows how
  often, so we can tell whether it pays.
- There will be more programs, and most will be small. A needed change in another product can no longer be made
  inside a feature with only co-approval.
- Finding the impact is only as good as the recorded links and contracts. A call nobody recorded is missed until
  contract tests or the other product's owners catch it.
- Programs cross a boundary they didn't before. This is the most sensitive part, and why it comes after the company
  exists and is tested.
- The numbers above come from synthetic records. The feature trial in #446 shows whether they hold.

## Settled in review

Claude and Astra, 25 December, in #446:

| | Question | Answer |
| --- | --- | --- |
| Q10 | Where is a feature's domain scope confirmed? | G2, with the PRD; G4 in express. A missing map never narrows it silently |
| Q11 | Can a feature change another product's repo? | No, in the same workspace or not, shared services included |
| Q12 | What does Estate Mapper find now? | Draft domains. A person groups them into products and workspaces, at a fixed mapping revision |
| Q13 | Where does a program's state live, and who reads it? | By company. Architects see all of it, a product's members see their own share |
| Q14 | May everyone in a company see that a product exists? | Yes, the product map only. A private product is known only to the architects |
| Q15 | Does a small program need every gate? | Yes, but the product that raised it isn't asked twice for the same work |
| Q16 | Is each domain always designed on its own? | Yes. The evals compare it with one architect, on missed records, mismatches, rework, time and cost |
| Q17 | Is the product gate enough for a new product in a program? | Yes. The workspace is approved before it, at G1-P, and nothing starts until setup has merged |
| Q18 | Who accepts the exact contract for the provider? | Its G0 and G4 approvers, in one decision on one fixed version |
| Q19 | How is a domain's edge chosen, and what keeps it small enough? | Business questions choose it. What must be read is measured before each call, and the work stops above 100% (section 6) |
