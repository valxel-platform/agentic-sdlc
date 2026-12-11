"""The catch-up (T-196): signals sent while the tool couldn't receive them, and resolutions it
missed, found by asking each source what is firing now."""

import io
import json
import shutil
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from test_alarms import event

from valxel_sdlc.cloud.aws.inventory import AwsTags
from valxel_sdlc.cloud.azure.inventory import AzureResources
from valxel_sdlc.cloud.gcp.inventory import GcpAssets
from valxel_sdlc.config import load_settings
from valxel_sdlc.engine import FeatureEngine
from valxel_sdlc.ops import catch_up
from valxel_sdlc.ops.signals import from_alertmanager, from_azure_monitor, from_cloud_monitoring, from_cloudwatch
from valxel_sdlc.services import build_services

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "governance"
T0 = 1_800_000_000.0


@pytest.fixture
def engine(tmp_path):
    root = tmp_path / "governance"
    shutil.copytree(EXAMPLES, root)
    s = load_settings(mode="stub", database_url="", artifact_dir=tmp_path / "artifacts",
                      governance_source="local", governance_root=root)
    return FeatureEngine(build_services(s), InMemorySaver())


class Cloud:
    """AWS's listing: what is in ALARM per account, or an error."""

    def __init__(self):
        self.alarms: dict[str, list[dict]] = {}
        self.broken = False

    def firing(self, *, account, region):
        if self.broken:
            raise ConnectionError("no")
        return self.alarms.get(account, [])


def test_reconcile_opens_what_it_missed_and_resolves_what_cleared():
    firing = from_cloudwatch(event())[0]
    other = from_cloudwatch(event(alarm="read-throttled"))[0]
    # The listing's fingerprint may differ from the webhook's: the alarm is the same one.
    assert catch_up.reconcile([firing], [{**firing, "fingerprint": "x"}], "now") == []
    [opened, cleared] = catch_up.reconcile([firing], [other], "2026-12-11T00:00:00+00:00")
    assert opened["fingerprint"] == other["fingerprint"] and opened["status"] == "firing"
    assert cleared["fingerprint"] == firing["fingerprint"] and cleared["status"] == "resolved"
    assert cleared["at"] == "2026-12-11T00:00:00+00:00" and "missed" in cleared["detail"]
    assert opened["labels"]["caught_up"] == cleared["labels"]["caught_up"] == "true"


def test_a_missed_alarm_opens_an_incident_and_a_missed_resolution_closes_it(engine):
    cloud = Cloud()
    engine.services.aws_tags = cloud
    cloud.alarms["333333333333"] = [event()]  # production, fired while the tool was away
    out = catch_up.run(engine, clock=lambda: T0)
    [iid] = out["alarms"]["incidents"]
    [sig] = engine.services.signals.for_incident(iid)
    assert sig["status"] == "firing" and sig["labels"]["caught_up"] == "true"

    assert catch_up.run(engine, clock=lambda: T0 + 300) == {"gap_s": 0}  # no gap, not an hour yet
    cloud.alarms["333333333333"] = []  # it cleared; the OK never arrived
    out = catch_up.run(engine, clock=lambda: T0 + 3600)
    assert out["alarms"]["incidents"] == [iid]
    assert [s["status"] for s in engine.services.signals.for_incident(iid)] == ["firing", "resolved"]
    assert engine.services.alarms.firing("FARM") == []
    assert catch_up.run(engine, clock=lambda: T0 + 7200)["changes"] == 0  # nothing left to do


def test_an_unreadable_source_resolves_nothing(engine):
    cloud = Cloud()
    engine.services.aws_tags = cloud
    engine.alarm_changes(from_cloudwatch(event()))
    cloud.broken = True
    assert catch_up.run(engine, clock=lambda: T0)["changes"] == 0
    assert len(engine.services.alarms.firing("FARM")) == 1


def test_a_gap_runs_it_at_once(engine):
    cloud = Cloud()
    engine.services.aws_tags = cloud
    catch_up.run(engine, clock=lambda: T0)
    cloud.alarms["222222222222"] = [event(env="staging")]
    out = catch_up.run(engine, clock=lambda: T0 + 1200)  # 20 minutes without a run: the tool was away
    assert out["gap_s"] == 1200 and out["alarms"]["recorded"] == 1 and out["alarms"]["incidents"] == []
    assert engine.services.alarms.firing("FARM")[0]["env"] == "staging"  # G6 sees it; no incident


def grafana(status="firing"):
    return {"alerts": [{"status": status, "fingerprint": "abc", "startsAt": "2026-12-11T00:00:00Z",
                        "labels": {"alertname": "ErrorBudgetBurn", "valxel_product": "FARM",
                                   "component": "farm-field-api", "severity": "warning"},
                        "annotations": {"summary": "farm-field-api is burning its error budget"}}]}


def test_a_grafana_alert_not_resent_within_its_repeat_interval_has_cleared(engine, monkeypatch):
    monkeypatch.setattr(catch_up, "cloud_changes", lambda services, now: [])
    [sig] = from_alertmanager(grafana())
    [iid] = engine.ingest([{**sig, "seen": catch_up._iso(T0)}])
    assert catch_up.run(engine, clock=lambda: T0 + 4 * 3600)["changes"] == 0  # a resend is still due
    out = catch_up.run(engine, clock=lambda: T0 + 5 * 3600)
    assert out["grafana"] == [iid]
    assert [s["status"] for s in engine.services.signals.for_incident(iid)] == ["firing", "resolved"]


def test_a_grafana_signal_from_before_the_catch_up_is_left_alone(engine, monkeypatch):
    monkeypatch.setattr(catch_up, "cloud_changes", lambda services, now: [])
    [sig] = from_alertmanager(grafana())
    sig.pop("seen")
    engine.ingest([sig])
    assert catch_up.run(engine, clock=lambda: T0 + 30 * 86400)["changes"] == 0


def test_after_a_gap_glitchtip_issues_first_seen_during_it_open_incidents(engine, monkeypatch):
    monkeypatch.setattr(catch_up, "cloud_changes", lambda services, now: [])
    monkeypatch.setattr(catch_up, "api_token", lambda pid: "tok" if pid == "PAY" else "")
    issues = [{"id": "7", "title": "KeyError: 'amount'", "firstSeen": catch_up._iso(T0 + 600),
               "project": {"slug": "pay-ledger-api"}},
              {"id": "3", "title": "Old and known", "firstSeen": catch_up._iso(T0 - 86400),
               "project": {"slug": "pay-ledger-api"}}]
    asked = []

    class Opener:
        def open(self, req, timeout):
            asked.append((req.full_url, req.headers["Authorization"]))
            return io.BytesIO(json.dumps(issues).encode())

    monkeypatch.setattr("urllib.request.build_opener", lambda: Opener())
    catch_up.run(engine, clock=lambda: T0)  # alive, no gap yet: GlitchTip isn't asked
    assert asked == []
    out = catch_up.run(engine, clock=lambda: T0 + 3600)
    [(url, auth)] = asked
    assert url.startswith("https://errors.pay.example.dev/api/0/organizations/pay/issues/?") and auth == "Bearer tok"
    [iid] = out["alarms"]["incidents"]
    [sig] = engine.services.signals.for_incident(iid)
    assert sig["fingerprint"] == "glitchtip:PAY:7" and sig["labels"]["caught_up"] == "true"


def test_aws_lists_every_page_of_alarms_as_eventbridge_would_send_them():
    calls = []

    class CW:
        def describe_alarms(self, **kw):
            calls.append(kw)
            a = {"AlarmName": "vx-field-state-1a2b3c4d-write-throttled", "StateReason": "Threshold Crossed",
                 "AlarmDescription": event()["detail"]["configuration"]["description"]}
            return {"MetricAlarms": [a], "NextToken": "n"} if not kw.get("NextToken") else {"MetricAlarms": []}

    got = AwsTags(cloudwatch_for=lambda account, region: CW(), role="r").firing(
        account="333333333333", region="us-east-2")
    assert [c.get("NextToken") for c in calls] == [None, "n"] and calls[0]["StateValue"] == "ALARM"
    [s] = from_cloudwatch(got[0])
    assert s["fingerprint"] == from_cloudwatch(event())[0]["fingerprint"] and s["status"] == "firing"


def test_azure_reads_fired_alerts_and_their_rules_from_resource_graph():
    desc = ("valxel product=FARM feature=- resource=orders env=production consumers=farm-field-api "
            "alarm=dead-letters severity=sev2\nMessages are dead-lettering.")
    sub = "00000000-0000-0000-0000-000000000001"
    rule_id = f"/subscriptions/{sub}/resourceGroups/rg/providers/Microsoft.Insights/metricAlerts/vx-orders-dead-letters"

    def query(subscription, kql):
        assert subscription == sub
        if kql.startswith("alertsmanagementresources"):
            return [{"id": f"/subscriptions/{sub}/providers/Microsoft.AlertsManagement/alerts/a1",
                     "e": {"alertRule": rule_id.lower(), "severity": "Sev1", "startDateTime": "2026-12-11T00:00:00Z",
                           "targetResource": f"/subscriptions/{sub}/resourceGroups/rg/providers/x/orders"}}]
        return [{"id": rule_id, "name": "vx-orders-dead-letters", "description": desc}]

    [payload] = AzureResources(query).firing(account=sub)
    [s] = from_azure_monitor(payload)
    assert (s["product_id"], s["status"], s["labels"]["alarm"], s["labels"]["subscription"]) == (
        "FARM", "firing", "dead-letters", sub)


def test_gcp_reads_open_alerts_and_their_policies():
    doc = ("valxel product=FARM feature=- resource=orders env=production consumers=farm-field-api "
           "alarm=backlog severity=sev3\nThe backlog grows.")
    gets = []

    def get(project, path, workspace=""):
        gets.append(path)
        if "/alerts?" in path:
            return {"alerts": [{"state": "OPEN", "openTime": "2026-12-11T00:00:00Z",
                                "policy": {"name": "projects/p1/alertPolicies/9"}},
                               {"state": "OPEN", "policy": {"name": "projects/other/alertPolicies/1"}}]}
        return {"displayName": "vx-orders-backlog", "documentation": {"content": doc},
                "conditions": [{"displayName": "backlog"}]}

    [payload] = GcpAssets(lambda *a: [], get=get).firing(account="p1")
    assert gets[0] == 'projects/p1/alerts?filter=state%3D%22OPEN%22' and gets[1] == "projects/p1/alertPolicies/9"
    [s] = from_cloud_monitoring(payload)
    assert (s["product_id"], s["status"], s["labels"]["project"], s["at"]) == (
        "FARM", "firing", "p1", "2026-12-11T00:00:00+00:00")
