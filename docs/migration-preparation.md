# Preparing an Estate Mapper program (D1 and D2)

Deploy the Estate Mapper POST /v1/estate/plan endpoint first. Program planning reads the approved
estate Git revision and sends exact component assignments within that workspace. A mismatch with
the current graph requires a new map review. Standalone workspaces retain their last approved
mapping on the mapping thread for redrafts. Portfolio programs still require an estate.

G1-P shows each draft package and its blocking reason. Its preparation list contains the package,
the approved map commit (revision) and a fingerprint of the package components, owning domain
and product (map_id). Inspect source_commits, scope, contracts_to_keep, readiness, acceptance and
rollout. Write characterization tests against those sources, collect the results and complete the
listed checks. Preparation is a human workflow. It launches no implementation initiative.

To clear a hold, submit the original package as programs/<program>/packages/<package-id>.yaml
in the estate governance repo. Keep the draft fields intact except for the following changes.

- Set status to released and remove blocked_by.
- Copy map_id from the preparation entry into mapping_id.
- Add evidence with references to the passing characterization and readiness checks.

An owner reviews and merges this record. The tool checks the package and the presence of evidence.
Reviewers verify the evidence itself. Retry G1-P on the original program. The draft retains its
original status for audit. Unrelated repository commits do not invalidate the package. If you
change a pinned source revision, even for tests alone, replan and review the new source_commits.
Tests in a separate repository leave those pins unchanged.

A changed package approval before dispatch returns the program to G1-P. At cutover, a hold
keeps releases dark and records the earlier decisions. Restore the approved mapping and package,
then retry for fresh release approvals. Abort and replan if the change was intentional.

Migration execution defaults off. Keep VALXEL_MIGRATION_EXECUTION unset until the relevant evaluation
passes. With the setting at 1 all included packages must be released before program approval. Approval
is checked again before dispatch and cutover. Ordinary programs need no Mapper or migration setting.

## Review a domain catalog (D5, D7, D11)

Deploy Estate Mapper with the rule preservation changes in #24 and the annotation fix in #25.
When an estate entry and the registry agree on a product, the domains gate lists the
governance repositories that will receive catalog proposals. Review each linked pull request
in the mapping record. The estate holds the map and stages catalogs for unregistered domains.
An existing staged copy remains in Git. Once the owner merges catalog.yaml into product
governance, remaps use that copy. Before opening any PR, the recorder checks the files it plans
to write against their versions at review time. Unrelated commits are retained on the new base.
If a file conflicts, the mapping record lists its domain under `held`. Other domains can proceed. A mismatched registry
entry or unreadable catalog also holds just its domain. The gate shows the reason and the
recorder leaves that domain's files alone. A missing registry domain keeps the catalog in
estate staging until registration is complete.

Daily refresh ignores revision and citation line changes alone. If a catalog PR already awaits
review, refresh lists the domain under `held` and skips a second proposal. The next daily
refresh reads the affected repositories again, even without a new push. Correct invalid
catalogs or registry entries in their owning repositories to clear the hold.

For a standalone product, use Mapper's single-domain handoff and review catalog.yaml in
the product governance repo. Use the lowercase product id as the domain when the registry
has no domain field. Pass the merged file as --current on subsequent standalone handoffs.

Edit an active component's rules list and leave rule_base intact. Owners can link a rule
to a separately approved business rule and to repository-relative test files.

```yaml
rules:
  - text: Warn the grower when the field limit is exceeded
    origin: owner
    business_rule: BR-FARM-1
    tests: [tests/test_field_limit.py]
```

Run `valxel estate catalog --product FARM` with the configured governance source.
It reads the catalog and linked rules at one governance commit without contacting Mapper.
Check the rule status and verified_by criteria. A missing link needs review. A present
test file means Mapper found the path at the component commit. Only a test run can
show whether the assertions passed. Merging the catalog leaves business rule approval
with the existing gates.
