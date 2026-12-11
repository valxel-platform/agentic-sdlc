"""The AWS tagging API: what is tagged valxel:product in a product's account; and the alarms firing
there, for the tool's catch-up (ops/catch_up.py)."""

from __future__ import annotations

import os


class AwsTags:
    """What is tagged valxel:product in an account: [{"arn", "resource" (valxel:resource tag), "feature"}].
    `client_for(account, region)` returns a resourcegroupstaggingapi client; by default the tool
    assumes VALXEL_AWS_INVENTORY_ROLE in the account (tag:GetResources and cloudwatch:DescribeAlarms
    only). `cloudwatch_for(account, region)` likewise returns a cloudwatch client."""

    def __init__(self, client_for=None, role: str | None = None, cloudwatch_for=None) -> None:
        self.role = role if role is not None else os.environ.get("VALXEL_AWS_INVENTORY_ROLE", "")
        self.client_for = client_for or (lambda a, r: self._assume(a, r, "resourcegroupstaggingapi"))
        self.cloudwatch_for = cloudwatch_for or (lambda a, r: self._assume(a, r, "cloudwatch"))

    def _assume(self, account: str, region: str, service: str):
        import boto3  # the 'aws' extra

        creds = boto3.client("sts").assume_role(RoleArn=f"arn:aws:iam::{account}:role/{self.role}",
                                                RoleSessionName="valxel-inventory")["Credentials"]
        return boto3.client(service, region_name=region,
                            aws_access_key_id=creds["AccessKeyId"], aws_secret_access_key=creds["SecretAccessKey"],
                            aws_session_token=creds["SessionToken"])

    def firing(self, *, account: str, region: str) -> list[dict]:
        """Every alarm in ALARM in the account and region, as EventBridge would deliver its state change
        (ops.signals.from_cloudwatch keeps Valxel's). Raises if the list can't be read whole."""
        cw = self.cloudwatch_for(account, region)
        out, token = [], ""
        while True:
            kw = {"StateValue": "ALARM", "AlarmTypes": ["MetricAlarm", "CompositeAlarm"]}
            if token:
                kw["NextToken"] = token
            res = cw.describe_alarms(**kw)
            for a in (res.get("MetricAlarms") or []) + (res.get("CompositeAlarms") or []):
                at = a.get("StateUpdatedTimestamp")
                out.append({"detail-type": "CloudWatch Alarm State Change", "account": account, "region": region,
                            "detail": {"alarmName": a.get("AlarmName", ""),
                                       "state": {"value": "ALARM", "reason": a.get("StateReason", ""), "timestamp":
                                                 at.isoformat() if hasattr(at, "isoformat") else str(at or "")},
                                       "configuration": {"description": a.get("AlarmDescription", "")}}})
            token = res.get("NextToken") or ""
            if not token:
                return out

    def tagged(self, *, product_id: str, account: str, region: str) -> list[dict]:
        client = self.client_for(account, region)
        out, token = [], ""
        while True:
            kw = {"TagFilters": [{"Key": "valxel:product", "Values": [product_id]}], "ResourcesPerPage": 100}
            if token:
                kw["PaginationToken"] = token
            res = client.get_resources(**kw)
            for m in res.get("ResourceTagMappingList") or []:
                tags = {t["Key"]: t["Value"] for t in m.get("Tags") or []}
                out.append({"arn": m["ResourceARN"], "resource": tags.get("valxel:resource", ""),
                            "feature": tags.get("valxel:feature", "")})
            token = res.get("PaginationToken") or ""
            if not token:
                return out
