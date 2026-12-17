"""An agent's tools: approved at G4, held to on the branch and set on every deploy (agent_tools.py, T-19)."""

import json

import pytest

from valxel_sdlc import agent_tools
from valxel_sdlc.graph.infra import _apply_capacity

REPO, MCP = "acme-emr/emr-triage", "acme-emr/emr-care-mcp"
REPOS = [{"name": REPO, "role": "agent"}, {"name": MCP, "role": "mcp-server"}]
HLD = f"## Agent tools\n- {REPO}: read care__find_patient, care__list_open_tasks; propose care__create_task\n"
YAML = """name: emr-triage
tools:
  read_only: [care__find_patient, care__list_open_tasks]
  approval: [care__create_task]
"""


def test_an_approved_line_passes_and_tells_the_coder():
    assert agent_tools.design_findings(HLD, REPOS) == []
    [line] = agent_tools.parse_agent_tools(HLD)
    assert line["read"] == ["care__find_patient", "care__list_open_tasks"] and line["propose"] == ["care__create_task"]
    said = agent_tools.coder_instruction(HLD, REPO)
    assert "care__find_patient" in said and "never a wildcard" in said
    assert agent_tools.coder_instruction(HLD, MCP) == ""


@pytest.mark.parametrize("line,says", [
    ("read care__*", "name each tool exactly"),
    ("read Find Patient", "not a tool name"),
    ("read care__a; propose care__a", "either read or propose"),
    ("write care__a", "say read <tools> or propose"),
    ("read none; propose none", "names no tools"),
])
def test_unsafe_or_vague_lines_are_refused(line, says):
    found = agent_tools.design_findings(f"## Agent tools\n- {REPO}: {line}\n", REPOS)
    assert any(says in f for f in found), found


def test_every_agent_repo_needs_a_line():
    [f] = agent_tools.design_findings("", REPOS)
    assert "say which tools it reads with" in f
    assert "isn't an agent repo" in agent_tools.design_findings(HLD.replace(REPO, MCP), REPOS)[0]
    assert agent_tools.design_findings(f"## Agent tools\n- {REPO}: propose care__*\n", REPOS) == []


def test_the_branch_may_not_allow_more_than_the_design():
    [line] = agent_tools.parse_agent_tools(HLD)
    assert agent_tools.config_findings(YAML, line) == []
    promoted = YAML.replace("read_only: [care__find_patient, care__list_open_tasks]",
                            "read_only: [care__find_patient, care__create_task]")
    assert "lets care__create_task run without a person; the HLD has it proposed" in \
        agent_tools.config_findings(promoted, line)[0]
    more = YAML.replace("approval: [care__create_task]", "approval: [care__create_task, billing__refund]")
    assert "allows billing__refund" in agent_tools.config_findings(more, line)[0]
    assert "missing" in agent_tools.config_findings("", line)[0]
    wild = agent_tools.parse_agent_tools(f"## Agent tools\n- {REPO}: propose care__*\n")[0]
    assert agent_tools.config_findings("tools: {approval: [care__close_task]}", wild) == []


def test_build_findings_and_deploy_settings(services):
    services.github.files[(REPO, "feature/F-1", "agent.yaml")] = YAML.replace(
        "approval: [care__create_task]", "approval: [care__create_task, billing__refund]")
    from valxel_sdlc.graph.phase import agent_tools_findings, agent_tools_instruction

    results = {"T1": {"repo": REPO, "role": "agent", "branch": "feature/F-1"}}
    [f] = agent_tools_findings(services, {"hld_text": HLD}, results)
    assert f.startswith("T1: ") and "billing__refund" in f
    assert agent_tools_instruction({"hld_text": HLD}, {"role": "agent", "repo": REPO})
    assert agent_tools.binding_configs(YAML) == {
        "allowedTools": json.dumps(["care__create_task", "care__find_patient", "care__list_open_tasks"]),
        "readOnlyTools": json.dumps(["care__find_patient", "care__list_open_tasks"]), "factCheckTool": ""}
    # A wildcard never reaches the read list, and no file means no tools.
    assert json.loads(agent_tools.binding_configs("tools: {read_only: ['care__*']}")["readOnlyTools"]) == []
    assert agent_tools.binding_configs("") == {
        "allowedTools": "[]", "readOnlyTools": "[]", "factCheckTool": ""}
    services.github.files[(REPO, "abc", "agent.yaml")] = YAML
    target = {"component": "emr-triage", "project": "emr", "namespace": None, "pipeline": ("dev", "staging", "production")}
    got = _apply_capacity(services, type("Snap", (), {"capacity": {}})(), target, "dev", repo=REPO, role="agent", ref="abc")
    assert json.loads(got["settings"]["readOnlyTools"]) == ["care__find_patient", "care__list_open_tasks"]


def test_the_agent_component_type_sets_both_variables():
    from pathlib import Path

    import yaml

    f = Path(__file__).resolve().parents[1] / "examples/governance/valxel-platform/sdlc-governance/platform/openchoreo/component-types.yaml"
    agent = next(d for d in yaml.safe_load_all(f.read_text()) if d and d["metadata"]["name"] == "agent")
    env = agent["spec"]["resources"][0]["template"]["spec"]["template"]["spec"]["containers"][0]["env"]
    # OpenChoreo 1.3: the component's dependencies' variables, then the agent's own two.
    assert env.startswith("${dependencies.toContainerEnvs() + [")
    assert '{"name": "AGENT_ALLOWED_TOOLS", "value": environmentConfigs.allowedTools}' in env
    assert '{"name": "AGENT_READ_ONLY_TOOLS", "value": environmentConfigs.readOnlyTools}' in env
    assert '{"name": "AGENT_FACT_CHECK_TOOL", "value": environmentConfigs.factCheckTool}' in env


DOMAIN = f"## Agent tools\n- {REPO}: read care__find_patient, terms__check_change; propose care__create_task; " \
    "domain fhir-r4 check terms__check_change\n"


def test_a_named_domain_reaches_the_coder_the_branch_and_the_deploy():
    """VX-21: the domain is one the product already maintains, approved with the tools; the coder
    copies it, the branch may not name another, and the deploy sets the check tool."""
    [line] = agent_tools.parse_agent_tools(DOMAIN)
    assert line["domain"] == {"standard": "fhir-r4", "check": "terms__check_change"} and not line["problems"]
    said = agent_tools.coder_instruction(DOMAIN, REPO)
    assert "standard 'fhir-r4', check 'terms__check_change'" in said and "Never write an ontology" in said
    assert "Its domain is none." in agent_tools.coder_instruction(HLD, REPO)
    good = """tools:
  read_only: [care__find_patient, terms__check_change]
  approval: [care__create_task]
domain: {standard: fhir-r4, check: terms__check_change}
"""
    assert agent_tools.config_findings(good, line) == []
    assert "domain is none; the HLD's is" in agent_tools.config_findings(good.replace(
        "domain: {standard: fhir-r4, check: terms__check_change}", "domain: none"), line)[0]
    [plain] = agent_tools.parse_agent_tools(HLD)  # a branch may not add a domain the design didn't name
    added = YAML + "domain: {standard: x, check: care__find_patient}\n"
    assert "the HLD's is none" in agent_tools.config_findings(added, plain)[0]
    assert agent_tools.binding_configs(good)["factCheckTool"] == "terms__check_change"
    # A check the read list doesn't name runs nowhere.
    assert agent_tools.binding_configs(good.replace("read_only: [care__find_patient, terms__check_change]",
                                                    "read_only: [care__find_patient]"))["factCheckTool"] == ""


@pytest.mark.parametrize("part,says", [
    ("domain fhir-r4", "say domain none, or domain <standard> check"),
    ("domain fhir-r4 check terms__check_change", "also name it under read"),
])
def test_a_domain_needs_its_check_named_and_read_only(part, says):
    found = agent_tools.design_findings(f"## Agent tools\n- {REPO}: read care__find_patient; {part}\n", REPOS)
    assert any(says in f for f in found), found
    assert agent_tools.design_findings(f"## Agent tools\n- {REPO}: read care__find_patient; domain none\n", REPOS) == []
