"""The merge train checks the whole change set before it merges anything (graph.merge_train)."""

from types import SimpleNamespace

import pytest

from valxel_sdlc.graph.merge_train import MergeBlocked, blockers, make_merge_train
from valxel_sdlc.integrations.github import StubGitHub


def change_set():
    gh = StubGitHub()
    lib = gh.open_pr(repo="o/lib", branch="feature/F-1", title="F-1", body="lib", files=[], labels=[])
    api = gh.open_pr(repo="o/api", branch="feature/F-1", title="F-1", body="api", files=[], labels=[])
    state = {"feature_id": "F-1", "pull_requests": {"lib": dict(lib), "api": dict(api)},
             "change_set": {"merge_order": ["o/lib", "o/api"]}, "gate_decisions": []}
    return gh, state, lib, api


def test_a_green_change_set_has_no_blockers():
    gh, state, *_ = change_set()
    assert blockers(SimpleNamespace(github=gh), state) == []


@pytest.mark.parametrize("break_it, says", [
    (lambda gh, pr: gh.prs[f"o/api#{pr['number']}"].update(head_sha="beef" * 10), "commits the gates didn't see"),
    (lambda gh, pr: gh.prs[f"o/api#{pr['number']}"].update(mergeable=False), "conflicts with its base branch"),
    (lambda gh, pr: gh.prs[f"o/api#{pr['number']}"].update(state="closed"), "is closed"),
])
def test_one_bad_pull_request_stops_the_train_before_anything_merges(break_it, says):
    gh, state, lib, api = change_set()
    break_it(gh, api)
    with pytest.raises(MergeBlocked, match=says):
        make_merge_train(SimpleNamespace(github=gh))(state)
    # The library, first in the merge order and fine on its own, wasn't merged either.
    assert gh.prs[f"o/lib#{lib['number']}"]["state"] == "open"
    assert not [s for s in gh.statuses if s["context"] == "valxel/gates" and s["state"] == "success"]


def test_a_retry_skips_what_already_merged():
    gh, state, lib, _ = change_set()
    gh.prs[f"o/lib#{lib['number']}"]["state"] = "merged"
    state["pull_requests"]["lib"]["state"] = "merged"
    assert blockers(SimpleNamespace(github=gh), state) == []


def test_red_ci_a_person_vouched_for_doesnt_block_the_train():
    gh, state, _, api = change_set()
    gh.ci[("o/api", api["head_sha"])] = "failure"  # judged at ci_wait, where a person may vouch for it
    assert blockers(SimpleNamespace(github=gh), state) == []
