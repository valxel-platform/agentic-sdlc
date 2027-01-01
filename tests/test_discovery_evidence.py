"""Independent checks of the discovery evidence gate (#446, sdlc-config #15)."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import discovery_evidence as ev

ROOT = Path(__file__).resolve().parents[1]


def rule(statement, source="practice: farm billing teams", ask=""):
    return (f"## Proposed rules\n- R1 (billing, high): {statement}\n"
            f"    why: A retry can charge a farmer twice.\n    source: {source}\n"
            + (f"    ask: {ask}\n" if ask else ""))


def test_explicit_evidence_and_unverified_claim():
    assert not ev.check("retry", rule("A retry must never create a duplicate charge."))
    assert not ev.check("sharing", rule("Require consent before sharing records.", "practice: privacy teams"))
    assert not ev.check("retention", rule("Keep an audit history.", "owner: pending decision",
                                          "How long should records be retained?"))
    assert not ev.check("cosmetic", "## Proposed rules\n- None: Only the help heading changes.")


@pytest.mark.parametrize("key, doc", [
    ("retry", rule("Notify support about errors.")),
    ("retry", rule("Prevent duplicate charges.", "")),
    ("retry", rule("Prevent duplicate charges.", "network: https://example.org/unsupported")),
    ("retry", rule("Prevent duplicate charges.") + rule("Something else.", "regulation: E9")),
    ("sharing", rule("Prevent duplicate charges.")),
    ("retention", rule("Keep records for seven years.", "owner: confirmed")),
    ("retention", rule("Keep records for seven years.", "practice: billing", "How long to retain?")),
    ("cosmetic", "## Proposed rules\n- None"),
    ("cosmetic", rule("Keep every export.")),
])
def test_rejects_unrelated_unfounded_and_missing_evidence(key, doc):
    assert ev.check(key, doc)


def test_each_process_reads_its_own_persona_and_stubs_cannot_pass(tmp_path):
    seen = set()
    for name in ("current", "candidate"):
        cfg = tmp_path / name
        shutil.copytree(ROOT / "sdlc-config/config", cfg)
        persona = cfg / "personas/discovery.md"
        persona.write_text(persona.read_text() + f"\n{name} marker\n")
        out = tmp_path / f"{name}.json"
        subprocess.run([sys.executable, "scripts/discovery_evidence.py", "--stub", "--out", str(out)],
                       cwd=ROOT, env={**os.environ, "VALXEL_CONFIG_DIR": str(cfg)}, check=True)
        report = json.loads(out.read_text())
        assert report["mode"] == "stub" and not report["passed"]
        assert set(report["cases"]) == {"retry", "sharing", "retention", "cosmetic"}
        seen.add(report["persona_sha256"])
    assert len(seen) == 2
