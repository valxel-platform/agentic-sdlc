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
