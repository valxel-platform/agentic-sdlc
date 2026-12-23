"""Exercise the actual Step 2 planner with only the estate read replaced."""

from types import SimpleNamespace
from unittest.mock import patch

from valxel_sdlc.roadmap import programs, sequence


def evaluate(omit_ledger):
    consumers = ["orders", "ledger"]
    domains = [{"id": "payments", "product": "payments", "used_by": dict.fromkeys(consumers, 1), "depends_on": {}}]
    domains.extend({"id": name, "product": name, "depends_on": {"payments": 1}, "used_by": {}} for name in consumers)
    estate = {"repo": "shop/governance", "architects": ["reviewer"], "domains": domains}
    services = SimpleNamespace(settings=SimpleNamespace(registry={d["product"]: {} for d in domains}))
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
    state = {"workspace": "shop", "steps": steps}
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
