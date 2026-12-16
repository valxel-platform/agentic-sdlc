"""ADR 0018: one pull request moves what steers the agents or what grades them, not both."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import eval_split_check as split


def test_the_config_pin_and_the_agents_code_steer_and_the_eval_code_grades():
    steering = split.steering_patterns()
    steers, grades = split.sides(["sdlc-config", "src/valxel_sdlc/agents/context.py", "src/valxel_sdlc/drift.py",
                                  "evals/cases/spec.yaml", "docs/x.md"], steering)
    assert steers == ["sdlc-config", "src/valxel_sdlc/agents/context.py"]
    assert grades == ["src/valxel_sdlc/drift.py", "evals/cases/spec.yaml"]


def test_both_sides_fail_unless_the_description_says_why(monkeypatch, tmp_path, capsys):
    both = ["sdlc-config", "src/valxel_sdlc/evals.py"]
    monkeypatch.setattr(split, "changed_files", lambda base: both)
    body = tmp_path / "body.md"
    body.write_text("Moves the config.\n")
    assert split.main(["--base", "x", "--body-file", str(body)]) == 1
    body.write_text("Eval split: waived, the config moves out of the tool with the eval rework\n")
    assert split.main(["--base", "x", "--body-file", str(body)]) == 0
    monkeypatch.setattr(split, "changed_files", lambda base: ["src/valxel_sdlc/evals.py", "docs/a.md"])
    assert split.main(["--base", "x", "--body-file", str(tmp_path / "body.md")]) == 0
