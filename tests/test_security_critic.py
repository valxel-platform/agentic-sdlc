"""The security critic judges designs at G4 and code at G5, and the design checklist asks for each
way in to be checked against STRIDE (security tracker S-02, S-03)."""

from __future__ import annotations

from pathlib import Path

from valxel_sdlc.agents.roles import PHASE_SPECS
from valxel_sdlc.evaluators import rubrics

SKILLS = Path(__file__).resolve().parents[1] / "plugins" / "valxel" / "skills"


def test_the_security_critic_judges_the_design_and_the_build():
    assert "valxel:security-critic" in PHASE_SPECS["architecture"].critic_skills
    assert "valxel:security-critic" in PHASE_SPECS["build"].critic_skills
    text = (SKILLS / "security-critic" / "SKILL.md").read_text()
    assert "name: security-critic" in text and "user-invocable: false" in text


def test_every_valxel_skill_a_phase_uses_ships_in_the_plugin():
    used = {s.split(":", 1)[1] for spec in PHASE_SPECS.values() for s in spec.critic_skills + spec.skills
            if s.startswith("valxel:")}
    assert used <= {p.name for p in SKILLS.iterdir() if (p / "SKILL.md").is_file()}


def test_the_design_checklist_requires_stride_for_each_way_in():
    item = {i.id: i for i in rubrics.for_phase("architecture")}["stride"]
    assert item.must and "spoofing" in item.text
