"""Threats in what runs: Amazon GuardDuty's findings open incidents for the component, through the
same account-token endpoint as Inspector's (security tracker S-07)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from valxel_sdlc.api.app import create_app
from valxel_sdlc.ops.signal_tokens import derive
from valxel_sdlc.ops.signals import from_guardduty
from valxel_sdlc.web.auth import AuthConfig

ACCOUNT = "333333333333"


def finding(severity=8.0, archived=False, workload="cln-intake-api", account=ACCOUNT):
    resource = {"resourceType": "EKSCluster", "eksClusterDetails": {"name": "acme-prod"}}
    if workload:
        resource["kubernetesDetails"] = {"kubernetesWorkloadDetails": {
            "name": workload, "namespace": "dp-acme-clinic-prod", "type": "deployments"}}
    return {"version": "0", "detail-type": "GuardDuty Finding", "source": "aws.guardduty", "account": account,
            "region": "us-east-2", "time": "2026-12-16T10:00:00Z",
            "detail": {"id": "f1", "arn": f"arn:aws:guardduty:us-east-2:{account}:detector/d/finding/f1",
                       "type": "Execution:Runtime/NewBinaryExecuted", "title": "A new binary was executed",
                       "description": "A container ran a binary that wasn't in its image.", "severity": severity,
                       "region": "us-east-2", "updatedAt": "2026-12-16T10:00:00Z", "resource": resource,
                       "service": {"archived": archived, "count": 1}}}


def test_a_high_threat_on_a_workload_becomes_a_signal_for_its_component():
    [s] = from_guardduty(finding())
    assert s["component"] == "cln-intake-api" and s["severity"] == "sev2" and s["category"] == "security"
    assert s["status"] == "firing" and s["labels"]["account"] == ACCOUNT and s["labels"]["cluster"] == "acme-prod"
    assert "fId=f1" in s["url"] and s["fingerprint"].startswith("guardduty:arn:aws:guardduty")
    assert from_guardduty(finding(severity=9.5))[0]["severity"] == "sev1"
    assert from_guardduty(finding(archived=True))[0]["status"] == "resolved"
    # Medium and low stay in GuardDuty; other events and bad severities are nothing.
    assert from_guardduty(finding(severity=5.0)) == [] and from_guardduty(finding(severity="x")) == []
    assert from_guardduty({"detail-type": "Inspector2 Finding"}) == []
    # An account-level finding names no component: kept, for someone to map.
    assert from_guardduty(finding(workload=""))[0]["component"] == ""


def test_the_endpoint_takes_guardduty_findings_only_with_that_accounts_token(engine, monkeypatch):
    client = TestClient(create_app(engine, auth=AuthConfig(mode="dev", secret="x" * 40), web_dist=None))
    monkeypatch.setenv("VALXEL_SIGNALS_TOKEN", "t0k")
    assert client.post("/api/signals/inspector", json=finding()).status_code == 401
    token = derive("t0k", "account", ACCOUNT)
    r = client.post("/api/signals/inspector", json=finding(), headers={"authorization": f"Bearer {token}"})
    assert r.status_code == 202 and r.json()["signals"] == 1
    # Another account's token can't raise this account's finding.
    other = derive("t0k", "account", "444444444444")
    assert client.post("/api/signals/inspector", json=finding(),
                       headers={"authorization": f"Bearer {other}"}).status_code == 401
