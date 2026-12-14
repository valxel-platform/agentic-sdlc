"""The AWS tagging API: what is tagged valxel:product in a product's account; and the plane's alarm
queue there (ops/alarm_queues.py)."""

from __future__ import annotations

import os


class AwsTags:
    """What is tagged valxel:product in an account: [{"arn", "resource" (valxel:resource tag), "feature"}].
    `client_for(account, region)` returns a resourcegroupstaggingapi client; by default the tool
    assumes VALXEL_AWS_INVENTORY_ROLE in the account (tag:GetResources, and reading the plane's alarm
    queues *sdlc-alarms). `sqs_for(account, region)` likewise returns an SQS client."""
    PROVIDER = "aws"


    def __init__(self, client_for=None, role: str | None = None, sqs_for=None) -> None:
        self.role = role if role is not None else os.environ.get("VALXEL_AWS_INVENTORY_ROLE", "")
        self.client_for = client_for or (lambda a, r: self._assume(a, r, "resourcegroupstaggingapi"))
        self.sqs_for = sqs_for or (lambda a, r: self._assume(a, r, "sqs"))

    def _assume(self, account: str, region: str, service: str):
        import boto3  # the 'aws' extra

        creds = boto3.client("sts").assume_role(RoleArn=f"arn:aws:iam::{account}:role/{self.role}",
                                                RoleSessionName="valxel-inventory")["Credentials"]
        return boto3.client(service, region_name=region,
                            aws_access_key_id=creds["AccessKeyId"], aws_secret_access_key=creds["SecretAccessKey"],
                            aws_session_token=creds["SessionToken"])

    def alarm_messages(self, *, account: str, region: str, after: dict | None = None) -> list[dict]:
        """What the plane's AlarmRouting queued (platform-resources aws/alarm-routing-composition.yaml):
        each message's EventBridge event, and what acknowledges it. Raises if a queue can't be read."""
        sqs = self.sqs_for(account, region)
        out = []
        for url in sqs.list_queues().get("QueueUrls") or []:
            if not url.endswith("sdlc-alarms"):
                continue
            for _ in range(10):  # up to 100 a run; the rest wait for the next
                got = sqs.receive_message(QueueUrl=url, MaxNumberOfMessages=10, WaitTimeSeconds=0)
                msgs = got.get("Messages") or []
                out += [{"body": m.get("Body", ""), "ack": (url, m["ReceiptHandle"])} for m in msgs]
                if len(msgs) < 10:
                    break
        return out

    def ack_alarms(self, *, account: str, region: str, acks: list) -> dict:
        """Delete what was recorded. Returns the read position to keep (none: SQS keeps it)."""
        sqs = self.sqs_for(account, region)
        by_queue: dict[str, list[str]] = {}
        for url, receipt in acks:
            by_queue.setdefault(url, []).append(receipt)
        for url, receipts in by_queue.items():
            for i in range(0, len(receipts), 10):
                sqs.delete_message_batch(QueueUrl=url, Entries=[
                    {"Id": str(n), "ReceiptHandle": r} for n, r in enumerate(receipts[i:i + 10])])
        return {}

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
