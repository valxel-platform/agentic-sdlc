from types import SimpleNamespace

import pytest

from valxel_sdlc.graph.infra import aws_summary
from valxel_sdlc.ops.cost_plan import normalized, plan_from_g4


@pytest.mark.parametrize("cloud,service", [("azure", "Cosmos DB"), ("gcp", "Firestore")])
def test_approved_cloud_estimate_at_release(cloud, service):
    amounts = {"dev": 2.5, "production": 10.25}
    row = {"type": "db", "name": "orders", "service": service, "monthly_usd": amounts}
    plan = plan_from_g4({"cloud": cloud, "resources": [row], "monthly_usd": amounts, "region": "west"},
                        {"cost_usd": 44}, "owner")
    assert plan["currency"] == "USD" and plan["indicative"] and plan["region"] == "west"
    assert "aws_monthly_usd" not in plan and plan["build_usd_at_g4"] == 44
    state = {"cost_plan": plan, "artifacts": {"REL": "release", "HLD": "design"}}
    shown = aws_summary(None, state, SimpleNamespace(aws_catalog=None), "release")
    assert shown["cloud"] == cloud and shown["resources"][0]["service"] == service
    assert shown["monthly_usd"] == amounts


def test_old_aws_plan_is_still_readable():
    old = {"aws_monthly_usd": {"production": 60}}
    assert normalized(old)["monthly_usd"] == {"production": 60}
    assert normalized(old)["provider"] == "aws" and "provider" not in old
