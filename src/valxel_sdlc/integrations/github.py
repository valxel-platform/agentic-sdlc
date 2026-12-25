"""GitHub interface for delivery. Repos are "<org>/<repo>": each product's code lives in its own org.

`GitHubRest` uses the same GitHub App as the governance loader, installed in every product
org, with installation tokens narrowed to what delivery needs (contents, pull requests and
commit statuses: write; checks: read). Every call is safe to repeat, because graph nodes and
the watcher can retry: a PR is found by its head branch before one is created, a merged PR is
reported as merged, and a file is written only when its content changed.

`StubGitHub` keeps everything in memory. Its CI result defaults to success; tests set
`ci[(repo, sha)]` to "pending" or "failure" to exercise the waits.
"""

from __future__ import annotations

import base64
import hashlib
import itertools
import json
import threading
from typing import Protocol
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, build_opener

DELIVERY_PERMISSIONS = {"contents": "write", "pull_requests": "write", "statuses": "write",
                        "checks": "read", "metadata": "read", "security_events": "read",
                        "secret_scanning_alerts": "read", "vulnerability_alerts": "read"}


# Creating repos and applying their settings, used only by the provision step.
PROVISIONING_PERMISSIONS = {"administration": "write", "contents": "write", "pull_requests": "write",
                            "security_events": "write", "secret_scanning_alerts": "write",
                            "vulnerability_alerts": "write", "repository_custom_properties": "write",
                            "organization_custom_properties": "admin", "members": "read", "metadata": "read",
                            # `valxel repos apply` opens pull requests that bring the managed
                            # workflows (.github/workflows/security.yml) back to the platform's copy.
                            "workflows": "write"}


# Who an agent's commits say they are by (sandbox.py sets it in every checkout).
CODER = ("valxel-coder", "valxel-coder@users.noreply.github.com")

_MOVE_REF = "mutation($input: UpdateRefsInput!) { updateRefs(input: $input) { clientMutationId } }"


def _verified(commit: dict) -> bool:
    return bool(commit["commit"]["verification"]["verified"])


def _not_ours(commits: list[dict], head: str, app: str) -> str:
    """Why the App shouldn't make the branch's unsigned commits again, or "". Its push alone doesn't say whose a
    commit is: an agent can merge or fast-forward to someone else's branch and push that."""
    listed, at, line = {c["sha"]: c for c in commits}, head, set()
    while at in listed and at not in line:  # the branch's own line of work: first parents
        line.add(at)
        at = listed[at]["parents"][0]["sha"] if listed[at]["parents"] else ""
    seen: set[str] = set()
    again: set[str] = set()  # unsigned, or on top of one that is
    for c in commits:
        sha, parents = c["sha"], {p["sha"] for p in c["parents"]}
        if parents & (listed.keys() - seen):
            return "GitHub listed a commit before the one it follows"
        seen.add(sha)
        if _verified(c) and not parents & again:
            continue
        again.add(sha)
        if sha not in line:
            return f"{sha[:7]} is unsigned and came in by a merge, so the App can't tell whose it is"
        by_app = _verified(c) and (c.get("author") or {}).get("login") == app
        if not by_app and (c["commit"].get("committer") or {}).get("email") != CODER[1]:
            return f"{sha[:7]} wasn't made by a Valxel agent"
    return ""


LIST_LIMIT = 3000  # GitHub lists at most 3,000 of a pull request's files


def listing_complete(listed: list | None, pr: dict | None) -> bool:
    """Whether `listed` (pr_files or pr_patches) is every file the pull request changes: compared
    with GitHub's own count for it. Without that count, a list at GitHub's limit or an empty one
    can't be told apart from a cut-off one, so it isn't complete."""
    if listed is None:
        return False
    expected = (pr or {}).get("changed_files")
    if expected is None:
        return 0 < len(listed) < LIST_LIMIT
    return len(listed) >= int(expected)


class GitHubError(RuntimeError):
    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


def ruleset_body(spec: dict, *, target: str = "branch") -> dict:
    """A repository ruleset as GitHub's API takes it, from the standards' ruleset or tag_ruleset."""
    rules: list[dict] = []
    if target == "tag":
        rules = [{"type": "deletion"}, {"type": "non_fast_forward"}, {"type": "update"}]
        include = [f"refs/tags/{spec.get('pattern', 'v*')}"]
    else:
        include = ["~DEFAULT_BRANCH"]
        if spec.get("block_deletion", True):
            rules.append({"type": "deletion"})
        if spec.get("block_force_push", True):
            rules.append({"type": "non_fast_forward"})
        if spec.get("linear_history"):
            rules.append({"type": "required_linear_history"})
        if spec.get("signed_commits"):
            # Every commit on the branch is signed. GitHub also checks a pull request's own commits, though
            # it signs the squash: an unsigned one blocks the merge for whoever can't bypass the ruleset.
            rules.append({"type": "required_signatures"})
        rules.append({"type": "pull_request", "parameters": {
            "required_approving_review_count": int(spec.get("required_approvals", 0)),
            "dismiss_stale_reviews_on_push": bool(spec.get("dismiss_stale_reviews", True)),
            "require_code_owner_review": bool(spec.get("code_owner_review", True)),
            "require_last_push_approval": bool(spec.get("require_last_push_approval", False)),
            "required_review_thread_resolution": bool(spec.get("require_conversation_resolution", True))}})
        checks = [{"context": c} for c in spec.get("required_checks") or []]
        if spec.get("gates_check"):
            # Only the platform's App may set the gates status, when its id is known.
            gates = {"context": spec["gates_check"]}
            if spec.get("bypass_app_id"):
                gates["integration_id"] = int(spec["bypass_app_id"])
            checks.append(gates)
        if checks:
            rules.append({"type": "required_status_checks", "parameters": {
                "strict_required_status_checks_policy": bool(spec.get("up_to_date_before_merge", False)),
                "required_status_checks": checks}})
        if spec.get("code_scanning_merge_protection"):
            rules.append({"type": "code_scanning", "parameters": {"code_scanning_tools": [{
                "tool": "CodeQL", "alerts_threshold": "errors",
                "security_alerts_threshold": f"{spec['code_scanning_merge_protection']}_or_higher"}]}})
    bypass = []
    # The merge train merges after the pipeline's own gates (G5 for high-risk changes).
    if spec.get("bypass_app_id"):
        bypass.append({"actor_id": int(spec["bypass_app_id"]), "actor_type": "Integration", "bypass_mode": "pull_request"})
    # A break-glass merge, for its moment (break_glass.py).
    bypass += [{"actor_id": int(app), "actor_type": "Integration", "bypass_mode": "pull_request"}
               for app in spec.get("extra_bypass_app_ids") or [] if str(app) != str(spec.get("bypass_app_id") or "")]
    if spec.get("admin_bypass", "none") != "none" and target == "branch":
        bypass.append({"actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": spec["admin_bypass"]})
    return {"name": spec.get("name", "valxel-default-branch" if target == "branch" else "valxel-release-tags"),
            "target": target, "enforcement": "active",
            "conditions": {"ref_name": {"include": include, "exclude": []}}, "rules": rules,
            "bypass_actors": bypass}


def repo_settings_body(merge: dict, default_branch: str, description: str | None = None,
                       features: dict | None = None, is_template: bool | None = None) -> dict:
    body = {
        "allow_squash_merge": merge.get("squash", True), "allow_merge_commit": merge.get("merge_commit", False),
        "allow_rebase_merge": merge.get("rebase", False),
        "delete_branch_on_merge": merge.get("delete_branch_on_merge", True),
        "allow_auto_merge": merge.get("allow_auto_merge", False),
        "allow_update_branch": merge.get("allow_update_branch", False),
        "squash_merge_commit_title": merge.get("squash_title", "PR_TITLE"),
        "squash_merge_commit_message": merge.get("squash_message", "PR_BODY"),
        "default_branch": default_branch,
    }
    body.update({k: bool(v) for k, v in (features or {}).items()})
    if is_template is not None:
        body["is_template"] = bool(is_template)
    if description is not None:
        body["description"] = description
    return body


class GitHub(Protocol):
    # The branch's open PR, updated; else a new one. reopen_merged: a merged PR from the same branch
    # counts as its PR (a feature branch); False for a branch reused for each release.
    def open_pr(self, *, repo: str, branch: str, title: str, body: str, files: list[str], labels: list[str],
                reopen_merged: bool = True) -> dict: ...
    # Point the branch at sha, creating it if missing, whatever it held (valxel_sdlc.release_proposals).
    def reset_branch(self, *, repo: str, branch: str, sha: str) -> None: ...
    # sha: the head the gates approved; GitHub refuses the merge if the branch has moved since.
    # base: the branch it must go into; refused if the pull request points anywhere else by now.
    def merge(self, *, repo: str, number: int, actor: str, sha: str = "", base: str = "") -> dict: ...
    # These files on top of `base`, as one commit on a new branch; its SHA. "" when the branch is already there
    # with anything else (someone's edits, an earlier attempt): an existing branch is never moved.
    def commit_files(self, *, repo: str, branch: str, base: str, files: dict[str, str], message: str) -> str: ...
    # Make the branch's unsigned commits again through GitHub's API, which signs what an App makes there: an
    # agent's sandbox holds no key. Only when `app` pushed them all. "" when every commit is signed, else why not.
    def sign_commits(self, *, repo: str, branch: str, app: str, trailer: str) -> str: ...
    def put_file(self, *, repo: str, branch: str, path: str, content: str, message: str) -> dict: ...
    def put_bytes(self, *, repo: str, branch: str, path: str, content: bytes, message: str) -> dict: ...  # a binary file
    def delete_file(self, *, repo: str, branch: str, path: str, message: str) -> bool: ...  # False: it wasn't there
    def checks(self, *, repo: str, sha: str) -> dict: ...  # {"state": pending|success|failure, "checks": [...]}
    def set_status(self, *, repo: str, sha: str, context: str, state: str, description: str,
                   url: str = "") -> None: ...
    # The status checks a branch's rules require before merging (rulesets and branch protection, as
    # GitHub merges them); None when GitHub won't say, or the branch requires none.
    def required_checks(self, *, repo: str, branch: str) -> list[str] | None: ...
    # The same, with the GitHub App each check is pinned to (0 when any app may set it).
    def required_check_apps(self, *, repo: str, branch: str) -> dict[str, int] | None: ...
    # Security results; None means the feature is not enabled on the repo.
    def code_scanning_alerts(self, *, repo: str, pr: int | None = None, ref: str | None = None) -> list | None: ...
    def dependency_diff(self, *, repo: str, base: str, head: str) -> list | None: ...
    def secret_alerts(self, *, repo: str) -> list | None: ...
    def dependabot_alerts(self, *, repo: str) -> list | None: ...  # open alerts on the default branch
    # Open pull requests: {number, title, body, author, branch, head_sha, url, fork} (Dependabot's, for upkeep).
    def open_pull_requests(self, *, repo: str) -> list[dict]: ...
    # A pull request's files: {path, status (added|modified|removed|renamed), additions}; None if unknown.
    def pr_files(self, *, repo: str, number: int) -> list[dict] | None: ...
    # One pull request: {number, title, body, author, branch, head_sha, base_sha, draft, state, merged, fork,
    # changed_files}; None if there's no such pull request (independent_review.py).
    def pull_request(self, *, repo: str, number: int) -> dict | None: ...
    # Its files with their patches: {path, status, patch} (patch "" for a binary or too-large file).
    def pr_patches(self, *, repo: str, number: int) -> list[dict] | None: ...
    # The pull request's one comment that starts with `marker`: made, or rewritten in place.
    # A submitted review as GitHub has it now: {"author", "state", "commit", "body", "comments": [{"at", "text"}]}.
    def pr_review(self, *, repo: str, number: int, review_id: int) -> dict | None: ...
    def upsert_comment(self, *, repo: str, number: int, marker: str, body: str) -> None: ...
    # Provisioning new repositories (see valxel_sdlc.provisioning); each call is idempotent.
    def get_file(self, *, repo: str, path: str, ref: str) -> str | None: ...  # ref '' = default branch
    # The file names directly in a directory (not its subdirectories); [] if it isn't there.
    def list_dir(self, *, repo: str, path: str, ref: str) -> list[str]: ...
    def get_bytes(self, *, repo: str, path: str, ref: str) -> bytes | None: ...  # a binary file (a screenshot)
    def head_sha(self, *, repo: str) -> str: ...  # the default branch's latest commit
    # The default branch's commits that changed path, newest first (shas): what a release reverts to.
    def file_commits(self, *, repo: str, path: str, limit: int) -> list[str]: ...
    def create_repo(self, *, repo: str, template: str | None, private: bool, description: str) -> str: ...
    def update_repo(self, *, repo: str, merge: dict, default_branch: str, description: str) -> None: ...
    def enable_security(self, *, repo: str, **features: bool) -> None: ...
    def grant_team(self, *, org: str, team: str, repo: str, permission: str) -> None: ...
    # Is the person an active member of the team now? None: GitHub couldn't say (the app lacks the
    # organization's Members permission, or GitHub didn't answer).
    def team_member(self, *, org: str, team: str, login: str) -> bool | None: ...
    def set_topics(self, *, repo: str, topics: list[str]) -> None: ...
    def set_properties(self, *, repo: str, properties: dict[str, str]) -> None: ...
    def upsert_ruleset(self, *, repo: str, branch: str, spec: dict) -> str: ...
    def dispatch(self, *, repo: str, event_type: str, payload: dict) -> None: ...
    # For the cost ledger: Actions runs with their jobs (started_at, completed_at, labels).
    def workflow_runs(self, *, repo: str, branch: str | None = None, head_sha: str | None = None,
                      event: str | None = None) -> list[dict]: ...
    # A run and who approved its environments, as GitHub recorded it (valxel_sdlc.cloud_access).
    def run_approvals(self, *, repo: str, run_id: int) -> dict: ...
    # A cloud-access repository's environments and its prod run (valxel_sdlc.cloud_access_flow).
    def put_environment(self, *, repo: str, name: str, reviewers: list[dict]) -> None: ...
    def set_env_variable(self, *, repo: str, env: str, name: str, value: str) -> None: ...
    def account_id(self, *, org: str, login: str = "", team: str = "") -> int | None: ...
    def dispatch_workflow(self, *, repo: str, workflow: str, ref: str, inputs: dict) -> None: ...


def _into(repo: str, number: int, actual: str | None, expected: str) -> None:
    if expected and actual != expected:
        raise GitHubError(f"{repo}#{number} goes into {actual or 'an unknown branch'}, not {expected}", 409)


class StubGitHub:
    def __init__(self) -> None:
        self.prs: dict[str, dict] = {}
        self.files: dict[tuple[str, str, str], str] = {}  # (repo, branch, path) -> content
        self.heads: dict[tuple[str, str], str] = {}  # (repo, branch) -> head, of the branches commit_files made
        self.ci: dict[tuple[str, str], str] = {}  # (repo, sha) -> pending | success | failure
        self.ci_default = "success"
        self.required: dict[tuple[str, str], list[str]] = {}  # (repo, base branch) -> required checks
        self.required_apps: dict[tuple[str, str], dict[str, int]] = {}  # ... with the app each is pinned to
        self.statuses: list[dict] = []
        self.code_alerts: dict[str, list] = {}  # repo -> code-scanning alerts
        self.dep_diffs: dict[str, list] = {}  # repo -> dependency-review diff
        self.secrets: dict[str, list] = {}  # repo -> secret-scanning alerts
        self.dependabot: dict[str, list] = {}  # repo -> Dependabot alerts
        self.repos: dict[str, dict] = {}  # provisioned repos and the settings applied to them
        self.fail_steps: set[str] = set()  # tests: provisioning calls that should fail
        self.ci_fail_once: set[str] = set()  # tests: repos whose first PR commit fails CI
        self.dispatches: list[dict] = []
        self.approvals: dict[tuple[str, int], dict] = {}  # (repo, run id) -> {head_sha, approvals}
        self.account_ids: dict[str, int] = {}  # login or org/team -> GitHub's id
        self.workflow_dispatches: list[dict] = []
        # Performance tests the tool asks for: the template's job reports this result.
        self.perf_contexts = ("perf-smoke / report", "performance / report")
        self.perf_result = "success"
        # Store apps' release workflows (valxel_sdlc.store): the stub answers a dispatch with the
        # statuses the workflow would post; set to "pending" or "failure" to test waiting and failing.
        self.release_result = "success"
        # The screens scan (valxel-screens): "pending" to test waiting; screen ids whose route isn't there.
        self.screens_result = "success"
        self.screens_missing: set[str] = set()
        # Actions runs for the cost ledger: (repo, branch | sha | event) -> runs. Unset, a PR's branch
        # has one five-minute Linux run.
        self.actions: dict[tuple[str, str], list[dict]] = {}
        # Team membership (valxel_sdlc.web.auth live checks): "org/team" -> logins removed from it, or
        # None for a GitHub that can't answer. Unset, everyone their sign-in names is still a member.
        self.comments: dict[str, list[str]] = {}  # "repo#number" -> comment bodies (upsert_comment)
        self.reviews: dict[tuple[str, int], dict] = {}  # ("repo#number", review id) -> pr_review's answer
        self.removed_from_team: dict[str, set[str]] = {}
        self.teams_unknown = False
        self.team_checks: list[tuple[str, str, str]] = []
        self._seq = itertools.count(100)
        self._lock = threading.Lock()

    def reset_branch(self, *, repo, branch, sha) -> None:
        # The branch holds what main holds (the stub keeps no history).
        with self._lock:
            for key in [k for k in self.files if k[0] == repo and k[1] == branch]:
                del self.files[key]
            for (r, b, path), content in list(self.files.items()):
                if r == repo and b == "main":
                    self.files[(repo, branch, path)] = content
            self.resets = [*getattr(self, "resets", []), (repo, branch, sha)]

    def open_pr(self, *, repo, branch, title, body, files, labels, reopen_merged=True) -> dict:
        with self._lock:
            for pr in self.prs.values():  # one open PR per head branch, as on GitHub
                if pr["repo"] == repo and pr["branch"] == branch and pr["state"] == "open":
                    # The agent pushed again (a retry): the head moves, and CI runs on the new commit.
                    pr["pushes"] = pr.get("pushes", 0) + 1
                    pr["labels"] = list(dict.fromkeys(list(pr.get("labels") or []) + list(labels)))  # labels add up, as on GitHub
                    pr.update(title=title, body=body, head_sha=hashlib.sha1(
                        f"{repo}#{pr['number']}:{body}:{pr['pushes']}".encode(), usedforsecurity=False).hexdigest())
                    return {k: v for k, v in pr.items() if k != "pushes"}
            number = next(self._seq)
            sha = self.heads.get((repo, branch)) or hashlib.sha256(
                f"{repo}#{number}:{body}".encode()).hexdigest()[:40]
            pr = {"repo": repo, "number": number, "branch": branch, "base": "main", "title": title, "body": body,
                  "files": list(files), "labels": list(labels), "state": "open", "head_sha": sha,
                  "url": f"https://github.com/{repo}/pull/{number}"}
            self.prs[f"{repo}#{number}"] = pr
            if repo in self.ci_fail_once:  # tests: this repo's first commit fails CI
                self.ci[(repo, sha)] = "failure"
            return dict(pr)

    def merge(self, *, repo, number, actor, sha="", base="") -> dict:
        with self._lock:
            pr = self.prs[f"{repo}#{number}"]
            _into(repo, number, pr.get("base", "main"), base)
            if pr["state"] != "merged" and sha and sha != pr["head_sha"]:
                raise GitHubError(f"{repo}#{number}: head branch was modified since {sha[:7]}", 409)
            if pr["state"] != "merged":
                pr.update(state="merged", merged_by=actor,
                          merge_sha=hashlib.sha1(f"merge:{repo}#{number}".encode(), usedforsecurity=False).hexdigest())
                branch = pr.get("branch") or pr.get("head") or ""
                for (r, b, p), v in list(self.files.items()):  # like GitHub: the branch's files land on main
                    if r == repo and b == branch and branch:
                        self.files[(repo, "main", p)] = v
            return dict(pr)

    def commit_files(self, *, repo, branch, base, files, message) -> str:
        sha = hashlib.sha256(json.dumps([base, files]).encode()).hexdigest()[:40]
        with self._lock:
            if (repo, branch) in self.heads:
                return sha if self.heads[(repo, branch)] == sha else ""
            self.heads[(repo, branch)] = sha
            self.files |= {(repo, branch, path): content for path, content in files.items()}
        return sha

    def sign_commits(self, *, repo, branch, app, trailer) -> str:
        return ""  # stand-in agents push no commits of their own

    def _pushed(self, repo, branch, what: str) -> None:
        """A branch commit_files made has a new head, and so has its open pull request."""
        if old := self.heads.get((repo, branch)):
            sha = self.heads[(repo, branch)] = hashlib.sha256((old + what).encode()).hexdigest()[:40]
            for pr in self.prs.values():
                if (pr["repo"], pr["branch"], pr["state"]) == (repo, branch, "open"):
                    pr["head_sha"] = sha

    def put_file(self, *, repo, branch, path, content, message) -> dict:
        with self._lock:
            self.files[(repo, branch, path)] = content
            self._pushed(repo, branch, path + content)
        return {"repo": repo, "branch": branch, "path": path, "message": message,
                "sha": hashlib.sha1(content.encode(), usedforsecurity=False).hexdigest()}

    def put_bytes(self, *, repo, branch, path, content, message) -> dict:
        with self._lock:
            self.files[(repo, branch, path)] = content
        return {"repo": repo, "branch": branch, "path": path, "message": message,
                "sha": hashlib.sha1(content, usedforsecurity=False).hexdigest()}

    def delete_file(self, *, repo, branch, path, message) -> bool:
        with self._lock:
            return self.files.pop((repo, branch, path), None) is not None

    def checks(self, *, repo, sha) -> dict:
        state = self.ci.get((repo, sha), self.ci_default)
        out = [{"name": "ci", "state": state, "url": f"https://github.com/{repo}/commit/{sha}/checks"}]
        latest: dict[str, dict] = {}
        for st in self.statuses:  # commit statuses too, as on GitHub (the latest per context)
            if st["repo"] == repo and st["sha"] == sha and not st["context"].startswith(("openchoreo/", "valxel/")):
                latest[st["context"]] = {"name": st["context"], "state": st["state"], "url": st.get("url", ""),
                                         "summary": st.get("description", "")}
        out += latest.values()
        # Rolled up like GitHub's: a failing or pending status counts, not only the CI run.
        if any(c["state"] == "failure" for c in out):
            state = "failure"
        elif any(c["state"] == "pending" for c in out):
            state = "pending"
        return {"state": state, "checks": out}

    def set_status(self, *, repo, sha, context, state, description, url="") -> None:
        with self._lock:
            self.statuses.append({"repo": repo, "sha": sha, "context": context, "state": state,
                                  "description": description, "url": url})
            if state == "pending" and context in self.perf_contexts:
                # The template's performance job answers the status the tool opened (perf_result).
                self.statuses.append({"repo": repo, "sha": sha, "context": context, "state": self.perf_result,
                                      "description": "p95 120 ms (budget 500, main 115, +4%), errors 0.0%", "url": ""})

    def code_scanning_alerts(self, *, repo, pr=None, ref=None):
        return list(self.code_alerts.get(repo, []))

    def dependency_diff(self, *, repo, base, head):
        return list(self.dep_diffs.get(repo, []))

    def secret_alerts(self, *, repo):
        return list(self.secrets.get(repo, []))

    def dependabot_alerts(self, *, repo):
        return list(self.dependabot.get(repo, []))

    def pr_files(self, *, repo, number):
        pr = self.prs.get(f"{repo}#{number}")
        if pr is None:
            return None
        out = []
        for path in pr["files"]:
            content = self.files.get((repo, pr["branch"], path), "")
            out.append({"path": path, "status": "added", "additions": len(content.splitlines()) or 1})
        return out

    def pull_request(self, *, repo, number):
        pr = self.prs.get(f"{repo}#{number}")
        if pr is None:
            return None
        return {"number": pr["number"], "title": pr["title"], "body": pr["body"],
                "author": pr.get("author", "valxel[bot]"),
                "branch": pr["branch"], "head_sha": pr["head_sha"], "base_sha": pr.get("base_sha", "base"),
                "draft": bool(pr.get("draft")), "state": pr["state"], "fork": bool(pr.get("fork")),
                "merged": pr["state"] == "merged", "mergeable": pr.get("mergeable", True),
                "changed_files": len(pr["files"])}

    def pr_patches(self, *, repo, number):
        pr = self.prs.get(f"{repo}#{number}")
        if pr is None:
            return None
        out = []
        for path in pr["files"]:
            content = self.files.get((repo, pr["branch"], path), "")
            patch = "".join(f"+{line}\n" for line in content.splitlines())
            hunk = f"@@ -0,0 +1,{len(content.splitlines())} @@\n{patch}"
            out.append({"path": path, "status": "added", "patch": hunk})
        return out

    def pr_review(self, *, repo, number, review_id):
        return self.reviews.get((f"{repo}#{number}", review_id))

    def upsert_comment(self, *, repo, number, marker, body):
        with self._lock:
            comments = self.comments.setdefault(f"{repo}#{number}", [])
            for i, c in enumerate(comments):
                if c.startswith(marker):
                    comments[i] = body
                    return
            comments.append(body)

    def required_checks(self, *, repo, branch) -> list[str] | None:
        return self.required.get((repo, branch))

    def required_check_apps(self, *, repo, branch) -> dict[str, int] | None:
        if (repo, branch) in self.required_apps:
            return dict(self.required_apps[(repo, branch)])
        names = self.required.get((repo, branch))
        return {n: 0 for n in names} if names else None

    def open_pull_requests(self, *, repo):
        with self._lock:
            return [{"number": p["number"], "title": p["title"], "body": p["body"], "author": p.get("author", "valxel[bot]"),
                     "branch": p["branch"], "base": p.get("base", "main"), "head_sha": p["head_sha"],
                     "url": p.get("url", ""), "fork": False}
                    for p in self.prs.values() if p["repo"] == repo and p["state"] == "open"]

    def workflow_runs(self, *, repo, branch=None, head_sha=None, event=None) -> list[dict]:
        key = (repo, branch or head_sha or event or "")
        if key in self.actions:
            return [dict(r) for r in self.actions[key]]
        if not branch:
            return []
        at = "2026-11-02T15:00:00+00:00"
        return [{"id": sum(map(ord, f"{repo}{branch}")), "name": "ci", "display_title": branch,
                 "event": "pull_request", "status": "completed", "created_at": at,
                 "updated_at": "2026-11-02T15:05:00+00:00",
                 "jobs": [{"started_at": at, "completed_at": "2026-11-02T15:04:30+00:00", "labels": ["ubuntu-latest"]}]}]

    def run_approvals(self, *, repo, run_id) -> dict:
        return dict(self.approvals.get((repo, int(run_id))) or {"head_sha": "", "approvals": []})

    def put_environment(self, *, repo, name, reviewers) -> None:
        self._repo(repo, "put_environment").setdefault("environments", {})[name] = {
            "reviewers": list(reviewers), "branches": ["main"], "variables": {}}

    def set_env_variable(self, *, repo, env, name, value) -> None:
        self._repo(repo, "set_env_variable")["environments"][env]["variables"][name] = value

    def account_id(self, *, org, login="", team="") -> int | None:
        return self.account_ids.get(f"{org}/{team}" if team else login.lower())

    def dispatch_workflow(self, *, repo, workflow, ref, inputs) -> None:
        self.workflow_dispatches.append({"repo": repo, "workflow": workflow, "ref": ref, "inputs": dict(inputs)})

    def dispatch(self, *, repo, event_type, payload) -> None:
        with self._lock:
            self.dispatches.append({"repo": repo, "event_type": event_type, "payload": dict(payload)})
        sha, result = payload.get("sha", ""), self.release_result
        if event_type == "valxel-release" and result != "pending":
            stage = payload.get("stage", "")
            suite = {"dev": "integration / report", "staging": "e2e / report"}.get(stage)
            if suite:
                self.set_status(repo=repo, sha=sha, context=suite, state=result, description="3 passed, 0 failed")
            self.set_status(repo=repo, sha=sha, context=f"release / {stage}", state=result, description="stub release")
        if event_type == "valxel-screens" and self.screens_result != "pending":
            stage, fid, lines = payload.get("stage", ""), payload.get("feature_id", ""), []
            for s in payload.get("screens") or []:
                if s["id"] in self.screens_missing:  # a route that doesn't exist yet: a new screen
                    lines.append(f"- {s['id']} {s['route']}: failed")
                    continue
                shots = []
                for width in ("desktop", "phone"):
                    path = f"{fid}/{stage}/{s['id']}-{width}.png"
                    self.files[(repo, "valxel-screens", path)] = b"\x89PNG stub " + path.encode()
                    shots.append(f"{width}: {path}")
                lines.append(f"- {s['id']} {s['route']}: passed; " + "; ".join(shots))
            self.statuses.append({"repo": repo, "sha": sha, "context": payload.get("check", ""),
                                  "state": self.screens_result, "description": "\n".join(lines)})
        if event_type == "valxel-rollout" and payload.get("context") and result != "pending":
            self.set_status(repo=repo, sha=sha, context=payload["context"], state=result,
                            description="crash-free 99.8% of 1200 users (floor 99.00%)")

    def _repo(self, repo: str, call: str) -> dict:
        if call in self.fail_steps:
            raise GitHubError(f"GitHub {call} {repo}: 403 Resource not accessible by integration")
        return self.repos.setdefault(repo, {})

    def get_file(self, *, repo, path, ref):
        # A pull request's head commit reads as its branch (the stub keeps no history).
        ref = next((p["branch"] for p in self.prs.values() if p["repo"] == repo and p["head_sha"] == ref), ref)
        return self.files.get((repo, ref or "main", path))

    def list_dir(self, *, repo, path, ref):
        prefix = path.rstrip("/") + "/"
        return sorted(p[len(prefix):] for (r, b, p) in self.files if r == repo and b == (ref or "main")
                      and p.startswith(prefix) and "/" not in p[len(prefix):])

    def get_bytes(self, *, repo, path, ref):
        v = self.files.get((repo, ref or "main", path))
        return v.encode() if isinstance(v, str) else v

    def head_sha(self, *, repo) -> str:
        return hashlib.sha1(f"{repo}@main".encode(), usedforsecurity=False).hexdigest()

    def file_commits(self, *, repo, path, limit) -> list[str]:
        # self.history[(repo, path)]: shas, newest first; get_file(ref=sha) reads files[(repo, sha, path)].
        return list(getattr(self, "history", {}).get((repo, path), []))[:limit]

    def create_repo(self, *, repo, template, private, description) -> str:
        r = self._repo(repo, "create_repo")
        created = "created" not in r
        r.setdefault("created", {"template": template, "private": private, "description": description})
        if created and template:  # a repo made from a template starts with its files
            with self._lock:
                for (src, branch, path), content in list(self.files.items()):
                    if src == template and branch == "main":
                        self.files.setdefault((repo, "main", path), content)
        return "created" if created else "exists"

    def update_repo(self, *, repo, merge, default_branch, description=None, features=None, is_template=None) -> None:
        r = self._repo(repo, "update_repo")
        r["settings"] = {"merge": dict(merge), "default_branch": default_branch}
        r.setdefault("state", {}).update(repo_settings_body(merge, default_branch, description, features, is_template))

    def enable_security(self, *, repo, **features) -> None:
        r = self._repo(repo, "enable_security")
        avail = (r.get("state") or {}).get("available") or {}
        if features.get("code_scanning_default_setup") and avail.get("code_scanning") is False:
            raise GitHubError(f"GitHub PATCH {repo}/code-scanning/default-setup: 403 Advanced Security must be enabled", 403)
        merged = {**(r.get("security") or {}), **{k: v for k, v in features.items() if v}}
        r["security"] = merged
        r.setdefault("state", {})["security"] = merged

    def grant_team(self, *, org, team, repo, permission) -> None:
        self._repo(repo, "grant_team").setdefault("teams", {})[team] = permission

    def team_member(self, *, org, team, login) -> bool | None:
        self.team_checks.append((org, team, login))
        if self.teams_unknown:
            return None
        return login.lower() not in {x.lower() for x in self.removed_from_team.get(f"{org}/{team}".lower(), set())}

    def set_topics(self, *, repo, topics) -> None:
        self._repo(repo, "set_topics")["topics"] = list(topics)

    def set_properties(self, *, repo, properties) -> None:
        self._repo(repo, "set_properties")["properties"] = dict(properties)

    def upsert_ruleset(self, *, repo, branch, spec, target: str = "branch") -> str:
        r = self._repo(repo, "upsert_ruleset")
        body = ruleset_body(spec, target=target)
        if target == "branch":
            r["ruleset"] = {"branch": branch, **spec}
        r.setdefault("state", {}).setdefault("rulesets", {})[body["name"]] = body
        return body["name"]

    def repo_state(self, *, repo) -> dict | None:
        """Tests describe a repo's current state in repos[repo]["state"] (see repo_standards)."""
        r = self.repos.get(repo)
        if r is None:
            return None
        st = r.setdefault("state", {})
        sec = dict(st.get("security") or r.get("security") or {})
        return {
            "settings": {k: v for k, v in st.items() if k not in (
                "rulesets", "security", "available", "topics", "properties", "teams", "files", "visibility",
                "archived", "description")},
            "visibility": st.get("visibility", "private"), "archived": st.get("archived", False),
            # GitHub turns the dependency graph on for new repos unless the org says otherwise.
            "security": {k: bool(sec.get(k, k == "dependency_graph")) for k in (
                "dependency_graph", "dependabot_alerts", "dependabot_security_updates", "secret_scanning",
                "push_protection", "code_scanning_default_setup", "private_vulnerability_reporting")},
            "available": {"rulesets": True, **dict(st.get("available") or {"code_scanning": True, "secret_scanning": True})},
            "rulesets": dict(st.get("rulesets") or {}),
            "topics": list(r.get("topics") or st.get("topics") or []),
            "properties": dict(r.get("properties") or st.get("properties") or {}),
            "teams": dict(r.get("teams") or st.get("teams") or {}),
            "files": {".github/CODEOWNERS": self.files.get((repo, "main", ".github/CODEOWNERS"))
                      or self.files.get((repo, "main", "CODEOWNERS")),
                      **{p: self.files.get((repo, "main", p)) for p in (".github/dependabot.yml", "SECURITY.md")}},
            "org": repo.split("/", 1)[0],
        }

    def ensure_org_properties(self, *, org, names) -> None:
        self.org_properties = {**getattr(self, "org_properties", {}), org: sorted(set(names))}


class GitHubRest:
    """GitHub REST API with per-org installation tokens (see GitHubAppTokenProvider)."""

    def __init__(self, tokens, *, api: str = "https://api.github.com", opener=None, timeout: float = 20.0,
                 merge_method: str = "squash") -> None:
        self.tokens = tokens
        self.api = api.rstrip("/")
        self.opener = opener or build_opener()
        self.timeout = timeout
        self.merge_method = merge_method

    # -- plumbing
    def _call(self, method: str, repo: str, path: str | None, body: dict | None = None, *, ok404: bool = False):
        """One REST call about `repo`, or a GraphQL one when `path` is None."""
        org = repo.split("/", 1)[0]
        data = json.dumps(body).encode() if body is not None else None
        url = f"{self.api.removesuffix('/v3')}/graphql" if path is None else f"{self.api}/repos/{repo}{path}"
        req = Request(url, data=data, method=method, headers={
            "Authorization": f"Bearer {self.tokens.token(org)}", "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "valxel-sdlc",
            **({"Content-Type": "application/json"} if data else {}),
        })
        try:
            with self.opener.open(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except HTTPError as exc:
            if ok404 and exc.code == 404:
                return None
            detail = ""
            try:
                detail = json.loads(exc.read().decode("utf-8")).get("message", "")
            except Exception:
                pass
            what = f"{repo}{path or ' graphql'}"
            raise GitHubError(f"GitHub {method} {what}: {exc.code} {detail}".strip(), exc.code) from exc

    def _default_branch(self, repo: str) -> str:
        return self._call("GET", repo, "")["default_branch"]

    def ensure_branch(self, repo: str, branch: str) -> str:
        """The branch's head SHA, creating the branch from the default branch when missing."""
        ref = self._call("GET", repo, f"/git/ref/heads/{quote(branch, safe='')}", ok404=True)
        if ref:
            return ref["object"]["sha"]
        base = self._call("GET", repo, f"/git/ref/heads/{quote(self._default_branch(repo), safe='')}")
        self._call("POST", repo, "/git/refs", {"ref": f"refs/heads/{branch}", "sha": base["object"]["sha"]})
        return base["object"]["sha"]

    @staticmethod
    def _pr(repo: str, pr: dict) -> dict:
        merged = bool(pr.get("merged") or pr.get("merged_at"))
        return {"repo": repo, "number": pr["number"], "branch": pr["head"]["ref"],
                "base": (pr.get("base") or {}).get("ref", ""), "title": pr["title"],
                "state": "merged" if merged else pr["state"], "head_sha": pr["head"]["sha"],
                "merge_sha": pr.get("merge_commit_sha") if merged else None, "url": pr["html_url"],
                "labels": [lbl["name"] for lbl in pr.get("labels", [])]}

    # -- interface
    def commit_files(self, *, repo, branch, base, files, message) -> str:
        tree = self._call("POST", repo, "/git/trees", {
            "base_tree": self._call("GET", repo, f"/git/commits/{base}")["tree"]["sha"],
            "tree": [{"path": p, "mode": "100644", "type": "blob", "content": c} for p, c in files.items()]})["sha"]
        if ref := self._call("GET", repo, f"/git/ref/heads/{quote(branch, safe='')}", ok404=True):
            head = self._call("GET", repo, f"/git/commits/{ref['object']['sha']}")
            ours = head["tree"]["sha"] == tree and [p["sha"] for p in head["parents"]] == [base]
            return ref["object"]["sha"] if ours else ""
        sha = self._call("POST", repo, "/git/commits", {"message": message, "tree": tree, "parents": [base]})["sha"]
        self._call("POST", repo, "/git/refs", {"ref": f"refs/heads/{branch}", "sha": sha})
        return sha

    def sign_commits(self, *, repo, branch, app, trailer) -> str:
        ref = f"/git/ref/heads/{quote(branch, safe='')}"
        found = self._call("GET", repo, ref, ok404=True)
        if not found:
            return ""
        head = found["object"]["sha"]
        home = self._call("GET", repo, "")
        diff = self._call("GET", repo, f"/compare/{quote(home['default_branch'])}...{head}")
        commits = diff["commits"]
        if len(commits) < diff["total_commits"]:  # shortcut: GitHub lists 250 here, page if branches get longer
            return f"the branch has {diff['total_commits']} commits, more than GitHub lists at once"
        if all(_verified(c) for c in commits):
            return ""
        first = next(i for i, c in enumerate(commits) if not _verified(c))
        signed = {diff["merge_base_commit"]["sha"], *(c["sha"] for c in commits[:first])}
        # What the App signs has to be what its own session made and pushed. All asked before anything is made.
        if why := _not_ours(commits, head, app) or self._pushed_by_others(repo, branch, head, signed, app):
            return why
        made: dict[str, str] = {}  # each commit made again -> the signed one
        for c in commits:
            parents = [made.get(p["sha"], p["sha"]) for p in c["parents"]]
            if _verified(c) and parents == [p["sha"] for p in c["parents"]]:
                continue
            # No author or committer: GitHub signs an App's commit only when it says who made it.
            new = self._call("POST", repo, "/git/commits", {
                "message": f"{c['commit']['message'].rstrip()}\n\n{trailer}\nValxel-Signed-From: {c['sha']}",
                "tree": c["commit"]["tree"]["sha"], "parents": parents})
            if not (new.get("verification") or {}).get("verified"):
                return "GitHub didn't sign the commits the App made"
            made[c["sha"]] = new["sha"]
        return self._move_ref(repo, home["node_id"], branch, before=head, after=made[head])

    def _move_ref(self, repo: str, node_id: str, branch: str, *, before: str, after: str) -> str:
        """Moves the branch only if it is still at `before`, so a push since then stays (REST can't do that)."""
        moved = self._call("POST", repo, None, {"query": _MOVE_REF, "variables": {"input": {
            "repositoryId": node_id, "refUpdates": [{
                "name": f"refs/heads/{branch}", "beforeOid": before, "afterOid": after, "force": True}]}}})
        if moved.get("errors") or not (moved.get("data") or {}).get("updateRefs"):
            said = "; ".join(str(e.get("message", "")) for e in moved.get("errors") or [])
            return f"the branch moved meanwhile, or GitHub refused to move it: {said or 'no reason given'}"
        return ""

    def _pushed_by_others(self, repo: str, branch: str, head: str, signed: set[str], app: str) -> str:
        """Why the pushes that brought the branch from its `signed` commits to `head` aren't all the App's, or ""."""
        at = head
        for push in self._call("GET", repo, f"/activity?ref={quote(f'refs/heads/{branch}', safe='')}&per_page=100"):
            if push["after"] != at:
                break
            who = (push.get("actor") or {}).get("login") or "someone GitHub doesn't name"
            if who != app:
                return f"{who} pushed to the branch, and the App signs only what it pushed itself"
            at = push["before"]
            if at in signed or not at.strip("0"):
                return ""
        return "GitHub doesn't list who pushed all of it"

    def put_file(self, *, repo, branch, path, content, message) -> dict:
        return self.put_bytes(repo=repo, branch=branch, path=path, content=content.encode("utf-8"), message=message)

    def put_bytes(self, *, repo, branch, path, content, message) -> dict:
        self.ensure_branch(repo, branch)
        qpath = quote(path)
        current = self._call("GET", repo, f"/contents/{qpath}?ref={quote(branch, safe='')}", ok404=True)
        if current and isinstance(current, dict) and current.get("content") is not None:
            if base64.b64decode(current.get("content", "")) == content:
                return {"repo": repo, "branch": branch, "path": path, "sha": current["sha"], "unchanged": True}
        body = {"message": message, "branch": branch, "content": base64.b64encode(content).decode()}
        if current:
            body["sha"] = current["sha"]
        res = self._call("PUT", repo, f"/contents/{qpath}", body)
        return {"repo": repo, "branch": branch, "path": path, "sha": res["commit"]["sha"]}

    def delete_file(self, *, repo, branch, path, message) -> bool:
        qpath = quote(path)
        current = self._call("GET", repo, f"/contents/{qpath}?ref={quote(branch, safe='')}", ok404=True)
        if not current or not isinstance(current, dict) or not current.get("sha"):
            return False
        self._call("DELETE", repo, f"/contents/{qpath}", {"message": message, "sha": current["sha"], "branch": branch})
        return True

    def reset_branch(self, *, repo, branch, sha) -> None:
        ref = f"/git/refs/heads/{quote(branch, safe='')}"
        if self._call("GET", repo, f"/git/ref/heads/{quote(branch, safe='')}", ok404=True):
            self._call("PATCH", repo, ref, {"sha": sha, "force": True})
        else:
            self._call("POST", repo, "/git/refs", {"ref": f"refs/heads/{branch}", "sha": sha})

    def open_pr(self, *, repo, branch, title, body, files, labels, reopen_merged=True) -> dict:
        org = repo.split("/", 1)[0]
        found = self._call("GET", repo, f"/pulls?state=all&head={quote(org)}:{quote(branch, safe='')}")
        live = [p for p in found or [] if p["state"] == "open" or (reopen_merged and p.get("merged_at"))]
        if live:
            pr = live[0]
            if pr["state"] == "open" and (pr["title"] != title or (pr.get("body") or "") != body):
                pr = self._call("PATCH", repo, f"/pulls/{pr['number']}", {"title": title, "body": body})
        else:
            pr = self._call("POST", repo, "/pulls", {"title": title, "head": branch, "body": body,
                                                     "base": self._default_branch(repo)})
        if labels and not set(labels) <= {lbl["name"] for lbl in pr.get("labels", [])}:
            self._call("POST", repo, f"/issues/{pr['number']}/labels", {"labels": labels})
            pr = {**pr, "labels": [{"name": n} for n in labels]}
        return self._pr(repo, pr)

    def merge(self, *, repo, number, actor, sha="", base="") -> dict:
        pr = self._call("GET", repo, f"/pulls/{number}")
        _into(repo, number, (pr.get("base") or {}).get("ref"), base)
        if not pr.get("merged"):
            # Branch protection still applies: required checks must pass, or GitHub refuses. With the
            # approved sha, GitHub also refuses if anything was pushed after the gates approved.
            self._call("PUT", repo, f"/pulls/{number}/merge", {
                "merge_method": self.merge_method, "sha": sha or pr["head"]["sha"],
                "commit_title": f"{pr['title']} (#{number})",
                "commit_message": f"Merged by the Valxel merge train. Approved by {actor}."})
            pr = self._call("GET", repo, f"/pulls/{number}")
            _into(repo, number, (pr.get("base") or {}).get("ref"), base)  # moved since: never reported as done
        return {**self._pr(repo, pr), "merged_by": actor}

    def checks(self, *, repo, sha) -> dict:
        """Check runs (GitHub Actions and apps) plus legacy commit statuses, rolled up."""
        runs = self._call("GET", repo, f"/commits/{sha}/check-runs?per_page=100") or {}
        combined = self._call("GET", repo, f"/commits/{sha}/status") or {}
        out = []
        for r in runs.get("check_runs", []):
            if r["status"] != "completed":
                state = "pending"
            elif r.get("conclusion") in ("success", "neutral", "skipped"):
                state = "success"
            else:
                state = "failure"
            output = r.get("output") or {}
            out.append({"name": r["name"], "state": state, "url": r.get("html_url", ""),
                        "summary": " ".join(filter(None, [output.get("title"), output.get("summary")]))})
        for st in combined.get("statuses", []):
            if st["context"].startswith(("openchoreo/", "valxel/")):
                continue  # our own reports, not CI
            state = {"success": "success", "pending": "pending"}.get(st["state"], "failure")
            out.append({"name": st["context"], "state": state, "url": st.get("target_url") or "",
                        "summary": st.get("description") or ""})
        if any(c["state"] == "failure" for c in out):
            state = "failure"
        elif any(c["state"] == "pending" for c in out):
            state = "pending"
        else:
            state = "success"  # no CI configured counts as passing; branch protection is the backstop
        return {"state": state, "checks": out}

    def workflow_runs(self, *, repo, branch=None, head_sha=None, event=None) -> list[dict]:
        """Actions runs (first 100) with their jobs, for the cost ledger."""
        from urllib.parse import urlencode

        q = urlencode({k: v for k, v in (("branch", branch), ("head_sha", head_sha), ("event", event),
                                         ("per_page", 100)) if v})
        runs = (self._call("GET", repo, f"/actions/runs?{q}", ok404=True) or {}).get("workflow_runs") or []
        out = []
        for r in runs:
            jobs = (self._call("GET", repo, f"/actions/runs/{r['id']}/jobs?per_page=100", ok404=True) or {}).get("jobs") or []
            out.append({"id": r["id"], "name": r.get("name", ""), "display_title": r.get("display_title", ""),
                        "event": r.get("event", ""), "status": r.get("status", ""), "created_at": r.get("created_at"),
                        "conclusion": r.get("conclusion") or "", "head_sha": r.get("head_sha", ""),
                        "updated_at": r.get("updated_at"),
                        "jobs": [{"started_at": j.get("started_at"), "completed_at": j.get("completed_at"),
                                  "labels": j.get("labels") or []} for j in jobs]})
        return out

    def put_environment(self, *, repo, name, reviewers) -> None:
        """An environment only `main` deploys to, waiting for one of `reviewers` ([{type: User|Team, id}])."""
        self._call("PUT", repo, f"/environments/{quote(name)}", {
            "reviewers": reviewers, "prevent_self_review": False,
            "deployment_branch_policy": {"protected_branches": False, "custom_branch_policies": True}})
        try:
            self._call("POST", repo, f"/environments/{quote(name)}/deployment-branch-policies",
                       {"name": "main", "type": "branch"})
        except GitHubError as exc:
            if exc.status not in (303, 409, 422):  # there already
                raise

    def set_env_variable(self, *, repo, env, name, value) -> None:
        try:
            self._call("POST", repo, f"/environments/{quote(env)}/variables", {"name": name, "value": value})
        except GitHubError as exc:
            if exc.status != 409:
                raise
            self._call("PATCH", repo, f"/environments/{quote(env)}/variables/{quote(name)}",
                       {"name": name, "value": value})

    def account_id(self, *, org, login="", team="") -> int | None:
        """GitHub's id for a person or a team: what an environment's reviewers are named by."""
        path = f"/orgs/{quote(org)}/teams/{quote(team)}" if team else f"/users/{quote(login)}"
        got = self._abs("GET", org, path, ok404=True)
        return int(got["id"]) if got and got.get("id") else None

    def dispatch_workflow(self, *, repo, workflow, ref, inputs) -> None:
        self._call("POST", repo, f"/actions/workflows/{quote(workflow)}/dispatches", {"ref": ref, "inputs": inputs})

    def run_approvals(self, *, repo, run_id) -> dict:
        """The run's commit and its environment approvals: [{login, state, environments}]."""
        run = self._call("GET", repo, f"/actions/runs/{int(run_id)}") or {}
        got = self._call("GET", repo, f"/actions/runs/{int(run_id)}/approvals") or []
        return {"head_sha": run.get("head_sha", ""), "head_branch": run.get("head_branch", ""),
                "display_title": run.get("display_title", ""),
                "approvals": [{"login": (a.get("user") or {}).get("login", ""), "state": a.get("state", ""),
                               "environments": [e.get("name", "") for e in a.get("environments") or []]}
                              for a in got]}

    def set_status(self, *, repo, sha, context, state, description, url="") -> None:
        body = {"state": state, "context": context, "description": description[:140]}
        if url:
            body["target_url"] = url
        self._call("POST", repo, f"/statuses/{sha}", body)

    def required_checks(self, *, repo, branch) -> list[str] | None:
        """The status checks the branch's active rules require (rulesets and legacy protection, which
        GitHub merges for this endpoint). None when GitHub won't say (no rules, 403/404, an error), so
        the caller falls back to the checks it can see."""
        apps = self.required_check_apps(repo=repo, branch=branch)
        return list(apps) if apps else None

    def required_check_apps(self, *, repo, branch) -> dict[str, int] | None:
        """Each required check with the GitHub App it is pinned to (0: any app may set it); {} when
        the branch requires none, None when GitHub won't say. Reading a branch's rules needs only
        read access, so the delivery App can do it."""
        try:
            rules = self._call("GET", repo, f"/rules/branches/{quote(branch, safe='')}", ok404=True)
        except GitHubError:
            return None
        if not isinstance(rules, list):
            return None  # no such repo or branch (404): unknown, not "no rules"
        out = {c["context"]: int(c.get("integration_id") or 0) for r in rules or []
               if isinstance(r, dict) and r.get("type") == "required_status_checks"
               for c in (r.get("parameters") or {}).get("required_status_checks") or []
               if isinstance(c, dict) and c.get("context")}
        return out  # {} when the branch requires no checks at all

    def _maybe(self, repo: str, path: str) -> list | None:
        """GitHub answers 404 or 403 when a security feature is off for the repo."""
        try:
            res = self._call("GET", repo, path, ok404=True)
        except GitHubError as exc:
            if " 403" in str(exc):
                return None
            raise
        return res if isinstance(res, list) or res is None else res.get("items", [])

    def code_scanning_alerts(self, *, repo, pr=None, ref=None):
        q = "state=open&per_page=100" + (f"&pr={pr}" if pr else f"&ref={quote(ref, safe='')}" if ref else "")
        return self._maybe(repo, f"/code-scanning/alerts?{q}")

    def dependency_diff(self, *, repo, base, head):
        return self._maybe(repo, f"/dependency-graph/compare/{quote(base, safe='')}...{quote(head, safe='')}")

    def secret_alerts(self, *, repo):
        return self._maybe(repo, "/secret-scanning/alerts?state=open&per_page=100")

    def dependabot_alerts(self, *, repo):
        return self._maybe(repo, "/dependabot/alerts?state=open&per_page=100")

    def pull_request(self, *, repo, number):
        p = self._call("GET", repo, f"/pulls/{int(number)}", ok404=True)
        if p is None:
            return None
        head, base = p.get("head") or {}, p.get("base") or {}
        return {"number": p["number"], "title": p.get("title") or "", "body": p.get("body") or "",
                "author": (p.get("user") or {}).get("login", ""), "branch": head.get("ref", ""),
                "head_sha": head.get("sha", ""), "base_sha": base.get("sha", ""), "draft": bool(p.get("draft")),
                "state": p.get("state", ""), "merged": bool(p.get("merged_at")),
                "mergeable": p.get("mergeable"),  # None while GitHub is still working it out
                "fork": (head.get("repo") or {}).get("full_name", repo) != repo,
                "changed_files": p.get("changed_files")}

    def pr_patches(self, *, repo, number):
        out: list[dict] = []
        for page in range(1, 31):
            rows = self._call("GET", repo, f"/pulls/{int(number)}/files?per_page=100&page={page}", ok404=True)
            if rows is None:
                return None
            out += [{"path": f["filename"], "status": f.get("status", "modified"), "patch": f.get("patch") or "",
                     "changes": f.get("changes")}
                    for f in rows]
            if len(rows) < 100:
                break
        return out

    def pr_review(self, *, repo, number, review_id):
        path = f"/pulls/{int(number)}/reviews/{int(review_id)}"
        r = self._call("GET", repo, path, ok404=True)
        if r is None:
            return None
        # shortcut: a review's first 100 line comments; page through when someone leaves more.
        rows = self._call("GET", repo, f"{path}/comments?per_page=100") or []
        return {"author": (r.get("user") or {}).get("login", ""), "state": str(r.get("state") or "").lower(),
                "commit": r.get("commit_id") or "", "body": r.get("body") or "",
                "comments": [{"at": f"{c.get('path', '')}:{c.get('line') or c.get('original_line') or ''}".rstrip(":"),
                              "text": c.get("body") or ""} for c in rows]}

    def upsert_comment(self, *, repo, number, marker, body):
        found = None
        for page in range(1, 11):
            rows = self._call("GET", repo, f"/issues/{int(number)}/comments?per_page=100&page={page}") or []
            found = next((c["id"] for c in rows if (c.get("body") or "").startswith(marker)), found)
            if len(rows) < 100:
                break
        if found is not None:
            self._call("PATCH", repo, f"/issues/comments/{found}", {"body": body})
        else:
            self._call("POST", repo, f"/issues/{int(number)}/comments", {"body": body})

    def pr_files(self, *, repo, number):
        out: list[dict] = []
        for page in range(1, 31):  # GitHub lists at most 3,000 files
            rows = self._call("GET", repo, f"/pulls/{int(number)}/files?per_page=100&page={page}", ok404=True)
            if rows is None:
                return None
            out += [{"path": f["filename"], "status": f.get("status", "modified"),
                     "additions": int(f.get("additions") or 0)} for f in rows]
            if len(rows) < 100:
                break
        return out

    def open_pull_requests(self, *, repo):
        rows = self._call("GET", repo, "/pulls?state=open&per_page=100") or []
        return [{"number": p["number"], "title": p.get("title", ""), "body": p.get("body") or "",
                 "author": (p.get("user") or {}).get("login", ""), "branch": (p.get("head") or {}).get("ref", ""),
                 "base": (p.get("base") or {}).get("ref", ""),
                 "head_sha": (p.get("head") or {}).get("sha", ""), "url": p.get("html_url", ""),
                 "fork": ((p.get("head") or {}).get("repo") or {}).get("full_name") != repo} for p in rows]

    # -- provisioning
    def _abs(self, method: str, org: str, path: str, body: dict | None = None, *, ok404: bool = False):
        data = json.dumps(body).encode() if body is not None else None
        req = Request(f"{self.api}{path}", data=data, method=method, headers={
            "Authorization": f"Bearer {self.tokens.token(org)}", "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "valxel-sdlc",
            **({"Content-Type": "application/json"} if data else {}),
        })
        try:
            with self.opener.open(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except HTTPError as exc:
            if ok404 and exc.code == 404:
                return None
            detail = ""
            try:
                detail = json.loads(exc.read().decode("utf-8")).get("message", "")
            except Exception:
                pass
            raise GitHubError(f"GitHub {method} {path}: {exc.code} {detail}".strip(), exc.code) from exc

    def get_file(self, *, repo, path, ref):
        query = f"?ref={quote(ref, safe='')}" if ref else ""
        res = self._call("GET", repo, f"/contents/{quote(path)}{query}", ok404=True)
        if not res or not isinstance(res, dict) or "content" not in res:
            return None
        return base64.b64decode(res["content"]).decode("utf-8")

    def list_dir(self, *, repo, path, ref):
        query = f"?ref={quote(ref, safe='')}" if ref else ""
        res = self._call("GET", repo, f"/contents/{quote(path.rstrip('/'))}{query}", ok404=True)
        return sorted(e["name"] for e in res if isinstance(e, dict) and e.get("type") == "file") \
            if isinstance(res, list) else []

    def file_commits(self, *, repo, path, limit) -> list[str]:
        got = self._call("GET", repo, f"/commits?path={quote(path)}&per_page={int(limit)}")
        return [c["sha"] for c in got or [] if isinstance(c, dict) and c.get("sha")]

    def get_bytes(self, *, repo, path, ref):
        query = f"?ref={quote(ref, safe='')}" if ref else ""
        res = self._call("GET", repo, f"/contents/{quote(path)}{query}", ok404=True)
        if not res or not isinstance(res, dict) or "content" not in res:
            return None
        return base64.b64decode(res["content"])

    def head_sha(self, *, repo) -> str:
        branch = (self._call("GET", repo, "") or {}).get("default_branch") or "main"
        return str((self._call("GET", repo, f"/commits/{quote(branch, safe='')}") or {}).get("sha") or "")

    def create_repo(self, *, repo, template, private, description) -> str:
        org, name = repo.split("/", 1)
        if self._abs("GET", org, f"/repos/{repo}", ok404=True):
            return "exists"
        if template:
            self._abs("POST", org, f"/repos/{template}/generate", {
                "owner": org, "name": name, "description": description, "private": private,
                "include_all_branches": False})
        else:
            self._abs("POST", org, f"/orgs/{quote(org)}/repos", {
                "name": name, "description": description, "private": private, "auto_init": True})
        return "created"

    def update_repo(self, *, repo, merge, default_branch, description=None, features=None, is_template=None) -> None:
        self._call("PATCH", repo, "", repo_settings_body(merge, default_branch, description, features, is_template))

    def enable_security(self, *, repo, dependency_graph=True, dependabot_alerts=True,
                        dependabot_security_updates=True, secret_scanning=True, push_protection=True,
                        code_scanning_default_setup=True, **extra) -> None:
        """Turn on the features asked for. Features passed False are left as they are (a feature
        the plan lacks, e.g. without Advanced Security, is not switched off by the reconciler)."""
        if dependabot_alerts or dependency_graph:
            self._call("PUT", repo, "/vulnerability-alerts")  # also turns on the dependency graph
        if dependabot_security_updates:
            self._call("PUT", repo, "/automated-security-fixes")
        if extra.get("private_vulnerability_reporting"):
            self._call("PUT", repo, "/private-vulnerability-reporting")
        sa = {k: {"status": "enabled"} for k, on in (
            ("secret_scanning", secret_scanning), ("secret_scanning_push_protection", push_protection)) if on}
        if sa:
            self._call("PATCH", repo, "", {"security_and_analysis": sa})
        if code_scanning_default_setup:
            self._call("PATCH", repo, "/code-scanning/default-setup", {"state": "configured"})

    def grant_team(self, *, org, team, repo, permission) -> None:
        self._abs("PUT", org, f"/orgs/{quote(org)}/teams/{quote(team)}/repos/{repo}", {"permission": permission})

    def team_member(self, *, org, team, login) -> bool | None:
        """GET /orgs/{org}/teams/{team}/memberships/{login}: active means a member; 404 means not.
        Needs the app's organization permission Members: read."""
        try:
            m = self._abs("GET", org, f"/orgs/{quote(org)}/teams/{quote(team)}/memberships/{quote(login)}", ok404=True)
        except (GitHubError, OSError, KeyError, RuntimeError, ValueError):
            return None  # no token for that org, no permission, GitHub down: it couldn't say
        return bool(m) and m.get("state") == "active"

    def set_topics(self, *, repo, topics) -> None:
        self._call("PUT", repo, "/topics", {"names": topics})

    def set_properties(self, *, repo, properties) -> None:
        if properties:
            self._call("PATCH", repo, "/properties/values", {
                "properties": [{"property_name": k, "value": v} for k, v in properties.items()]})

    def upsert_ruleset(self, *, repo, branch, spec, target: str = "branch") -> str:
        body = ruleset_body(spec, target=target)
        existing = next((r for r in self._call("GET", repo, "/rulesets") or [] if r.get("name") == body["name"]), None)
        if existing:
            self._call("PUT", repo, f"/rulesets/{existing['id']}", body)
        else:
            self._call("POST", repo, "/rulesets", body)
        return body["name"]

    # -- reading what a repo has now, for the standards reconciler (valxel_sdlc.repo_standards)
    def repo_state(self, *, repo) -> dict | None:
        """The repo's settings, security features, rulesets, topics, properties, team access and
        standard files, normalized for comparison with the standards. None if it doesn't exist."""
        info = self._call("GET", repo, "", ok404=True)
        if info is None:
            return None
        org = repo.split("/", 1)[0]
        sa = info.get("security_and_analysis") or {}

        def status(*keys):
            for k in keys:
                if (sa.get(k) or {}).get("status"):
                    return sa[k]["status"] == "enabled"
            return None

        public = info.get("visibility") == "public" or info.get("private") is False
        ghas_code = public or bool(status("code_security", "advanced_security"))
        ghas_secrets = public or bool(status("secret_protection", "advanced_security"))
        alerts = self._call("GET", repo, "/vulnerability-alerts", ok404=True) is not None
        # The dependency graph has no setting in the API; its SBOM exists only while it's on.
        graph = self._call("GET", repo, "/dependency-graph/sbom", ok404=True) is not None
        # Read from its own endpoint: security_and_analysis is empty for private repos on GitHub Free.
        fixes = bool((self._call("GET", repo, "/automated-security-fixes", ok404=True) or {}).get("enabled"))
        try:
            cs = (self._call("GET", repo, "/code-scanning/default-setup", ok404=True) or {}).get("state") == "configured"
        except GitHubError as exc:
            if exc.status not in (403, 422):
                raise
            cs, ghas_code = False, False
        rulesets, has_rulesets = {}, True
        try:
            listed = self._call("GET", repo, "/rulesets") or []
        except GitHubError as exc:
            # Private repos on GitHub Free have no rulesets (or branch protection): "Upgrade to
            # GitHub Pro or make this repository public".
            if exc.status != 403:
                raise
            listed, has_rulesets = [], False
        for r in listed:
            if r.get("source_type", "Repository") == "Repository":
                rulesets[r["name"]] = self._call("GET", repo, f"/rulesets/{r['id']}")
        teams = {t["slug"]: t.get("permission", "pull") for t in self._call("GET", repo, "/teams") or []}
        props = {p["property_name"]: p.get("value") for p in
                 (self._call("GET", repo, "/properties/values", ok404=True) or [])}
        files = {}
        for path in (".github/dependabot.yml", "SECURITY.md"):
            files[path] = self.get_file(repo=repo, path=path, ref="")
        # GitHub reads CODEOWNERS from .github/, the root or docs/.
        files[".github/CODEOWNERS"] = next((c for c in (self.get_file(repo=repo, path=p, ref="") for p in (
            ".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS")) if c is not None), None)
        try:
            pvr = bool((self._call("GET", repo, "/private-vulnerability-reporting", ok404=True) or {}).get("enabled"))
        except GitHubError:
            pvr = False
        return {
            "settings": {k: info.get(k) for k in (
                "allow_squash_merge", "allow_merge_commit", "allow_rebase_merge", "delete_branch_on_merge",
                "allow_auto_merge", "allow_update_branch", "squash_merge_commit_title",
                "squash_merge_commit_message", "default_branch", "has_wiki", "has_projects", "has_discussions",
                "is_template")},
            "visibility": info.get("visibility") or ("private" if info.get("private") else "public"),
            "archived": bool(info.get("archived")),
            "security": {"dependabot_alerts": alerts, "dependency_graph": graph,
                         "dependabot_security_updates": fixes,
                         "private_vulnerability_reporting": pvr,
                         "secret_scanning": bool(status("secret_scanning")),
                         "push_protection": bool(status("secret_scanning_push_protection")),
                         "code_scanning_default_setup": cs},
            "available": {"code_scanning": ghas_code, "secret_scanning": ghas_secrets, "rulesets": has_rulesets},
            "rulesets": rulesets, "topics": list((self._call("GET", repo, "/topics") or {}).get("names") or []),
            "properties": props, "teams": teams, "files": files, "org": org,
        }

    def ensure_org_properties(self, *, org, names) -> None:
        """Define the organization's custom properties the standards set (string values)."""
        have = {p["property_name"] for p in self._abs("GET", org, f"/orgs/{quote(org)}/properties/schema") or []}
        missing = [n for n in names if n not in have]
        if missing:
            self._abs("PATCH", org, f"/orgs/{quote(org)}/properties/schema", {"properties": [
                {"property_name": n, "value_type": "string",
                 "description": "Set by the Valxel SDLC repo standards"} for n in missing]})

    def dispatch(self, *, repo, event_type, payload) -> None:
        """repository_dispatch: starts the repo's post-deploy workflow (templates ship one)."""
        self._call("POST", repo, "/dispatches", {"event_type": event_type, "client_payload": payload})
