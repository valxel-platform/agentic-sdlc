"""AWS STS: reaching a customer's account through the roles its stack made."""

from __future__ import annotations


def sts_assume(role_arn: str, *, external_id: str, session: str) -> dict:
    """Assume the role for 15 minutes and say which account answered."""
    import boto3  # the 'aws' extra

    creds = boto3.client("sts").assume_role(RoleArn=role_arn, RoleSessionName=session[:64], ExternalId=external_id,
                                            DurationSeconds=900)["Credentials"]
    return boto3.client("sts", aws_access_key_id=creds["AccessKeyId"], aws_secret_access_key=creds["SecretAccessKey"],
                        aws_session_token=creds["SessionToken"]).get_caller_identity()


def stack_version(agents_role_arn: str, *, external_id: str, session: str, role_name: str) -> int:
    """The connect stack's valxel:stack-version tag on one of its roles, read as its agents role."""
    import boto3  # the 'aws' extra

    creds = boto3.client("sts").assume_role(RoleArn=agents_role_arn, RoleSessionName=session[:64],
                                            ExternalId=external_id, DurationSeconds=900)["Credentials"]
    iam = boto3.client("iam", aws_access_key_id=creds["AccessKeyId"], aws_secret_access_key=creds["SecretAccessKey"],
                       aws_session_token=creds["SessionToken"])
    tags = {t["Key"]: t["Value"] for t in iam.list_role_tags(RoleName=role_name).get("Tags", [])}
    return int(tags.get("valxel:stack-version") or 0)


def eks_token(deploy_role_arn: str, *, external_id: str, cluster: str, session: str, region: str | None = None) -> str:
    """A token for an EKS cluster's API as the deploy role (an access entry on the plane's cluster):
    a presigned sts:GetCallerIdentity naming the cluster, good for 15 minutes (how `aws eks get-token`
    makes one). The role's own credentials last 15 minutes and are never kept."""
    import base64

    import boto3  # the 'aws' extra

    if not cluster:
        raise ValueError("which cluster: the token names it")
    creds = boto3.client("sts").assume_role(RoleArn=deploy_role_arn, RoleSessionName=session[:64],
                                            ExternalId=external_id, DurationSeconds=900)["Credentials"]
    sts = boto3.client("sts", region_name=region or "us-east-1", aws_access_key_id=creds["AccessKeyId"],
                       aws_secret_access_key=creds["SecretAccessKey"], aws_session_token=creds["SessionToken"])

    def name_the_cluster(request, **_kw):
        request.headers["x-k8s-aws-id"] = cluster

    sts.meta.events.register("before-sign.sts.GetCallerIdentity", name_the_cluster)
    url = sts.generate_presigned_url("get_caller_identity", Params={}, ExpiresIn=60, HttpMethod="GET")
    return "k8s-aws-v1." + base64.urlsafe_b64encode(url.encode()).decode().rstrip("=")
