#!/usr/bin/env python3
"""The threat model keeps up with the code (ADR 0008; CLAUDE.md, security rules).

ADR 0008's table is the tool's one list of threats and controls, and it says it is kept current in
the pull request that changes a control. This makes that a check: a pull request that adds a way in
or a credential has to touch the table, or say in its description why the table doesn't change.

What counts, in lines the pull request adds under src/ and config/:

  a way in     a new HTTP route (a router or app decorator, a Route or Mount), or a change to
               config/egress.yaml (where agents may connect)
  a credential minting, sealing, signing or storing one: secrets.token_*, jwt.encode, seal(,
               mint, a vault put or create_secret, an Authorization header built, a client secret

What satisfies it:

  docs/adr/0008-threat-model-agent-plane.md changed in the same pull request, or
  a line in the description: `Threat model: no change, <why, at least 20 characters>`

    python scripts/threat_model_check.py --base <sha> [--body-file FILE]
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ADR = "docs/adr/0008-threat-model-agent-plane.md"
# The routers name their APIRouter `api` (api/routers/*.py); the apps, `app` or `router`.
ROUTE = re.compile(r"@(?:\w+\.)?(?:router|app|api)\.(?:get|post|put|patch|delete|api_route|websocket)\("
                   r"|\b(?:Route|Mount|WebSocketRoute)\(")
CREDENTIAL = re.compile(
    r"secrets\.token_\w+\(|jwt\.encode\(|\bseal\(|\bmint\w*\(|vault\.put\(|create_secret\(|"
    r"[\"']Authorization[\"']\s*:|client_secret\s*=")
WAIVER = re.compile(r"^\s*Threat model:\s*no change,\s*(?P<why>.{20,})$", re.I | re.M)
EXEMPT = ("tests/", "docs/")


def added_lines(base: str, cwd: Path = ROOT) -> dict[str, list[str]]:
    """{path: [added line, ...]} between `base` and HEAD (new files whole)."""
    cmd = ["git", "diff", "--unified=0", "--no-color", f"{base}...HEAD", "--", "src", "config"]
    out = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=True).stdout  # noqa: S603
    found: dict[str, list[str]] = {}
    path = ""
    for line in out.splitlines():
        if line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else ""
        elif line.startswith("+") and path:
            found.setdefault(path, []).append(line[1:])
    return found


def changed_files(base: str, cwd: Path = ROOT) -> list[str]:
    cmd = ["git", "diff", "--name-only", "--diff-filter=AMR", f"{base}...HEAD"]
    out = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=True).stdout  # noqa: S603
    return [f for f in out.splitlines() if f]


def triggers(added: dict[str, list[str]], files: list[str]) -> list[str]:
    """What in the change needs the threat model: one line each."""
    hits = []
    if "config/egress.yaml" in files:
        hits.append("config/egress.yaml: where agents may connect changed")
    for path, lines in sorted(added.items()):
        if path.startswith(EXEMPT) or not path.endswith((".py", ".yaml", ".yml")):
            continue
        for text in lines:
            code = text.split("#", 1)[0]
            if ROUTE.search(code):
                hits.append(f"{path}: a new route: {text.strip()[:120]}")
            elif CREDENTIAL.search(code):
                hits.append(f"{path}: a credential: {text.strip()[:120]}")
    return hits


def satisfied(files: list[str], body: str) -> str:
    """Why the change passes, or '' when it doesn't."""
    if ADR in files:
        return f"{ADR} changed"
    m = WAIVER.search(body or "")
    return f"the description says: {m.group('why').strip()}" if m else ""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--base", required=True, help="the pull request's base commit")
    ap.add_argument("--body-file", help="the pull request's description (else $PR_BODY)")
    args = ap.parse_args(argv)
    body = Path(args.body_file).read_text() if args.body_file else os.environ.get("PR_BODY", "")
    files = changed_files(args.base)
    hits = triggers(added_lines(args.base), files)
    if not hits:
        print("threat model: nothing in this change needs it")
        return 0
    why = satisfied(files, body)
    if why:
        print(f"threat model: {len(hits)} change(s) to weigh, and {why}")
        return 0
    print("threat model: this change adds a way in or a credential, and ADR 0008's table doesn't change:",
          file=sys.stderr)
    for h in hits:
        print(f"  {h}", file=sys.stderr)
    print(f"Add or update its row in {ADR} (which attacker, which entry point, the control, a test), or put\n"
          "`Threat model: no change, <why>` in the pull request's description.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
