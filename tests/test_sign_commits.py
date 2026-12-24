"""The App makes an agent's unsigned commits again, so GitHub signs them (GitHubRest.sign_commits, ADR 0008)."""

import json
from io import BytesIO
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.parse import unquote

import pytest

from valxel_sdlc.graph import phase
from valxel_sdlc.integrations.github import GitHubRest, StubGitHub

APP, BRANCH = "valxel[bot]", "feature/X-1"
ZERO = "0" * 40


class Repo:
    """One branch off main at `m0`, its commits and who pushed them, behind GitHub's REST routes."""

    def __init__(self):
        self.commits, self.pushes, self.head, self.calls = {}, [], "", []
        self.signs, self.total, self.move_to = True, None, ""

    def push(self, *shas, by=APP, signed=False, parents=None):
        before = self.head or ZERO
        for sha in shas:
            onto = [{"sha": p} for p in parents or [self.head or "m0"]]
            self.commits[sha] = {"sha": sha, "parents": onto, "commit": {
                "message": f"work {sha}\n", "tree": {"sha": f"t-{sha}"}, "verification": {"verified": signed}}}
            self.head = sha
        self.pushes.insert(0, {"actor": {"login": by}, "before": before, "after": self.head})
        return self

    def line(self):
        """The branch's commits, oldest first."""
        out, todo = [], [self.head]
        while todo:
            c = self.commits.get(todo.pop())
            if c and c not in out:
                out.insert(0, c)
                todo += [p["sha"] for p in c["parents"]]
        return out

    def open(self, req, timeout=None):
        path = unquote(req.full_url.split("/repos/o/r", 1)[1])
        body = json.loads(req.data) if req.data else None
        self.calls.append((req.get_method(), path, body))
        out = self.route(req.get_method(), path, body)
        if out is None:
            raise HTTPError(req.full_url, 404, "err", {}, BytesIO(b"{}"))
        return _Resp(out)

    def route(self, method, path, body):
        if path == "":
            return {"default_branch": "main"}
        if path == f"/git/ref/heads/{BRANCH}":
            made = any(c[1] == "/git/commits" for c in self.calls)
            return {"object": {"sha": self.move_to if made and self.move_to else self.head}} if self.head else None
        if path == f"/compare/main...{self.head}":
            line = self.line()
            return {"merge_base_commit": {"sha": "m0"}, "commits": line, "total_commits": self.total or len(line)}
        if path == f"/activity?ref=refs/heads/{BRANCH}&per_page=100":
            return self.pushes
        if (method, path) == ("POST", "/git/commits"):
            sha = f"s{len(self.commits)}"
            self.commits[sha] = {"sha": sha, "parents": [{"sha": p} for p in body["parents"]], "commit": {
                "message": body["message"], "tree": {"sha": body["tree"]}, "verification": {"verified": self.signs}}}
            return {"sha": sha, "verification": {"verified": self.signs}}
        if (method, path) == ("PATCH", f"/git/refs/heads/{BRANCH}"):
            self.pushes.insert(0, {"actor": {"login": APP}, "before": self.head, "after": body["sha"]})
            self.head = body["sha"]
            return {}
        raise AssertionError(f"no route {method} {path}")


class _Resp(BytesIO):
    def __init__(self, out):
        super().__init__(json.dumps(out).encode())


def sign(repo):
    gh = GitHubRest(SimpleNamespace(token=lambda org: "t"), opener=repo)
    return gh.sign_commits(repo="o/r", branch=BRANCH, app=APP, trailer="Valxel-Feature: X-1")


def writes(repo):
    return [c for c in repo.calls if c[0] != "GET"]


def test_an_agents_commits_are_made_again_by_the_app_with_the_same_content():
    repo = Repo().push("a", "b")
    assert sign(repo) == ""
    line = repo.line()
    assert [c["commit"]["tree"]["sha"] for c in line] == ["t-a", "t-b"]
    assert [[p["sha"] for p in c["parents"]] for c in line] == [["m0"], [line[0]["sha"]]]
    assert all(c["commit"]["verification"]["verified"] for c in line)
    assert line[0]["commit"]["message"] == "work a\n\nValxel-Feature: X-1\nValxel-Signed-From: a"
    # GitHub signs an App's commit only when nobody is named as its author or committer.
    assert all(set(b) == {"message", "tree", "parents"} for m, _, b in writes(repo) if m == "POST")


def test_what_is_signed_already_is_left_alone():
    repo = Repo().push("note", signed=True).push("a")
    assert sign(repo) == "" and repo.line()[0]["sha"] == "note"
    done = repo.head
    repo.calls.clear()
    assert sign(repo) == "" and repo.head == done and writes(repo) == []  # a second time changes nothing
    repo.push("b")  # the coder's next attempt, on top of the signed commits
    assert sign(repo) == "" and [c["commit"]["tree"]["sha"] for c in repo.line()] == ["t-note", "t-a", "t-b"]
    assert sign(Repo()) == ""  # no branch yet


def test_a_merge_keeps_both_its_parents():
    repo = Repo().push("a").push("m", parents=["a", "m1"])
    assert sign(repo) == ""
    first, merge = repo.line()
    assert [p["sha"] for p in merge["parents"]] == [first["sha"], "m1"]


@pytest.mark.parametrize(("make", "why"), [
    (lambda r: r.push("a").push("evil", by="mallory"), "mallory pushed"),
    (lambda r: r.push("evil", by="mallory").push("a"), "mallory pushed"),  # under the agent's own commit
    (lambda r: r.push("a").pushes.__setitem__(0, {"actor": None, "before": ZERO, "after": "a"}), "doesn't name"),
    (lambda r: r.push("a").pushes.clear(), "doesn't list who pushed"),
    (lambda r: r.push("a").push("b").pushes.pop(0), "doesn't list who pushed"),  # the last push isn't listed yet
    (lambda r: r.push("a").push("b").pushes.pop(), "doesn't list who pushed"),
    (lambda r: (r.push("a"), setattr(r, "total", 251)), "more than GitHub lists"),
])
def test_nothing_is_signed_unless_the_app_pushed_all_of_it(make, why):
    repo = Repo()
    make(repo)
    head = repo.head
    assert why in sign(repo)
    assert repo.head == head and writes(repo) == []


def test_a_person_who_signed_their_own_commit_does_not_stop_the_agents():
    repo = Repo().push("theirs", by="maria", signed=True).push("a")
    assert sign(repo) == "" and repo.line()[0]["sha"] == "theirs"


def test_the_branch_stays_put_when_github_does_not_sign_or_someone_pushed_meanwhile():
    repo = Repo().push("a")
    repo.signs = False
    assert "didn't sign" in sign(repo) and repo.head == "a"
    repo = Repo().push("a", "b")
    repo.line = lambda: [repo.commits["b"], repo.commits["a"]]  # b would keep its unsigned parent
    assert "before the one it follows" in sign(repo) and repo.head == "b"
    repo = Repo().push("a")
    repo.move_to = "new"
    assert "moved" in sign(repo) and repo.head == "a"


def test_a_failure_to_sign_is_said_and_never_stops_the_build(monkeypatch):
    seen = []

    def services(mode="live", **kw):
        return SimpleNamespace(settings=SimpleNamespace(mode=mode), github=SimpleNamespace(**kw))

    def ask(svc):
        return phase.sign_commits(svc, {"feature_id": "X-1"}, "o/r", BRANCH)

    monkeypatch.delenv("VALXEL_GITHUB_APP_SLUG", raising=False)
    assert ask(services(mode="stub")) == "" and "VALXEL_GITHUB_APP_SLUG" in ask(services())
    monkeypatch.setenv("VALXEL_GITHUB_APP_SLUG", "valxel")
    assert ask(services(sign_commits=lambda **kw: seen.append(kw) or "")) == ""
    assert seen == [{"repo": "o/r", "branch": BRANCH, "app": APP, "trailer": "Valxel-Feature: X-1"}]

    def down(**kw):
        raise TimeoutError("secret detail")

    assert ask(services(sign_commits=down)) == "GitHub couldn't be asked (TimeoutError)"
    assert StubGitHub().sign_commits(repo="o/r", branch=BRANCH, app=APP, trailer="") == ""


def test_the_build_signs_each_branch_before_its_pull_request_and_says_why_not(engine, services, monkeypatch):
    order, open_pr = [], services.github.open_pr

    def signing(_services, _ctx, repo, branch):
        order.append(("sign", repo, branch))
        return "mallory pushed to the branch"

    def opening(**kw):
        order.append(("open", kw["repo"], kw["branch"]))
        return open_pr(**kw)

    monkeypatch.setattr(phase, "sign_commits", signing)
    monkeypatch.setattr(services.github, "open_pr", opening)
    fid = engine.create(product_id="FARM", title="Offline crop log")
    view = engine.auto_drive(fid, approver="maria")
    assert view["status"] == "done"
    built = [x for x in order if x[2] == f"feature/{fid}"]
    branches = {x[1:] for x in built}
    assert branches and all(built.index(("sign", *b)) < built.index(("open", *b)) for b in branches)
    [said] = [e for e in view["events"] if e["kind"] == "commits_unsigned"]
    assert all(f"{repo}: mallory pushed to the branch" in said["detail"] for repo, _ in branches)
