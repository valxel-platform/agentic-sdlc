"""Step 10. Score the planner and the actual approval boundary with synthetic records."""

import json
import os
from types import SimpleNamespace
from unittest.mock import Mock, patch

from valxel_sdlc.roadmap import programs, sequence

from .program import evaluate, fixture


def omitted():
    services, estate, state = fixture(True)
    del estate["domains"][0]["used_by"]["ledger"]
    estate["domains"][2]["depends_on"] = {}
    edge = {
        "type": "calls",
        "product_id": "ledger",
        "from_product": "",
        "to_product": "payments",
        "from_kind": "repo",
        "to_kind": "repo",
        "from_id": "team/books",
        "to_id": "team/refunds",
    }
    services.knowledge_links.links = lambda visible: [edge] if "ledger" in visible else []
    with patch.object(programs, "read_estate", return_value=estate):
        result = programs.plan(services, state)
    return any("missing consumer ledger" in message for message in result["findings"])


def changed():
    services, estate, state = fixture(False)
    services.program_ask = Mock(return_value="child")
    state.update(program_id="PROG-1", title="Refunds")
    state["steps"] += sequence.steps_from([], [{"contract": "books", "provider": "ledger"}])
    original = services.github.get_file()
    # Keep provider identities distinct even though both have one API.

    def snapshot(pid):
        repo = SimpleNamespace(name=f"team/{pid}", role="provider")
        return SimpleNamespace(product=SimpleNamespace(repos=[repo]))

    services.snapshot = snapshot
    with patch.object(programs, "read_estate", return_value=estate):
        plan = programs.plan(services, state)
        if plan["findings"]:
            return False
        # Same version and operations. Only the response schema changed.
        services.github.get_file = lambda repo, **_: (
            original + "\ncomponents: {schemas: {Refund: {type: integer}}}" if repo == "team/payments" else original
        )
        answer = programs.asks(services, {**state, **plan})
        if answer.goto != "reassess" or services.program_ask.called:
            return False
        with (
            patch.object(programs, "interrupt", return_value={"decision": "abort", "approver": "reviewer"}) as gate,
            patch.object(programs, "_record", return_value=({}, [])),
        ):
            programs.reassess(services, {**state, **plan, **answer.update})
        packet = gate.call_args.args[0]
    return packet["gate"] == "g1p" and set(packet["reopened"]) == {
        "payments-expand-refunds",
        "orders-migrate-refunds",
        "ledger-migrate-refunds",
        "payments-contract-refunds",
    }


def main():
    with patch.dict(os.environ, VALXEL_PROGRAM_ASSESSMENTS="1"):
        scores = {
            "complete": evaluate(False)["pass"],
            "omitted": evaluate(True)["pass"],
            "record_only": omitted(),
            "changed": changed(),
        }
    print(json.dumps(scores, indent=2))
    return 0 if all(scores.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
