"""A reviewer's "Request changes" on a pull request sends the change back at G5.

GitHub's event only says where to look. The review is read back from GitHub with the tool's own App,
so a forged event decides nothing. It counts when all of these hold:

- the review still requests changes, and is about the pull request's current commit (a redelivered
  event, or one about code since rebuilt, doesn't send the work back again);
- G5 is waiting for that pull request's lane;
- its author is one of that gate's approvers by their linked GitHub account, checked with GitHub now
  (cloud_access.gate_approver). Anyone can comment on a public repository; nobody else is listened to.

It can only send work back. Approving G5 stays in the tool, behind a recent sign-in and separation of
duties. Comments and approvals on GitHub decide nothing, and neither does a review left before G5 opens.
"""

from __future__ import annotations

import logging

from .cloud_access import gate_approver
from .decisions import with_comments

log = logging.getLogger(__name__)
MAX_FEEDBACK = 20_000  # characters: a review is a few comments, not a document


class NotCounted(Exception):
    """Why a review sends nothing back."""


def on_review(engine, event: dict) -> str:
    """What became of a submitted review: 'sent back', or why it wasn't."""
    fid = ""
    try:
        fid, item, review = _counted(engine, event)
        feedback = with_comments(review["body"], [{"quote": c["at"], "text": c["text"]} for c in review["comments"]])
        if not feedback.strip():
            raise NotCounted("says nothing to change")
        engine.decide(fid, item["interrupt_id"], {"decision": "revise", "approver": review["author"], "via": "github",
                                                  "feedback": feedback[:MAX_FEEDBACK]}, background=True)
    except NotCounted as why:
        return str(why)
    except (RuntimeError, ValueError) as exc:  # busy, paused, governance unreadable; or sent back too often
        log.warning("%s: a review wasn't sent back: %s", fid or "G5", exc)
        return f"not sent back: {exc}"
    return "sent back"


def _counted(engine, event: dict) -> tuple[str, dict, dict]:
    """The feature, its waiting G5 and the review, all read back; NotCounted when the review isn't one to act on."""
    repo = str((event.get("repository") or {}).get("full_name") or "")
    number = (event.get("pull_request") or {}).get("number")
    review_id = (event.get("review") or {}).get("id")
    if event.get("action") != "submitted" or not (repo and number and review_id):
        raise NotCounted("ignored")
    github = engine.services.github
    pr = github.pull_request(repo=repo, number=int(number))
    if not pr or pr.get("fork") or not pr["branch"].startswith("feature/"):
        raise NotCounted("not the tool's pull request")
    review = github.pr_review(repo=repo, number=int(number), review_id=int(review_id))
    if not review or review["state"] != "changes_requested" or review["commit"] != pr["head_sha"]:
        raise NotCounted("doesn't request changes to the current commit")
    fid = pr["branch"].split("/", 1)[1]
    try:
        item = next((p for p in engine.pending(fid) if p.get("type") == "gate" and p.get("gate") == "g5"
                     and f"{repo}#{number}" in (p.get("pull_requests") or [])), None)
    except KeyError:
        item = None
    if item is None:
        raise NotCounted("G5 isn't waiting for it")
    item = engine.item(fid, item["interrupt_id"], fresh=True)  # today's approvers
    workspace = engine.services.snapshot(item["lane"]).product.workspace
    if not gate_approver(engine.services, review["author"], item.get("approvers") or [], workspace):
        raise NotCounted("not from a G5 approver")
    return fid, item, review
