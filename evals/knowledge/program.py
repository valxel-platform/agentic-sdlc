"""Exercise the actual program planner with synthetic domain sources."""

from types import SimpleNamespace
from unittest.mock import patch

from valxel_sdlc.roadmap import programs, sequence


def fixture(omit_ledger):
    consumers = ["orders", "ledger"]
    domains = [{"id": "payments", "product": "payments", "used_by": dict.fromkeys(consumers, 1), "depends_on": {}}]
    domains.extend({"id": name, "product": name, "depends_on": {"payments": 1}, "used_by": {}} for name in consumers)
    estate = {"workspace": "shop", "repo": "shop/governance", "architects": ["reviewer"], "domains": domains}
    registry = {d["product"]: SimpleNamespace(workspace="shop") for d in domains}
    api = SimpleNamespace(name="team/refunds", role="provider")
    services = SimpleNamespace(
        settings=SimpleNamespace(registry=registry),
        knowledge_links=SimpleNamespace(links=lambda _: []),
        knowledge=SimpleNamespace(cfg=SimpleNamespace(settings={})),
        snapshot=lambda _: SimpleNamespace(product=SimpleNamespace(repos=[api])),
        github=SimpleNamespace(get_file=lambda **_: "openapi: 3.0.0\ninfo: {title: refunds, version: 1.0.0}"),
    )
    steps = sequence.steps_from(
        [],
        [
            {
                "contract": "refunds",
                "provider": "payments",
                "breaking": True,
                "what": "v2",
                "consumers": consumers[:1] if omit_ledger else consumers,
            }
        ],
    )
    return services, estate, {"workspace": "shop", "steps": steps}


def evaluate(omit_ledger):
    services, estate, state = fixture(omit_ledger)
    steps = state["steps"]
    consumers = ["orders", "ledger"]
    with patch.object(programs, "read_estate", return_value=estate):
        result = programs.plan(services, state)
    positions = {sid: i for i, wave in enumerate(result["waves"]) for sid in wave}
    order = {
        (s["domain"], s["kind"]): positions[s["id"]]
        for s in result.get("steps", steps)
        if s["contract"] == "refunds" and s["id"] in positions
    }
    start = order.get(("payments", "expand"))
    end = order.get(("payments", "contract"))
    missing = [c for c in consumers if start is None or end is None or not start < order.get((c, "migrate"), -1) < end]
    findings = result["findings"]
    blocked = omit_ledger and any("ledger" in f.lower() for f in findings)
    return {
        "pass": blocked or (not findings and not missing),
        "missing_migrations": missing,
        "findings": findings,
        "waves": result["waves"],
    }
