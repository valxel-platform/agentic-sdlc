"""The connect stack's updater role (valxel_sdlc.cloud_access.StackClient) on AWS: CloudFormation
change sets from the account's cloud-access bucket, as that role for 15 minutes."""

from __future__ import annotations

import hashlib
import json


class AwsStackClient:
    """StackClient as the account's updater role, assumed for 15 minutes with the workspace's external ID."""

    def __init__(self, *, workspace: str, account: str, region: str, external_id: str) -> None:
        import boto3  # the 'aws' extra

        role = f"arn:aws:iam::{account}:role/valxel/valxel-{workspace}-updater"
        creds = boto3.client("sts").assume_role(RoleArn=role, RoleSessionName=f"valxel-{workspace}-update"[:64],
                                                ExternalId=external_id, DurationSeconds=900)["Credentials"]
        kw = {"aws_access_key_id": creds["AccessKeyId"], "aws_secret_access_key": creds["SecretAccessKey"],
              "aws_session_token": creds["SessionToken"], "region_name": region}
        self.cfn, self.s3 = boto3.client("cloudformation", **kw), boto3.client("s3", **kw)

    def bucket(self, stack):
        outs = self.cfn.describe_stacks(StackName=stack)["Stacks"][0].get("Outputs", [])
        return next((o["OutputValue"] for o in outs if o["OutputKey"] == "CloudAccessBucketName"), "")

    def object_sha256(self, bucket, key):
        body = self.s3.get_object(Bucket=bucket, Key=key)["Body"].read()
        return hashlib.sha256(body).hexdigest()

    def current_template(self, stack):
        body = self.cfn.get_template(StackName=stack, TemplateStage="Original")["TemplateBody"]
        return body if isinstance(body, str) else json.dumps(body)

    def current_parameters(self, stack):
        return [p["ParameterKey"] for p in self.cfn.describe_stacks(StackName=stack)["Stacks"][0].get("Parameters", [])]

    def parameters(self, stack):
        got = self.cfn.describe_stacks(StackName=stack)["Stacks"][0].get("Parameters", [])
        return {p["ParameterKey"]: p.get("ParameterValue", "") for p in got}

    def create_change_set(self, stack, name, url, params, role_arn):
        self.cfn.create_change_set(StackName=stack, ChangeSetName=name, TemplateURL=url, Parameters=params,
                                   RoleARN=role_arn, ChangeSetType="UPDATE",
                                   Capabilities=["CAPABILITY_NAMED_IAM"])

    def describe_change_set(self, stack, name):
        got = self.cfn.describe_change_set(StackName=stack, ChangeSetName=name)
        changes = [{"logical_id": c["ResourceChange"].get("LogicalResourceId", ""),
                    "action": c["ResourceChange"].get("Action", ""),
                    "replacement": c["ResourceChange"].get("Replacement", "")}
                   for c in got.get("Changes", []) if "ResourceChange" in c]
        return {"status": got.get("Status", ""), "reason": got.get("StatusReason", ""), "changes": changes}

    def execute_change_set(self, stack, name):
        self.cfn.execute_change_set(StackName=stack, ChangeSetName=name)

    def delete_change_set(self, stack, name):
        self.cfn.delete_change_set(StackName=stack, ChangeSetName=name)

    def stack_status(self, stack):
        return self.cfn.describe_stacks(StackName=stack)["Stacks"][0]["StackStatus"]
