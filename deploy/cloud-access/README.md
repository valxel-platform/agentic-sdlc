# A workspace's cloud-access repository

What Valxel may do in a customer's AWS accounts is the connect stack (`deploy/customer-stack.yaml`).
The customer makes it with one click. From version 6, each later version is a file in the workspace's
cloud-access repository, approved in GitHub by a person, and applied by Valxel. Nobody runs an update
by hand. The code is `valxel_sdlc.cloud_access`; the threat model is ADR 0008, "Connect stack
versions".

## What's in the repository

| Path | What it is |
| --- | --- |
| `aws/nonprod.yaml` | The non-prod account's copy: `valxel cloud-access render` with that account's settings locked |
| `aws/prod.yaml` | The prod account's copy: the same template, prod's settings |
| `.github/workflows/cloud-access.yml` | `src/valxel_sdlc/cloud_access_workflow.yml`, written there when the repository is set up |

Its GitHub environments:

| Environment | Required reviewers | Deployment branches | Variables |
| --- | --- | --- | --- |
| `cloud-access-nonprod` | The products' G4 approvers | `main` only | `AWS_REGION`, `UPLOAD_ROLE_ARN`, `CLOUD_ACCESS_BUCKET` (non-prod stack's outputs) |
| `cloud-access-prod` | The products' G6 approvers | `main` only | The same, from the prod stack |

Prevent self-review is off: the approver isn't the one who wrote the change (an agent did).

## How a change goes

The pipeline does all of this (`valxel_sdlc.cloud_access_flow`); `valxel cloud-access` does each
step by hand.

0. The first time a design needs it, the provisioning worker makes the repository, behind the
   approved G4. Each account's stack must name it: connecting from inception fills in
   `CloudAccessRepo` and `CloudAccessEnvironment`; an account connected before needs those two set
   once, and G4's wait says so.
1. A design names the actions its own services need (`iam:` lines). G4 shows them, marking the ones
   that read data. After G4, Valxel commits them to both copies as a pull request and merges it. Its
   review lists what changes, careful items first: who may use a role, IAM itself, a limit, reading
   data, anything not limited to the workspace's tag.
2. Merged, the workflow's non-prod job waits for its environment's approval. The G4 approver approves
   in GitHub, where GitHub shows the commit. The job uploads `aws/nonprod.yaml` to the non-prod
   bucket, named by its SHA-256.
3. `valxel cloud-access apply` (the provisioning worker) checks the approval, then the file, then
   CloudFormation's change set, and applies it. It marks the commit `cloud-access / nonprod`.
4. At G6, Valxel starts the prod job for that commit. The G6 approver approves in GitHub. The job checks
   the mark and that prod's copy differs only in its settings, then uploads, and Valxel applies.

## Before relying on it: four checks in a test account

These decide that the controls hold. Run them once in a spare AWS account and a test GitHub org, with
the stack made with `CloudAccessRepo` set.

1. **A template sent inline is refused.** As the updater role:
   `aws cloudformation create-change-set --stack-name valxel-<ws> --change-set-name t --template-body file://deploy/customer-stack.yaml --role-arn <execution role> --capabilities CAPABILITY_NAMED_IAM`
   must fail with AccessDenied. The same with `--template-url` pointing at another bucket must fail.
2. **Only the environment uploads.** In a workflow job with no environment, or with another one,
   `configure-aws-credentials` with the upload role must fail. As any other role in the account,
   `aws s3 cp x s3://<bucket>/stacks/x.yaml` must fail.
3. **Valxel's GitHub Apps can't approve or loosen the environments.** With the Delivery App's
   installation token: `POST /repos/<repo>/actions/runs/<id>/pending_deployments` must fail. With the
   Provisioning App's: `PUT /repos/<repo>/environments/cloud-access-prod` with no reviewers must fail.
   If it succeeds, the repository must be outside the Provisioning App's installation once it's set up
   (the org owner removes it from the App's repository list).
4. **A locked setting can't move.** As the updater role, a change set from the bucket with
   `ParameterKey=ValxelPrincipalArn,ParameterValue=<another role>` must fail in CloudFormation's Rules.
