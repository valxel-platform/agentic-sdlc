"""Cloud alarms from each data plane's own queue (T-199): read with the tool's identity there, kept
only when the source vouches for them, acknowledged once recorded."""

import base64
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
from valxel_sdlc.ops import alarm_queues
from valxel_sdlc.services import build_services

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "governance"
FIXTURES = Path(__file__).resolve().parent / "fixtures"


@pytest.fixture
def engine(tmp_path):
    root = tmp_path / "governance"
    shutil.copytree(EXAMPLES, root)
    s = load_settings(mode="stub", database_url="", artifact_dir=tmp_path / "artifacts",
                      governance_source="local", governance_root=root)
    return FeatureEngine(build_services(s), InMemorySaver())


class Queues:
    """An installation's inventory: what each (account, region) queue holds, what was acknowledged."""

    PROVIDER = "aws"

    def __init__(self):
        self.held: dict[tuple[str, str], list[str]] = {}
        self.acked: list = []
        self.broken = False

    def alarm_messages(self, *, account, region, after=None):
        if self.broken:
            raise ConnectionError("no")
        return [{"body": b, "ack": (account, region, n)} for n, b in enumerate(self.held.pop((account, region), []))]

    def ack_alarms(self, *, account, region, acks, after=None):
        self.acked += acks
        return {}


def test_each_planes_queue_is_read_and_acknowledged_once_recorded(engine):
    q = Queues()
    engine.services.aws_tags = q
    q.held[("333333333333", "us-east-2")] = [json.dumps(event())]  # FARM's production account
    out = alarm_queues.run(engine)
    assert out == {"read": 1, "recorded": 1} and q.acked == [("333333333333", "us-east-2", 0)]
    [sig] = engine.services.alarms.firing("FARM")
    assert sig["env"] == "production" and engine.services.signals.open_incidents("FARM")
    assert {k[2] for k in alarm_queues.sources(engine.services) if k[0] == "aws"} >= {"us-east-1"}  # Route 53's


def test_an_alarm_the_source_doesnt_vouch_for_is_dropped(engine):
    q = Queues()
    engine.services.aws_tags = q
    # Another account's event in this account's queue, and a product that doesn't run here.
    other = event()
    other["account"] = "999999999999"
    elsewhere = event()
    elsewhere["detail"]["configuration"]["description"] = elsewhere["detail"]["configuration"]["description"].replace(
        "product=FARM", "product=PAY")
    q.held[("333333333333", "us-east-2")] = [json.dumps(other), json.dumps(elsewhere), "not json"]
    assert alarm_queues.run(engine) == {"read": 3, "recorded": 0}
    assert len(q.acked) == 3 and engine.services.alarms.firing("FARM") == []



def test_security_findings_in_a_planes_queue_open_incidents_but_stay_off_the_alarm_board(engine):
    """S-16: Inspector and GuardDuty findings routed to the plane's queue. They open incidents, as
    from their push routes, and never go on the alarm board G6 reads."""
    from test_guardduty_signals import finding

    q = Queues()
    engine.services.aws_tags = q
    other = finding(account="999999999999")  # another account's finding in this account's queue
    unmapped = finding(workload="")  # on the account itself: no component
    q.held[("333333333333", "us-east-2")] = [json.dumps(finding(workload="farm-field-api")),
                                             json.dumps(other), json.dumps(unmapped)]
    assert alarm_queues.run(engine) == {"read": 3, "recorded": 2}
    assert engine.services.alarms.firing("FARM") == []
    assert [i for i in engine.services.signals.open_incidents("FARM")]
    assert len(q.acked) == 3


def test_each_clouds_security_findings_are_parsed_from_its_queue():
    """What the GCP subscription and the Azure event hub hold: SCC's notification data (not a push
    envelope) and Defender's exported alerts, batched or alone, in either case of field names."""
    push = json.loads((FIXTURES / "gcp" / "scc-threat.json").read_text())
    data = json.loads(base64.b64decode(push["message"]["data"]))
    [s] = [x for parse in alarm_queues.PARSERS["gcp"] for x in parse(data)]
    assert s["source"] == "scc" and s["labels"]["project"] == "farm-prod"
    alert = json.loads((FIXTURES / "azure" / "defender-alert.json").read_text())
    exported = {k[:1].upper() + k[1:]: v for k, v in alert["properties"].items()}  # PascalCase, no wrapper
    for body in (alert, exported, {"records": [exported]}):
        [s] = [x for parse in alarm_queues.PARSERS["azure"] for x in parse(body)]
        assert s["source"] == "defender" and s["component"] == "farm-field-worker"
        assert s["labels"]["subscription"].endswith("aa03")

def test_what_cant_be_recorded_is_read_again(engine, monkeypatch):
    q = Queues()
    engine.services.aws_tags = q
    q.held[("333333333333", "us-east-2")] = [json.dumps(event())]

    def fails(*a, **kw):
        raise RuntimeError("database away")

    monkeypatch.setattr(engine, "alarm_changes", fails)
    with pytest.raises(RuntimeError):
        alarm_queues.run(engine)
    assert q.acked == []


def test_an_unreadable_queue_waits_for_the_next_run(engine):
    q = Queues()
    q.broken = True
    engine.services.aws_tags = q
    assert alarm_queues.run(engine) == {"read": 0, "recorded": 0}


def test_another_clouds_planes_arent_read_here(engine):
    q = Queues()
    q.PROVIDER = "gcp"
    engine.services.aws_tags = q
    q.held[("333333333333", "us-east-2")] = [json.dumps(event())]
    assert alarm_queues.run(engine) == {"read": 0, "recorded": 0}


def test_aws_reads_the_alarm_queues_and_deletes_in_batches():
    calls = []

    class SQS:
        def list_queues(self):
            return {"QueueUrls": ["https://sqs/111/orders", "https://sqs/111/vx-sdlc-alarms"]}

        def receive_message(self, QueueUrl, **kw):
            calls.append(QueueUrl)
            return {"Messages": [{"Body": "{}", "ReceiptHandle": f"r{n}"} for n in range(10)]} if len(calls) == 1 \
                else {"Messages": [{"Body": "{}", "ReceiptHandle": "r10"}]}

        def delete_message_batch(self, QueueUrl, Entries):
            calls.append(("delete", len(Entries)))

    aws = AwsTags(sqs_for=lambda account, region: SQS(), role="r")
    got = aws.alarm_messages(account="111", region="us-east-2")
    assert calls == ["https://sqs/111/vx-sdlc-alarms"] * 2 and len(got) == 11  # not the product's own queue
    assert aws.ack_alarms(account="111", region="us-east-2", acks=[m["ack"] for m in got]) == {}
    assert calls[2:] == [("delete", 10), ("delete", 1)]


def test_gcp_pulls_and_acknowledges_the_planes_subscription():
    incident = (FIXTURES / "gcp" / "monitoring-incident-open.json").read_text()
    posts = []

    def post(project, path, body, workspace=""):
        posts.append((project, path, body))
        if path.endswith(":pull"):
            data = base64.b64encode(incident.encode()).decode()
            return {"receivedMessages": [{"ackId": "a1", "message": {"data": data}}]}
        return {}

    gcp = GcpAssets(lambda *a: [], post=post)
    [m] = gcp.alarm_messages(account="farm-prod")
    assert json.loads(m["body"]) == json.loads(incident) and m["ack"] == "a1"
    gcp.ack_alarms(account="farm-prod", acks=["a1"])
    assert [p[1] for p in posts] == ["projects/farm-prod/subscriptions/valxel-sdlc-alarms:pull",
                                     "projects/farm-prod/subscriptions/valxel-sdlc-alarms:acknowledge"]
    assert posts[1][2] == {"ackIds": ["a1"]}


def test_azure_reads_each_alarm_hub_from_the_last_place_recorded():
    reads = []

    def read(subscription, namespace, positions):
        reads.append((namespace, positions))
        return [("0", 41, "{}"), ("0", 42, "{}")]

    def query(subscription, kql):
        assert "microsoft.eventhub/namespaces" in kql and "-alarms" in kql
        return [{"name": "vx-cln-prod-alarms"}]

    az = AzureResources(query, read)
    got = az.alarm_messages(account="sub", after={"vx-cln-prod-alarms": {"0": 40}})
    assert reads == [("vx-cln-prod-alarms", {"0": 40})] and len(got) == 2
    assert az.ack_alarms(account="sub", acks=[m["ack"] for m in got], after={"vx-cln-prod-alarms": {"0": 40}}) == \
        {"vx-cln-prod-alarms": {"0": 42}}
