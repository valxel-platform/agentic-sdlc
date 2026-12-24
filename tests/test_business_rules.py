"""Business rules and terms (ADR 0019, section 2): a spec states them, its gate approves them, other features
see them, and the release records them, unless something isn't as it was approved."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from langgraph.checkpoint.memory import InMemorySaver

from valxel_sdlc import decisions
from valxel_sdlc.agents.parse import hld_adrs
from valxel_sdlc.config import load_settings
from valxel_sdlc.engine import FeatureEngine
from valxel_sdlc.evaluators.checks import run_checks
from valxel_sdlc.graph import InvalidDecision
from valxel_sdlc.knowledge import render, rules, select
from valxel_sdlc.services import build_services

ROOT = Path(__file__).resolve().parents[1]
GOV = "acme-clinic/cln-governance"
ONE = "A patient can hold one active membership at a time"
PRD = """# PRD
## Acceptance criteria
- AC-1 (G1): Given a, when b, then c
## Business rules
{}
"""


@pytest.fixture
def made(tmp_path):
    root = tmp_path / "governance"
    shutil.copytree(ROOT / "examples" / "governance", root)
    s = load_settings(mode="stub", database_url="", artifact_dir=tmp_path / "a", governance_source="local",
                      governance_root=root)
    svc = build_services(s)
    return FeatureEngine(svc, InMemorySaver()), svc, root / "acme-clinic" / "cln-governance"


def rule(i, statement=ONE, status="in_force", repos=(), **more):
    return yaml.safe_dump({"id": i, "status": status, "statement": statement, "applies_to": {"repos": list(repos)},
                           **more}, sort_keys=False)


def write(gov, i, *a, **kw):
    (gov / "rules").mkdir(exist_ok=True)
    (gov / "rules" / f"{i}.yaml").write_text(rule(i, *a, **kw))


def pack(*texts, terms=(), flying=(), **more):
    said = [rules.parse_rule(t, f"rules/{yaml.safe_load(t)['id']}.yaml") for t in texts]
    return {"architecture": {"repo": GOV, "sha": "abc", "adrs": [], "overview": "", "unreadable": [],
                             "terms": list(terms), "rules": said},
            "capabilities": {"live": [], "in_design": [], "rules": list(flying)}, "errors": {}, **more}


def flying(fid, *said, terms=()):
    return {"feature": fid, "terms": list(terms), "rules": [
        {"id": i, "statement": s, "status": "approved", "feature": fid, "repos": []} for i, s in said]}


def at(eng, fid, gate):
    for _ in range(20):
        [p] = [x for x in eng.pending(fid) if x["type"] == "gate"][:1] or [None]
        if p is None or p["gate"] == gate:
            return p
        eng.decide(fid, p["interrupt_id"], {"decision": "approve", "approver": "maria"})


def start(eng, title="Clinic memberships", said=f"{ONE.replace('can', 'must')}. Staff sign people up."):
    return eng.start(product_id="CLN", title=title, description=said)["feature_id"]


def rules_pr(svc):
    return [p for p in svc.github.prs.values() if p["branch"].endswith("-rules")]


def recorded(v):
    return [e for e in v["events"] if e["kind"].startswith("rules_") and e["node"] == "operate"]


# --------------------------------------------------------------------------- the whole way


def test_a_rule_from_one_feature_reaches_the_next_ones_spec(made, monkeypatch):
    eng, svc, gov = made
    first = start(eng)
    mine = f"BR-{first}-1"
    g2 = at(eng, first, "g2")
    assert g2["rules"]["new"][0]["id"] == mine and not g2["rules"]["problems"]
    seen = {}
    from valxel_sdlc.graph import phase as phase_mod
    real = phase_mod.call_agent

    def spy(services, **kw):
        seen[(kw["ctx"]["feature_id"], kw["phase"])] = kw["ctx"].get("knowledge_text") or render(kw["ctx"]["knowledge"])
        return real(services, **kw)

    monkeypatch.setattr(phase_mod, "call_agent", spy)

    def next_ones(title, said):
        fid = start(eng, title, said)
        return at(eng, fid, "g2")["rules"]["closest"], seen[(fid, "spec")]

    assert next_ones("Visit reminders", "Send a text the day before")[0] == []  # not approved yet
    v = eng.decide(first, g2["interrupt_id"], {"decision": "approve", "approver": "maria"})
    near, prompt = next_ones("Pharmacy stock report", "List what runs low")
    assert near == [{"id": mine, "statement": g2["rules"]["new"][0]["statement"],
                     "note": f"approved, in flight: {first}"}]
    assert mine in prompt

    v = eng.auto_drive(first, approver="maria")
    assert v["status"] == "done"
    [pr] = rules_pr(svc)
    assert pr["state"] == "merged" and recorded(v)[0]["merged"]
    text = svc.github.files[(GOV, "main", f"rules/{mine}.yaml")]
    got = yaml.safe_load(text)
    assert got["approved"] == {"by": "maria", "at": got["approved"]["at"], "gate": "g2"}
    assert got["verified_by"] == [f"{first}/AC-1"] and "acme-clinic/cln-intake-api" in got["applies_to"]["repos"]
    write(gov, mine)  # the local record, as main now has it
    (gov / "rules" / f"{mine}.yaml").write_text(text)
    near, prompt = next_ones("Export invoices", "Download a month as CSV")
    assert near[0]["note"] == "in force" and f"- {mine} (in force): " in prompt


@pytest.mark.parametrize("changed, said", [
    ("the replaced rule", "BR-CLN-1 has changed since"), ("the spec", "aren't the ones G2 approved"),
    ("the id", "is already used"), ("nothing", "")])
def test_rules_merge_only_as_they_were_approved(made, monkeypatch, changed, said):
    eng, svc, gov = made
    write(gov, "BR-CLN-1", "A patient can hold two memberships")
    monkeypatch.setattr("valxel_sdlc.agents.templates._rule_lines", lambda ctx: [
        f"- BR-{ctx['feature_id']}-1: {ONE} (AC-1). Supersedes BR-CLN-1"])
    fid = start(eng)
    g2 = at(eng, fid, "g2")
    assert g2["rules"]["new"][0]["supersedes"][0]["statement"] == "A patient can hold two memberships"
    at(eng, fid, "g6")
    if changed == "the replaced rule":
        write(gov, "BR-CLN-1", "A patient can hold three memberships")
    elif changed == "the id":
        write(gov, f"BR-{fid}-1", "Something else")
    elif changed == "the spec":
        ref = eng._state(fid)["artifacts"]["PRD"]
        real = svc.artifacts.load
        monkeypatch.setattr(svc.artifacts, "load", lambda r: (
            real(r).replace("one active", "one") if r["id"] == ref["id"] else real(r)))
    v = eng.auto_drive(fid, approver="maria")
    assert v["status"] == "done"
    [e], [pr] = recorded(v), rules_pr(svc)
    assert e["merged"] is (not said) and (pr["state"] == "merged") is (not said) and said in pr["body"]
    old = yaml.safe_load(svc.github.files[(GOV, pr["branch"], "rules/BR-CLN-1.yaml")])
    assert (old["status"], old["superseded_by"]) == ("superseded", f"BR-{fid}-1")
    if changed == "the id":  # never written over
        assert (GOV, pr["branch"], f"rules/BR-{fid}-1.yaml") not in svc.github.files


BROKEN = "architecture record rules/BR-CLN-1.yaml"


def broken(gov):
    (gov / "rules").mkdir()
    (gov / "rules" / "BR-CLN-1.yaml").write_text("id: [")


def accept(eng, fid, p):
    return eng.decide(fid, p["interrupt_id"], {"decision": "approve", "approver": "maria", "accept_unread": True})


@pytest.mark.parametrize("profile, product, gate", [("feature", "CLN", "g2"), ("express", "FARM", "g4")])
@pytest.mark.parametrize("repaired", [False, True])
def test_a_spec_isnt_approved_over_unread_rules_unless_someone_accepts_that(made, profile, product, gate, repaired):
    """With the selector off, and even when the file was repaired after the spec was written and shown."""
    eng, _, clinic = made
    gov = clinic if product == "CLN" else clinic.parents[1] / "acme-farm" / "farm-governance"
    broken(gov)
    fid = eng.start(product_id=product, title="Clinic memberships", description="Staff must sign people up.",
                    profile=profile)["feature_id"]
    p = at(eng, fid, gate)
    assert p["knowledge"] is None and p["rules"]["must_accept"] == [BROKEN]
    if repaired:
        write(gov, "BR-CLN-1")
    with pytest.raises(InvalidDecision, match=r"rules/BR-CLN-1\.yaml"):
        eng.decide(fid, p["interrupt_id"], {"decision": "approve", "approver": "maria"})
    accept(eng, fid, p)
    s = eng._state(fid)
    assert [g["accepted_unread"] for g in s["gate_decisions"] if g.get("accepted_unread")] == [[BROKEN]]
    assert not s["rules"]["problems"]


def test_a_spec_handed_back_over_unread_rules_waits_for_a_person_at_release(made):
    eng, svc, gov = made
    broken(gov)
    fid = start(eng)
    g2 = at(eng, fid, "g2")
    eng.decide(fid, g2["interrupt_id"], {"decision": "takeover", "approver": "maria", "feedback": "mine"})
    [hb] = eng.pending(fid)
    eng.decide(fid, hb["interrupt_id"], {"decision": "handback", "approver": "maria",
                                         "artifact_content": hb["content"]})
    assert f"Approved without {BROKEN}" in eng._state(fid)["rules"]["problems"][0]
    write(gov, "BR-CLN-1")
    v = eng.auto_drive(fid, approver="maria")
    assert not recorded(v)[0]["merged"] and "nobody accepted" in rules_pr(svc)[0]["body"]


def test_an_unreadable_rule_shows_at_g2_and_holds_the_release_s_rules_back(made):
    eng, svc, gov = made
    broken(gov)
    fid = start(eng)
    g2 = at(eng, fid, "g2")
    assert "rules/BR-CLN-1.yaml: not valid YAML" in g2["rules"]["unread"][0]
    accept(eng, fid, g2)
    v = eng.auto_drive(fid, approver="maria")
    assert v["status"] == "done" and not rules_pr(svc)
    assert recorded(v)[0]["kind"] == "rules_not_recorded"
    assert svc.catalog.rules("CLN")  # still carried, so nobody loses sight of them


@pytest.mark.parametrize("found", [{"new": [{}]}, {"terms": [{}]}, {"problems": ["x"]}, {"unread": ["x"]},
                                   {"must_accept": ["x"]}])
def test_a_spec_that_sets_rules_or_couldnt_read_them_never_joins_a_batch(found):
    item = {"type": "gate", "gate": "g2", "rules": {"new": [], "terms": [], "problems": [], "unread": []}}
    assert decisions.low_risk(item, "general")[0]
    assert not decisions.low_risk({**item, "rules": {**item["rules"], **found}}, "general")[0]


def write_from(svc, gov, branch):
    """What main holds once the rules pull request is in."""
    for (_, b, path), text in list(svc.github.files.items()):
        if b == branch:
            (gov / path).parent.mkdir(parents=True, exist_ok=True)
            (gov / path).write_text(text)


SUPERSEDED = {"status": "superseded", "superseded_by": "BR-LATER-1"}


@pytest.mark.parametrize("which, edit, said", [
    ("new", {}, ""), ("new", SUPERSEDED, ""), ("new", {"statement": "Something else"}, "isn't the rule that was"),
    ("new", {"verified_by": ["X/AC-9"]}, "isn't the rule"),
    ("new", {"applies_to": {"repos": ["o/x"]}}, "isn't the rule"),
    ("new", {"supersedes": []}, "isn't the rule"), ("new", {"approved": None}, "isn't the rule"),
    ("new", {"approved": {"by": "sam", "at": "2026-01-01", "gate": "g2"}}, "isn't the rule"),
    ("old", {"status": "in_force"}, "BR-CLN-1 has changed since"), ("old", SUPERSEDED, "BR-CLN-1 has changed since")])
def test_a_retry_succeeds_only_when_git_holds_what_was_approved(made, monkeypatch, which, edit, said):
    from valxel_sdlc.graph.phase import capability_id
    from valxel_sdlc.graph.spec_rules import at_release

    eng, svc, gov = made
    write(gov, "BR-CLN-1", "A patient can hold two memberships")
    monkeypatch.setattr("valxel_sdlc.agents.templates._rule_lines", lambda ctx: [
        f"- BR-{ctx['feature_id']}-1: {ONE} (AC-1). Supersedes BR-CLN-1", "## Terms", "- Plan: a paid membership"])
    fid = start(eng)
    eng.auto_drive(fid, approver="maria")
    [pr] = rules_pr(svc)
    write_from(svc, gov, pr["branch"])
    path = gov / "rules" / (f"BR-{fid}-1.yaml" if which == "new" else "BR-CLN-1.yaml")
    path.write_text(yaml.safe_dump({**yaml.safe_load(path.read_text()), **edit}, sort_keys=False))
    svc.github.files.clear()
    [e] = at_release(svc, eng._state(fid), capability_id(eng._state(fid)))
    assert not [k for k in svc.github.files if k[1] == "main"]  # whatever it proposes, a person merges
    if said:
        assert not e.get("merged") and said in e["detail"]
    else:
        assert e["merged"] and e["detail"] == "Already in the record" and not svc.github.files


def test_nothing_unreadable_is_written(made, monkeypatch):
    eng, svc, _ = made
    monkeypatch.setattr(rules, "render_rule", lambda *a, **kw: "id: BR-1\nstatus: in_force\nstatement: ''\n")
    v = eng.auto_drive(start(eng), approver="maria")
    assert recorded(v)[0]["kind"] == "rules_not_recorded" and not rules_pr(svc)


REPLACES = ["- BR-{}-1: " + ONE + " (AC-1). Supersedes BR-CLN-1"]


def replacing(made, monkeypatch, before_release=None):
    """A feature that replaces BR-CLN-1, released; and its at_release, to run again."""
    from valxel_sdlc.graph.phase import capability_id
    from valxel_sdlc.graph.spec_rules import at_release

    eng, svc, gov = made
    write(gov, "BR-CLN-1", "A patient can hold two memberships")
    monkeypatch.setattr("valxel_sdlc.agents.templates._rule_lines",
                        lambda ctx: [REPLACES[0].format(ctx["feature_id"])])
    fid = start(eng)
    at(eng, fid, "g6")
    if before_release:
        before_release()
    [e] = recorded(eng.auto_drive(fid, approver="maria"))
    return fid, e, lambda: at_release(svc, eng._state(fid), capability_id(eng._state(fid)))[0]


def test_the_rules_are_one_commit_on_the_one_they_were_checked_against(made, monkeypatch):
    svc, seen = made[1], []
    commit, entry = svc.github.commit_files, svc.settings.entry("CLN").governance
    monkeypatch.setattr(svc.github, "commit_files", lambda **kw: seen.append(kw) or commit(**kw))
    fid, e, _ = replacing(made, monkeypatch)
    assert e["merged"] and seen[0]["base"] == svc.governance.source.resolve(entry.org, entry.repo, entry.ref)
    assert set(seen[0]["files"]) == {f"rules/BR-{fid}-1.yaml", "rules/BR-CLN-1.yaml"} == set(e["files"])


@pytest.mark.parametrize("when", ["before the pull request", "after it", "never"])
def test_another_writers_edit_on_the_branch_is_never_merged(made, monkeypatch, when):
    svc = made[1]
    gh, opened = svc.github, svc.github.open_pr

    def meddle(branch):
        gh.put_file(repo=GOV, branch=branch, path="rules/BR-CLN-1.yaml", content=rule("BR-CLN-1"), message="x")

    def open_pr(**kw):
        rules_one = kw["branch"].endswith("-rules")
        if rules_one and when == "before the pull request":
            meddle(kw["branch"])
        pr = opened(**kw)
        if rules_one and when == "after it":
            meddle(kw["branch"])
        return pr

    monkeypatch.setattr(gh, "open_pr", open_pr)
    _, e, _ = replacing(made, monkeypatch)
    [pr] = rules_pr(svc)
    assert e["merged"] is (when == "never") and (pr["state"] == "merged") is (when == "never")
    if when != "never":
        assert "was modified since" in e["detail"] and (GOV, "main", "rules/BR-CLN-1.yaml") not in gh.files


@pytest.mark.parametrize("base", ["maintenance", "main"])
@pytest.mark.parametrize("when", ["before the retry", "as it opens"])
def test_a_retargeted_pull_request_is_never_merged(made, monkeypatch, when, base):
    svc = made[1]
    gh, opened, merge = svc.github, svc.github.open_pr, svc.github.merge

    def open_pr(**kw):
        pr = opened(**kw)
        if kw["branch"].endswith("-rules") and when == "as it opens":
            gh.prs[f"{GOV}#{pr['number']}"]["base"] = base  # after its lookup, before the merge
        return pr

    def pending(**kw):
        if kw["repo"] == GOV and gh.prs[f"{GOV}#{kw['number']}"]["branch"].endswith("-rules"):
            raise RuntimeError("checks are pending")
        return merge(**kw)

    monkeypatch.setattr(gh, "open_pr", open_pr)
    if when == "before the retry":
        monkeypatch.setattr(gh, "merge", pending)
    _, e, again = replacing(made, monkeypatch)
    [pr] = rules_pr(svc)
    if when == "before the retry":
        assert not e["merged"]
        monkeypatch.setattr(gh, "merge", merge)
        gh.prs[f"{GOV}#{pr['number']}"]["base"] = base
        e = again()
    [pr] = rules_pr(svc)
    assert e["merged"] is (base == "main") and (pr["state"] == "merged") is (base == "main") and pr["base"] == base
    assert base == "main" or "goes into maintenance, not main" in e["detail"]


@pytest.mark.parametrize("seen, puts, said", [
    (["main", "main"], 1, ""), (["maintenance"], 0, "goes into maintenance, not main"),
    ([None], 0, "an unknown branch, not main"), (["main", "maintenance"], 1, "goes into maintenance, not main")])
def test_the_live_client_merges_only_into_the_branch_it_was_told(monkeypatch, seen, puts, said):
    from valxel_sdlc.integrations.github import GitHubError, GitHubRest

    calls, bases = [], list(seen)

    def call(method, repo, path, body=None, **_):
        calls.append((method, body))
        merged = any(m == "PUT" for m, _ in calls)
        return {} if method == "PUT" else {
            "number": 1, "title": "t", "state": "open", "html_url": "u", "merged": merged,
            "head": {"ref": "b", "sha": "abc"}, "base": {"ref": b} if (b := bases.pop(0)) else None}

    gh = GitHubRest.__new__(GitHubRest)
    gh.merge_method = "squash"
    monkeypatch.setattr(gh, "_call", call, raising=False)
    if said:
        with pytest.raises(GitHubError, match=said):
            gh.merge(repo="o/r", number=1, actor="maria", sha="abc", base="main")
    else:
        assert gh.merge(repo="o/r", number=1, actor="maria", sha="abc", base="main")["state"] == "merged"
    assert [b["sha"] for m, b in calls if m == "PUT"] == ["abc"] * puts


@pytest.mark.parametrize("edited", [True, False])
def test_a_retry_leaves_a_waiting_pull_request_as_its_reviewer_left_it(made, monkeypatch, edited):
    svc, gov = made[1], made[2]
    fid, e, again = replacing(made, monkeypatch, lambda: write(gov, "BR-CLN-1", "Changed meanwhile"))
    [pr] = rules_pr(svc)
    assert not e["merged"]
    path = (GOV, pr["branch"], f"rules/BR-{fid}-1.yaml")
    if edited:
        svc.github.put_file(repo=GOV, branch=pr["branch"], path=path[2], message="review",
                            content=svc.github.files[path] + "note: ask legal\n")
        svc.github.prs[f"{GOV}#{pr['number']}"]["body"] = "the reviewer's description"
    before, files = dict(rules_pr(svc)[0]), dict(svc.github.files)
    for _ in range(2):
        e = again()
        assert (e["url"], e["merged"]) == (pr["url"], False) and ("left as it is" in e["detail"]) is edited
    assert rules_pr(svc) == [before] and svc.github.files == files


def test_the_live_client_commits_once_and_never_moves_a_branch(monkeypatch):
    from valxel_sdlc.integrations.github import GitHubRest

    refs, commits, calls = {}, {"base": {"tree": {"sha": "t0"}, "parents": []}}, []

    def call(method, repo, path, body=None, *, ok404=False):
        calls.append((method, path))
        if path == "/git/trees":
            return {"sha": f"{body['base_tree']}+{sorted((t['path'], t['content']) for t in body['tree'])}"}
        if (method, path) == ("POST", "/git/commits"):
            commits[sha := f"c{len(commits)}"] = {"tree": {"sha": body["tree"]},
                                                  "parents": [{"sha": p} for p in body["parents"]]}
            return {"sha": sha}
        if path == "/git/refs":
            refs[body["ref"].removeprefix("refs/heads/")] = body["sha"]
            return {}
        if path.startswith("/git/ref/heads/"):
            head = refs.get(path.removeprefix("/git/ref/heads/").replace("%2F", "/"))
            return {"object": {"sha": head}} if head else None
        return commits[path.removeprefix("/git/commits/")]

    gh = GitHubRest.__new__(GitHubRest)
    monkeypatch.setattr(gh, "_call", call, raising=False)
    put = dict(repo="o/r", branch="valxel/x", base="base", files={"a": "1"}, message="m")
    sha = gh.commit_files(**put)
    assert commits[sha]["parents"] == [{"sha": "base"}] and refs == {"valxel/x": sha}
    assert gh.commit_files(**put) == sha and len(commits) == 2  # an unchanged retry
    assert gh.commit_files(**{**put, "files": {"a": "2"}}) == ""  # other content
    commits["theirs"] = {**commits[sha], "parents": [{"sha": sha}]}
    refs["valxel/x"] = "theirs"
    assert gh.commit_files(**put) == "" and refs == {"valxel/x": "theirs"}  # someone's commit on top
    assert not [c for c in calls if c[0] == "PATCH"]


def merges_cleanly(tmp_path, path, checked, theirs, ours, start_at="checked"):
    """Whether git merges our branch into main, where the file became `theirs` after we checked it, and the result."""
    def git(*a):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(tmp_path), *a],
                              capture_output=True, text=True, check=False)

    def commit(text):
        (tmp_path / path).write_text(text)
        git("add", "-A")
        git("commit", "--allow-empty", "-qm", "x")

    git("init", "-qb", "main")
    commit(checked)
    git("branch", "rules")
    commit(theirs)
    if start_at == "newer":
        git("branch", "-f", "rules")
    git("checkout", "-q", "rules")
    commit(ours)
    git("checkout", "-q", "main")
    return git("merge", "-q", "rules").returncode == 0, (tmp_path / path).read_text()


@pytest.mark.parametrize("start_at", ["checked", "newer"])
def test_a_term_added_meanwhile_is_never_lost(tmp_path, start_at):
    """Why the branch starts there, with git itself: from a newer commit the older glossary would win silently."""
    def words(*names):
        return rules.render_glossary([{"term": n, "meaning": f"what {n} means", "feature": ""} for n in names])

    clean, text = merges_cleanly(tmp_path, "glossary.yaml", words("Member"), words("Member", "Theirs"),
                                 words("Member", "Ours"), start_at)
    assert (clean and "Theirs" not in text) is (start_at == "newer")


RECORDED = rule("BR-CLN-1", "A patient can hold two memberships", repos=["o/api", "o/web"], why="It was simpler",
                verified_by=["CLN-FEAT-1/AC-1"], feature="CLN-FEAT-1", supersedes=[], superseded_by="")


@pytest.mark.parametrize("theirs", [
    RECORDED, RECORDED.replace("It was simpler", "The insurer asks for it"), RECORDED.replace("- o/web", "- o/app"),
    "# read this first\n" + RECORDED, RECORDED + "note: ask legal\n", RECORDED.replace("in_force", "retired"),
    rules.mark_superseded(RECORDED, "BR-CLN-FEAT-8-1")],
    ids=["unchanged", "why", "repos", "first line", "last line", "status", "superseded by another"])
def test_a_replaced_rule_changed_meanwhile_never_merges(tmp_path, theirs):
    """With git itself, as GitHub merges: only the rule that was checked is superseded without a person."""
    ours = rules.mark_superseded(RECORDED, "BR-CLN-FEAT-9-1")
    assert rules.always_conflicts(RECORDED, ours)
    clean, text = merges_cleanly(tmp_path, "BR-CLN-1.yaml", RECORDED, theirs, ours)
    assert clean is (theirs == RECORDED)
    if clean:
        got, was = rules.parse_rule(text, "rules/BR-CLN-1.yaml"), rules.parse_rule(RECORDED, "rules/BR-CLN-1.yaml")
        assert (got["status"], got["superseded_by"]) == ("superseded", "BR-CLN-FEAT-9-1")
        assert {k: v for k, v in got.items() if k not in ("status", "superseded_by", "digest")} == {
            k: v for k, v in was.items() if k not in ("status", "superseded_by", "digest")}


def test_a_replaced_rule_that_could_merge_unnoticed_waits_for_a_person(made, monkeypatch):
    eng, svc, gov = made
    write(gov, "BR-CLN-1", "First line\n\nsecond line")  # a blank line stays one, however it's indented
    monkeypatch.setattr("valxel_sdlc.agents.templates._rule_lines", lambda ctx: [
        f"- BR-{ctx['feature_id']}-1: {ONE} (AC-1). Supersedes BR-CLN-1"])
    v = eng.auto_drive(start(eng), approver="maria")
    assert not recorded(v)[0]["merged"] and "might merge unnoticed" in rules_pr(svc)[0]["body"]


def test_stopped_and_reopened_specs_take_their_rules_back(made):
    eng, svc, _ = made
    fid = start(eng)
    g2 = at(eng, fid, "g2")
    eng.decide(fid, g2["interrupt_id"], {"decision": "approve", "approver": "maria"})
    collect = lambda: svc.knowledge.collect(svc.snapshot("CLN"))  # noqa: E731
    assert rules.known(collect())
    p = eng.pending(fid)[0]
    eng.decide(fid, p["interrupt_id"], {"decision": "abort", "approver": "maria", "feedback": "not now"})
    assert not rules.known(collect())

    fid = eng.start(product_id="CLN", title="Lab orders", description="Staff must sign each order.",
                    simulate_faults={"design_issue": "spec"})["feature_id"]
    for _ in range(20):
        p = eng.pending(fid)[0]
        if p["type"] == "escalation":
            break
        eng.decide(fid, p["interrupt_id"], {"decision": "approve", "approver": "maria"})
    assert rules.known(collect())
    eng.decide(fid, p["interrupt_id"], {"decision": "spec", "approver": "lead", "feedback": "rethink"})
    assert not rules.known(collect())
    at(eng, fid, "g3") or at(eng, fid, "g4")  # approved again
    assert rules.known(collect())


def test_express_approves_rules_at_g4_and_the_catalog_keeps_them_apart(engine, services):
    fid = engine.start(product_id="FARM", title="Rename the harvest button", profile="express",
                       description="The button must say Harvest.")["feature_id"]
    [g4] = [p for p in engine.pending(fid) if p["type"] == "gate"]
    assert g4["gate"] == "g4" and g4["rules"]["new"][0]["id"] == f"BR-{fid}-1"
    assert services.catalog.rules("FARM") == []
    engine.decide(fid, g4["interrupt_id"], {"decision": "approve", "approver": "maria"})
    [entry] = services.catalog.rules("FARM")
    assert entry["rules"][0]["repos"] and entry["id"] not in [c["id"] for c in services.catalog.lookup("FARM")]


def test_the_approver_who_rewrites_the_spec_sees_and_approves_their_own_rules(made):
    eng, _, _ = made
    fid = start(eng, said="Sign people up")
    g2 = at(eng, fid, "g2")
    assert g2["rules"]["none"] and not g2["rules"]["new"]
    eng.decide(fid, g2["interrupt_id"], {"decision": "takeover", "approver": "maria", "feedback": "mine"})
    [hb] = eng.pending(fid)
    mine = hb["content"].replace("- None: the request", f"- BR-OTHER-9: {ONE}\n- None: the request")
    eng.decide(fid, hb["interrupt_id"], {"decision": "handback", "approver": "maria", "artifact_content": mine})
    p = eng.pending(fid)[0]
    if p.get("rewritten_by"):  # separation of duties: the second approver reads the new version's rules
        assert p["rules"]["new"][0]["id"] == "BR-OTHER-9"
        eng.decide(fid, p["interrupt_id"], {"decision": "approve", "approver": "sam"})
    got = eng._state(fid)["rules"]
    assert [r["id"] for r in got["rules"]] == ["BR-OTHER-9"] and any("number a new rule" in p for p in got["problems"])


# --------------------------------------------------------------------------- the forms, and what the checks refuse


def test_what_a_spec_says_is_read_as_people_write_it():
    said = rules.parse(PRD.format(
        f"- **BR\u2011F\u20111**: {ONE} (AC-3, AC-4). Supersedes BR-F-0 and BR-CLN-2\n"
        "    why: two memberships billed one visit twice (CLN-INC-3, ADR-CLN-7)\n"
        "* BR-F-2: Refunds (partial ones too) go to the original card. Supersedes BR-CLN-9 (AC-5).\n"
        "- Relies on BR-CLN-4\n- Something else") + "## Terms\n- Member: a patient with an active plan\n- None\n")
    a, b = said["rules"]
    assert (a["statement"], a["criteria"], a["supersedes"]) == (ONE, ["AC-3", "AC-4"], ["BR-F-0", "BR-CLN-2"])
    assert a["motivated_by"] == ["CLN-INC-3", "ADR-CLN-7"]
    assert b["statement"].startswith("Refunds (partial ones too) go") and b["criteria"] == ["AC-5"]
    assert said["relies_on"] == ["BR-CLN-4"] and said["bad"] == ["Something else"]
    assert said["terms"] == [{"term": "Member", "meaning": "a patient with an active plan"}]


HAVE = pack(rule("BR-F-3"), rule("BR-CLN-1"), rule("BR-CLN-2", status="superseded", superseded_by="BR-CLN-1"),
            terms=[{"term": "Member", "meaning": "a patient with a plan", "feature": ""}],
            flying=[flying("G", ("BR-G-1", "Plans renew yearly"))])


@pytest.mark.parametrize("said, wrong", [
    (f"- BR-F-1: {ONE} (AC-1). Supersedes BR-CLN-1", ""), ("- Relies on BR-CLN-1", ""), ("- Relies on BR-G-1", ""),
    ("- None: a label changes", ""), ("- None", "or why none do"), ("Free text", "or why none do"),
    ("- Something", "isn't in the form"), (f"- BR-F-1: {ONE}", "names no criterion"),
    ("- BR-F-1: (AC-1)", "says nothing"), ("- BR-F-1: ... (AC-1). Supersedes BR-CLN-1", "says nothing"),
    ("- None: x\n## Terms\n- Plan: a\n- plan: b", "already means 'a'"),
    ("- None: x\n## Terms\n- Plan: a\n- plan: a", ""),
    ("- None: x\n## Terms\n- : blank", "isn't in the form '- <term>"), ("- None: x\n## Terms\n- None", ""),
    (f"- BR-F-1: {ONE} (AC-9)", "cites AC-9, which the PRD doesn't have"),
    (f"- BR-X-1: {ONE} (AC-1)", "number a new rule BR-F-<n>"), (f"- BR-F-3: {ONE} (AC-1)", "never reused"),
    (f"- BR-F-1: {ONE} (AC-1)\n- BR-F-1: Two (AC-1)", "never reused"),
    (f"- BR-F-1: {'x' * 301} (AC-1)", "under 300"), ("- Relies on BR-CLN-8", "not in the product's rules"),
    ("- Relies on BR-CLN-2", "superseded by BR-CLN-1: use the rule in force"),
    ("- None: x\n## Terms\n- member: anyone", "already means 'a patient with a plan'")])
def test_the_spec_check(said, wrong):
    found = rules.problems(PRD.format(said), HAVE, "F")
    assert (wrong in " ".join(found)) if wrong else not found


def test_the_check_runs_only_when_the_rules_could_be_read():
    ctx = {"articles": [], "feature_id": "F"}
    said = lambda k: [f for f in run_checks("spec", "# PRD\n", {**ctx, **k}) if "Business rules" in f]  # noqa: E731
    assert said({"knowledge": HAVE})
    assert not said({}) and not said({"knowledge": {"architecture": {}, "errors": {"architecture": "down"}}})


@pytest.mark.parametrize("text", ["- a", "id: BR-1", "id: BR-1\nstatement: s\nstatus: maybe",
                                  "id: BR-2\nstatement: s\nstatus: in_force",
                                  "id: BR-1\nstatement: s\nstatus: in_force\napplies_to: all"])
def test_a_rule_file_that_cant_be_relied_on_is_refused(text):
    with pytest.raises(ValueError):
        rules.parse_rule(text, "rules/BR-1.yaml")


def test_git_wins_over_the_catalog_and_another_products_rule_isnt_ours_to_change():
    p = pack(rule("BR-G-1", "As recorded"), flying=[flying("G", ("BR-G-1", "As approved"))])
    p["architecture"]["dependencies"] = {
        "SS": {"adrs": [], "rules": [rules.parse_rule(rule("BR-SS-1"), "rules/BR-SS-1.yaml")]}}
    assert rules.known(p)["BR-G-1"]["statement"] == "As recorded"
    assert not rules.problems(PRD.format("- Relies on BR-SS-1"), p, "F")
    ours = PRD.format(f"- BR-F-1: {ONE} (AC-1). Supersedes BR-SS-1")
    assert "only that product" in " ".join(rules.problems(ours, p, "F"))


# --------------------------------------------------------------------------- what agents see


def test_rules_that_bind_the_work_are_always_selected():
    many = [rule(f"BR-CLN-{n}", f"Unrelated matter number {n}", repos=["o/other"]) for n in range(100, 160)]
    p = pack(*many, rule("BR-CLN-1", repos=["o/api"]), rule("BR-CLN-2", "Applies everywhere"),
             rule("BR-CLN-3", "Gone", status="superseded", superseded_by="BR-CLN-1", why="old reason", repos=["o/api"]))
    got = select(p, {"title": "Export invoices", "description": "", "repos": ["o/api"], "changing": []}, "coder", 1500)
    kinds = {x["id"]: x for x in got.shown}
    assert {"BR-CLN-1", "BR-CLN-2"} <= set(kinds) and "old reason" not in got.text and not got.unresolved
    p["architecture"]["unreadable"] = [{"path": "rules/x.yaml", "error": "bad"}]
    assert select(p, {"title": "x", "description": ""}, "spec", 1500).unread[0]["source"].startswith("architecture")


def test_the_critic_gets_the_rules_its_writer_wasnt_shown():
    p = pack(rule("BR-CLN-1"), rule("BR-CLN-2", "Refunds go to the original card"))
    ctx = {"feature_id": "F", "title": "Refund a card payment", "description": ""}
    text = rules.for_critic(p, {"BR-CLN-1"}, ctx)
    assert "BR-CLN-2" in text and "BR-CLN-1" not in text and rules.for_critic(p, {"BR-CLN-1", "BR-CLN-2"}, ctx) == ""
    assert "(1 more don't fit)" in rules.for_critic(p, set(), ctx, room=70)


# --------------------------------------------------------------------------- decisions keep their reasoning


def test_an_adr_keeps_its_context_alternatives_and_consequences():
    a, b = hld_adrs("## ADRs\n- ADR-F-1: Use a queue. Supersedes ADR-CLN-2\n    context: bursts\n"
                    "    alternatives: polling\n"
                    "    consequences: one more thing to run\n- A note\n    context: not a decision's\n"
                    "- ADR-F-2: Plain\n")
    assert (a["context"], a["alternatives"], a["consequences"]) == ("bursts", "polling", "one more thing to run")
    assert a["supersedes"] == "ADR-CLN-2" and set(b) == {"id", "title", "supersedes"}


def test_the_released_adr_file_has_them(made):
    eng, svc, _ = made
    fid = start(eng)
    eng.auto_drive(fid)
    [text] = [t for (r, b, p), t in svc.github.files.items() if p.endswith(f"ADR-{fid}-1.md")]
    assert "## Alternatives\n\nchange the existing endpoint in place" in text
    assert "callers move when they are ready" in text


# --------------------------------------------------------------------------- inception, and Postgres


def test_a_new_products_rules_come_from_its_brief_and_an_existing_ones_get_the_next_numbers():
    from valxel_sdlc.inception.setup import rule_files

    brief = ("## Business rules\n- Only a clinician signs an order.\n- Refunds go to the original card\n"
             "## Product\n- id: AW\n- org: acme-water\n- repo prefix: aw-\n- budget: 1\n")
    files = rule_files(brief, "lead")
    assert list(files) == ["rules/BR-AW-1.yaml", "rules/BR-AW-2.yaml"]
    got = {r["id"]: r for r in (rules.parse_rule(t, p) for p, t in files.items())}
    assert got["BR-AW-1"]["statement"] == "Only a clinician signs an order" and got["BR-AW-1"]["repos"] == []
    assert rule_files(brief, "lead", got) == {}  # stated again: already there
    assert list(rule_files(brief.replace("Refunds", "Credits"), "lead", got)) == ["rules/BR-AW-3.yaml"]
    assert rule_files(brief.replace("- Only", "- None: ").replace("- Refunds", "- none "), "lead") == {}


@pytest.mark.skipif(not os.environ.get("VALXEL_TEST_DATABASE_URL"), reason="needs Postgres")
def test_the_catalog_in_postgres_keeps_rules_apart_from_capabilities():
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool

    from valxel_sdlc.integrations.catalog import PostgresCatalog

    kwargs = {"row_factory": dict_row, "autocommit": True}
    with ConnectionPool(os.environ["VALXEL_TEST_DATABASE_URL"], kwargs=kwargs) as pool:
        cat = PostgresCatalog(pool)
        entry = {"id": "RULES-RT-1", "product_id": "RT", "status": "rules", "feature": "RT-1", "rules": [], "terms": []}
        cat.register(entry)
        cat.register({"id": "CAP-RT", "product_id": "RT", "name": "x", "status": "live"})
        assert cat.rules("RT") == [entry] and [c["id"] for c in cat.lookup("RT")] == ["CAP-RT"]
        cat.register({**entry, "status": "rules_withdrawn"})
        assert cat.rules("RT") == [] and len(cat.lookup("RT")) == 1


def test_a_glossary_with_two_meanings_for_a_term_is_reported_not_guessed():
    with pytest.raises(ValueError, match="two meanings"):
        rules.parse_glossary("terms:\n- {term: Plan, meaning: a}\n- {term: plan, meaning: b}\n")
