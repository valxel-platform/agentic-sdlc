"""Risk comes from what the pull requests changed, not only from what the plan listed: an unplanned
edit to a high-risk path or a dependency manifest sends the feature to G5, and a change set whose
files couldn't be listed goes to a person too."""

from valxel_sdlc.graph.phase import risk_tier


class Lane:
    def __init__(self, data_class="general", high_risk_paths=("src/auth/",)):
        self.data_class, self.high_risk_paths = data_class, high_risk_paths


PLAN = [{"id": "T1", "repo": "acme/web", "files": ["src/prefs.ts"]}]


def test_an_unplanned_high_risk_edit_is_high():
    assert risk_tier({}, Lane(), PLAN) == "low"
    assert risk_tier({}, Lane(), PLAN, changed=[("acme/web", "src/prefs.ts")]) == "low"
    assert risk_tier({}, Lane(), PLAN, changed=[("acme/web", "src/auth/session.ts")]) == "high"


def test_an_unplanned_dependency_manifest_is_high():
    assert risk_tier({}, Lane(), PLAN, changed=[("acme/web", "package.json")]) == "high"


def test_the_lane_that_owns_the_repo_decides_its_high_risk_paths():
    lanes = {"acme/billing": Lane(high_risk_paths=("ledger/",))}
    # ledger/ is risky only in the billing lane's repo.
    assert risk_tier(lanes, Lane(), PLAN, changed=[("acme/web", "ledger/x.ts")]) == "low"
    assert risk_tier(lanes, Lane(), PLAN, changed=[("acme/billing", "ledger/x.ts")]) == "high"


def test_a_regulated_lane_reached_only_by_the_actual_changes_is_regulated():
    lanes = {"acme/claims": Lane(data_class="phi")}
    assert risk_tier(lanes, Lane(), PLAN, changed=[("acme/claims", "src/x.ts")]) == "regulated"


def test_bare_paths_still_count_as_the_products_own():
    assert risk_tier({}, Lane(), PLAN, changed=["src/auth/token.ts"]) == "high"


def test_an_incomplete_file_inventory_goes_to_a_person():
    assert risk_tier({}, Lane(), PLAN, changed=[], inventory_complete=False) == "high"
    # Regulated still wins over high.
    assert risk_tier({}, Lane(data_class="payments"), PLAN, inventory_complete=False) == "regulated"


def test_a_pr_whose_files_cant_be_listed_sends_the_feature_to_g5(engine, monkeypatch):
    def broken(*, repo, number):
        raise RuntimeError("GitHub is down")

    monkeypatch.setattr(engine.services.github, "pr_files", broken)
    fid = engine.start(product_id="FARM", title="Yield chart")["feature_id"]
    v = engine.auto_drive(fid)
    assert v["risk_tier"] == "high" and "g5" in [g["gate"] for g in v["gate_decisions"]]
    assert [e for e in v["events"] if e.get("kind") == "change_inventory_incomplete"]


def test_a_pr_list_that_comes_back_empty_handed_sends_the_feature_to_g5(engine, monkeypatch):
    """pr_files returning None normally (not raising) is an unknown list too."""
    calls = []

    def first_unknown(*, repo, number):
        calls.append(number)
        return None if len(calls) == 1 else []

    monkeypatch.setattr(engine.services.github, "pr_files", first_unknown)
    fid = engine.start(product_id="FARM", title="Yield chart")["feature_id"]
    v = engine.auto_drive(fid)
    assert v["risk_tier"] == "high" and "g5" in [g["gate"] for g in v["gate_decisions"]]
    assert [e for e in v["events"] if e.get("kind") == "change_inventory_incomplete"]


def test_a_pr_list_cut_off_by_github_sends_the_feature_to_g5(engine, monkeypatch):
    real = engine.services.github.pull_request
    monkeypatch.setattr(engine.services.github, "pull_request",
                        lambda *, repo, number: {**(real(repo=repo, number=number) or {}), "changed_files": 3001})
    fid = engine.start(product_id="FARM", title="Yield chart")["feature_id"]
    v = engine.auto_drive(fid)
    assert v["risk_tier"] == "high" and [e for e in v["events"] if e.get("kind") == "change_inventory_incomplete"]


def test_regulated_still_wins_when_the_list_is_unknown():
    assert risk_tier({}, Lane(data_class="phi"), PLAN, inventory_complete=False) == "regulated"
