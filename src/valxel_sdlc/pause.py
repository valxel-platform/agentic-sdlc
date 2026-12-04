"""The workspace kill switch's enforcement (ADR 0008, fix 8; the state is Workspaces.pause).

While a workspace is paused:

- no agent session starts: every runtime is wrapped (Services.runtime_for), and a session for a
  paused workspace is refused as unavailable, so the feature waits rather than fails, and runs
  once the workspace is resumed;
- a running session ends at its next step or keep-alive (at most 15 seconds apart): the step
  reader (agent_steps.read) asks `stop()` on every line. Leaving the stream ends the sandbox, the
  gateway token and the git pass, as any session's end does;
- gate decisions are held (FeatureEngine.decide).

The pause state is Workspaces.paused, which callers pass in: without workspaces nothing is paused.
"""

from __future__ import annotations

import contextvars
from collections.abc import Callable
from typing import Any

from .gateway import ProviderUnavailable


class WorkspacePaused(ProviderUnavailable):
    """The workspace is paused: try again once it's resumed. Transient on purpose: work waits."""


Check = Callable[[str], "dict | None"]
# The running session's (workspace, check), for stop(): set by PausableRuntime around each session.
_running: contextvars.ContextVar[tuple[str, Check | None]] = contextvars.ContextVar("valxel_paused",
                                                                                    default=("", None))


def why(workspace: str, check: Check | None) -> str:
    """Why `workspace`'s agents may not run now, or ''."""
    if not (workspace and check):
        return ""
    got = check(workspace)
    return f"workspace {workspace} is paused: {got.get('reason', '')}" if got else ""


def refuse_if_paused(workspace: str, check: Check | None) -> None:
    reason = why(workspace, check)
    if reason:
        raise WorkspacePaused(reason)


def stop() -> None:
    """Raise WorkspacePaused when the running session's workspace was paused (agent_steps.read)."""
    refuse_if_paused(*_running.get())


class PausableRuntime:
    """A runtime that refuses sessions for a paused workspace, and marks each session it runs so
    its step reader can end it once the workspace is paused."""

    def __init__(self, inner: Any, check: Check | None) -> None:
        self.inner, self.check = inner, check
        self.name = inner.name
        self.capabilities = getattr(inner, "capabilities", None)

    def __getattr__(self, item):
        return getattr(self.inner, item)

    def run(self, task):
        ws = getattr(getattr(task, "tags", None), "workspace", "") or ""
        refuse_if_paused(ws, self.check)
        token = _running.set((ws, self.check))
        try:
            return self.inner.run(task)
        finally:
            _running.reset(token)
