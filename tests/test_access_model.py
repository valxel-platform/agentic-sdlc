"""Who may call a product's APIs (access_model.py, ADR 0008 fix 13): the design's '## Access' section,
the API's access.yaml, the product's record and the realm Resource built from them."""

from __future__ import annotations

from valxel_sdlc import access_model as am

REPOS = [
    {"name": "acme-emr/emr-intake", "role": "provider"},
    {"name": "acme-emr/emr-agentic", "role": "provider"},
    {"name": "acme-emr/emr-web", "role": "consumer"},
    {"name": "acme-emr/emr-triage", "role": "agent"},
]

HLD = """# HLD

## Access
- acme-emr/emr-intake: permissions intake.read, intake.write; calls acme-emr/emr-agentic
- acme-emr/emr-agentic: permissions triage.run
- acme-emr/emr-triage: calls acme-emr/emr-agentic
- role Intake clerk: intake.read, intake.write
- role Triage nurse: intake.read, triage.run

## Flag off
- nothing
"""


def test_a_complete_model_passes_g4():
    assert am.design_findings(HLD, REPOS) == []


def test_every_api_repo_needs_a_line():
    hld = HLD.replace("- acme-emr/emr-agentic: permissions triage.run\n", "")
    found = am.design_findings(hld, REPOS)
    assert any("emr-agentic serves an API" in f for f in found)


def test_a_permission_is_area_dot_verb():
    found = am.design_findings(HLD.replace("triage.run", "TriageRun"), REPOS)
    assert any("permission TriageRun" in f for f in found)


def test_a_role_uses_only_declared_permissions():
    found = am.design_findings(HLD + "", REPOS)
    assert found == []
    hld = HLD.replace("- role Triage nurse: intake.read, triage.run", "- role Triage nurse: intake.read, billing.write")
    assert any("uses billing.write, which no API declares" in f for f in am.design_findings(hld, REPOS))


def test_a_call_must_name_an_api_of_the_product():
    hld = HLD.replace("calls acme-emr/emr-agentic\n- acme-emr/emr-agentic",
                      "calls acme-emr/emr-web\n- acme-emr/emr-agentic", 1)
    assert any("calls acme-emr/emr-web, which isn't an API" in f for f in am.design_findings(hld, REPOS))


def test_an_api_already_released_may_be_called():
    hld = HLD.replace("- acme-emr/emr-agentic: permissions triage.run\n", "").replace(
        "- role Triage nurse: intake.read, triage.run", "- role Triage nurse: intake.read")
    record = {"apis": {"acme-emr/emr-agentic": {"permissions": ["triage.run"], "calls": []}}, "roles": {}}
    repos = [r for r in REPOS if r["name"] != "acme-emr/emr-agentic"]
    assert am.design_findings(hld, repos, record) == []


def test_a_new_role_that_copies_an_existing_one_is_refused():
    record = {"apis": {}, "roles": {"Clerk": ["intake.read", "intake.write"]}}
    found = am.design_findings(HLD, REPOS, record)
    assert any("role Intake clerk grants exactly what Clerk does: reuse Clerk" in f for f in found)


def test_an_api_nobody_can_reach_is_flagged():
    hld = HLD.replace("- role Triage nurse: intake.read, triage.run\n", "")
    assert any("no role grants any of acme-emr/emr-agentic" in f for f in am.design_findings(hld, REPOS))


# --- access.yaml on the branch ------------------------------------------------------------------------
LINE = am.parse(HLD)["apis"]["acme-emr/emr-intake"]

GOOD = """
audience: emr-intake
endpoints:
  GET /api/v1/intakes: intake.read
  POST /api/v1/intakes: intake.write
  GET /healthz: public
calls: [emr-agentic]
"""


def test_access_yaml_within_its_line_passes():
    assert am.config_findings(GOOD, LINE, "acme-emr/emr-intake") == []


def test_access_yaml_using_an_undeclared_permission_fails():
    found = am.config_findings(GOOD.replace("POST /api/v1/intakes: intake.write", "POST /api/v1/intakes: admin.all"),
                               LINE, "acme-emr/emr-intake")
    assert any("admin.all" in f for f in found)


def test_access_yaml_calling_an_unapproved_api_fails():
    found = am.config_findings(GOOD.replace("calls: [emr-agentic]", "calls: [emr-agentic, emr-billing]"),
                               LINE, "acme-emr/emr-intake")
    assert any("calls" in f for f in found)


def test_access_yaml_for_another_audience_fails():
    found = am.config_findings(GOOD.replace("audience: emr-intake", "audience: emr-agentic"), LINE,
                               "acme-emr/emr-intake")
    assert any("audience" in f for f in found)


def test_missing_access_yaml_fails():
    assert am.config_findings("", LINE, "acme-emr/emr-intake")


class _GitHub:
    def __init__(self, files):
        self.files = files

    def get_file(self, *, repo, path, ref):
        return self.files.get((repo, path, ref))


def test_build_checks_each_api_branch():
    gh = _GitHub({("acme-emr/emr-intake", "access.yaml", "f1"): GOOD.replace("intake.write", "admin.all")})
    results = {"T1": {"role": "provider", "repo": "acme-emr/emr-intake", "branch": "f1"},
               "T2": {"role": "consumer", "repo": "acme-emr/emr-web", "branch": "f1"}}
    found = am.build_findings(gh, HLD, results)
    assert found and all(f.startswith("T1: ") for f in found)


# --- the product's record and realm ---------------------------------------------------------------------
def test_the_record_only_grows():
    record = {"apis": {"acme-emr/emr-intake": {"permissions": ["intake.export"], "calls": []}},
              "roles": {"Intake clerk": ["intake.export"], "Auditor": ["intake.read"]}}
    merged = am.merged_record(record, HLD)
    assert merged["roles"]["Intake clerk"] == ["intake.export", "intake.read", "intake.write"]
    assert merged["roles"]["Auditor"] == ["intake.read"]
    assert merged["apis"]["acme-emr/emr-intake"]["permissions"] == ["intake.export", "intake.read", "intake.write"]


def test_record_round_trips():
    merged = am.merged_record(None, HLD)
    assert am.load_record(am.dump_record(merged)) == merged


def test_an_unreadable_record_counts_as_nothing():
    assert am.load_record("not: [valid") == {"apis": {}, "roles": {}}
    assert am.load_record("roles: {Bad: [NotAPermission]}")["roles"] == {"Bad": []}


def test_the_realm_covers_the_whole_product_and_only_approved_exchanges():
    record = {"apis": {"acme-emr/emr-billing": {"permissions": ["billing.read"], "calls": []}},
              "roles": {"Biller": ["billing.read"]}}
    params = am.realm_parameters("ACME-EMR", record, HLD)
    assert params["realm"] == "acme-emr"
    by_aud = {a["audience"]: a for a in params["apis"]}
    # Another feature's API stays in the realm: binding it never drops one.
    assert set(by_aud) == {"emr-billing", "emr-intake", "emr-agentic", "emr-triage"}
    assert by_aud["emr-intake"]["calls"] == ["emr-agentic"]
    assert by_aud["emr-agentic"]["calls"] == []  # it may not exchange for anything
    assert by_aud["emr-billing"]["calls"] == []
    assert {r["name"] for r in params["roles"]} == {"Biller", "Intake clerk", "Triage nurse"}


def test_coder_instruction_names_the_line():
    text = am.coder_instruction(HLD, "acme-emr/emr-intake")
    assert "audience emr-intake" in text and "intake.write" in text and "calls ['emr-agentic']" in text
    assert am.coder_instruction(HLD, "acme-emr/emr-web") == ""


# --- where people sign in (wave 4.4) -----------------------------------------------------------------
EDGE_REPOS = [*REPOS, {"name": "acme-emr/emr-bff", "role": "bff"}, {"name": "acme-emr/emr-mobile", "role": "mobile"}]
EDGE_HLD = HLD.replace("## Flag off", """- acme-emr/emr-bff: calls acme-emr/emr-intake, acme-emr/emr-agentic
- acme-emr/emr-mobile: calls acme-emr/emr-intake

## Flag off""")


def test_a_sign_in_repo_names_the_apis_it_calls():
    assert am.design_findings(EDGE_HLD, EDGE_REPOS) == []
    found = am.design_findings(HLD, EDGE_REPOS)
    assert any("emr-bff is where people sign in" in f for f in found)
    assert any("emr-mobile is where people sign in" in f for f in found)


def test_a_sign_in_repo_checks_no_permissions_itself():
    hld = EDGE_HLD.replace("- acme-emr/emr-bff: calls", "- acme-emr/emr-bff: permissions web.read; calls")
    assert any("give it calls only" in f for f in am.design_findings(hld, EDGE_REPOS))


def test_an_agent_that_checks_permissions_is_an_api_others_may_call():
    hld = EDGE_HLD.replace("- acme-emr/emr-triage: calls acme-emr/emr-agentic",
                           "- acme-emr/emr-triage: permissions agent.run; calls acme-emr/emr-agentic").replace(
        "- acme-emr/emr-mobile: calls acme-emr/emr-intake", "- acme-emr/emr-mobile: calls acme-emr/emr-triage").replace(
        "- role Triage nurse: intake.read, triage.run", "- role Triage nurse: intake.read, triage.run, agent.run")
    assert am.design_findings(hld, EDGE_REPOS) == []
    # Without permissions it serves nothing: calling it is refused.
    hld2 = EDGE_HLD.replace("- acme-emr/emr-mobile: calls acme-emr/emr-intake",
                            "- acme-emr/emr-mobile: calls acme-emr/emr-triage")
    assert any("calls acme-emr/emr-triage, which isn't an API" in f for f in am.design_findings(hld2, EDGE_REPOS))


def test_the_realm_has_sign_in_clients_with_exactly_their_audiences():
    roles = {r["name"]: r["role"] for r in EDGE_REPOS}
    params = am.realm_parameters("EMR", None, EDGE_HLD, roles)
    apps = {a["client"]: a for a in params["apps"]}
    assert apps["emr-bff"] == {"client": "emr-bff", "kind": "web", "calls": ["emr-agentic", "emr-intake"]}
    # A mobile app goes through the BFF: its tokens carry the BFF's audience as well as its APIs'.
    assert apps["emr-mobile"] == {"client": "emr-mobile", "kind": "mobile", "calls": ["emr-bff", "emr-intake"]}
    assert "emr-bff" not in {a["audience"] for a in params["apis"]}


def test_the_record_remembers_what_kind_of_client_each_line_is():
    roles = {r["name"]: r["role"] for r in EDGE_REPOS}
    merged = am.merged_record(None, EDGE_HLD, roles)
    assert merged["apis"]["acme-emr/emr-bff"]["kind"] == "web"
    assert merged["apis"]["acme-emr/emr-intake"]["kind"] == "api"
    assert am.load_record(am.dump_record(merged)) == merged
    # A later design without roles keeps the kind recorded.
    assert am.merged_record(merged, EDGE_HLD)["apis"]["acme-emr/emr-bff"]["kind"] == "web"
    assert am.load_record("apis: {a/b: {kind: root, permissions: [x.read]}}")["apis"]["a/b"]["kind"] == "api"


def test_sign_in_addresses_come_from_the_bff_in_that_environment_only():
    params = am.realm_parameters("EMR", None, EDGE_HLD, {r["name"]: r["role"] for r in EDGE_REPOS})
    assert am.redirect_configs(params, {}) == {"apps": {}}
    assert am.redirect_configs(params, {"emr-bff": "http://emr-bff.dev"}) == {"apps": {}}  # never plain http
    got = am.redirect_configs(params, {"emr-bff": "https://emr-bff.dev.example/"})
    assert got == {"apps": {"emr-bff": {"redirectUris": ["https://emr-bff.dev.example/login/oauth2/code/keycloak"],
                                        "postLogoutRedirectUris": ["https://emr-bff.dev.example/*"],
                                        "webOrigins": ["https://emr-bff.dev.example"]}}}


def test_the_coder_is_told_the_sign_in_client_and_the_api_audience():
    text = am.coder_instruction(EDGE_HLD, "acme-emr/emr-bff", "bff")
    assert "BFF_CLIENT_ID emr-bff" in text and "emr-bff-keycloak" in text and "acme-emr/emr-intake" in text
    assert "APP_AUDIENCE is emr-intake" in am.coder_instruction(HLD, "acme-emr/emr-intake", "provider")


def test_the_workload_audience_must_be_the_apis():
    good = "configurations:\n  env:\n    - {name: APP_AUDIENCE, value: emr-intake}\n"
    gh = _GitHub({("acme-emr/emr-intake", "workload.yaml", "f1"): good})
    assert am.audience_findings(gh, "acme-emr/emr-intake", "f1") == []
    gh = _GitHub({("acme-emr/emr-intake", "workload.yaml", "f1"): good.replace("emr-intake}", "template-api}")})
    assert "APP_AUDIENCE is 'template-api'" in am.audience_findings(gh, "acme-emr/emr-intake", "f1")[0]


def test_an_mcp_servers_endpoints_are_its_tools():
    line = {"permissions": ["care.read"], "calls": [], "problems": []}
    good = "audience: emr-care\nendpoints:\n  TOOL find_patient: care.read\ncalls: []\n"
    assert am.config_findings(good, line, "acme-emr/emr-care") == []
    assert any("TOOL <name>" in f for f in am.config_findings(good.replace("TOOL find_patient", "TOOL find-patient!"),
                                                              line, "acme-emr/emr-care"))
    hld = "## Access\n- acme-emr/emr-care: permissions care.read\n"
    text = am.coder_instruction(hld, "acme-emr/emr-care", "mcp-server")
    assert "TOOL <name>" in text and "MCP_AUDIENCE is emr-care" in text
    gh = _GitHub({("acme-emr/emr-care", "workload.yaml", "f1"):
                  "configurations:\n  env:\n    - {name: MCP_AUDIENCE, value: template-mcp-server}\n"})
    assert "MCP_AUDIENCE is 'template-mcp-server'" in am.audience_findings(gh, "acme-emr/emr-care", "f1")[0]
