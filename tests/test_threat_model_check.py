"""scripts/threat_model_check.py: a way in or a credential needs ADR 0008's table, or a reason."""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("threat_model_check", ROOT / "scripts/threat_model_check.py")
tmc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tmc)


def test_routes_and_credentials_count_and_comments_and_tests_dont():
    added = {
        "src/valxel_sdlc/api/routers/things.py": ['@router.post("/things")', "    return 1"],
        # The routers' own name for their APIRouter: every route in api/routers is written this way.
        "src/valxel_sdlc/api/routers/stuff.py": ['    @api.post("/products/{product_id}/stuff")'],
        "src/valxel_sdlc/minting.py": ["    tok = secrets.token_urlsafe(32)", "    # jwt.encode( in a comment"],
        "src/valxel_sdlc/web/app.py": ['    routes = [Route("/x", x)]'],
        "tests/test_x.py": ['@router.get("/t")'],
        "docs/notes.md": ["secrets.token_hex()"],
    }
    hits = tmc.triggers(added, ["config/egress.yaml"])
    assert hits[0] == "config/egress.yaml: where agents may connect changed"
    assert sum("a new route" in h for h in hits) == 3 and sum("a credential" in h for h in hits) == 1
    assert not any(h.startswith(("tests/", "docs/")) for h in hits)
    assert tmc.triggers({"src/valxel_sdlc/x.py": ["def tokens_left():"]}, []) == []


def test_the_adr_or_a_written_reason_satisfies_it():
    assert tmc.satisfied([tmc.ADR], "") == f"{tmc.ADR} changed"
    assert tmc.satisfied([], "Fixes a thing.\n\nThreat model: no change, a read-only route behind the same sign-in")
    assert tmc.satisfied([], "Threat model: no change, short") == ""  # a reason, not a word
    assert tmc.satisfied([], "") == ""


def _repo(tmp_path: Path) -> Path:
    def git(*a):
        subprocess.run(["git", *a], cwd=tmp_path, check=True, capture_output=True)
    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "src").mkdir()
    (tmp_path / "src/a.py").write_text("x = 1\n")
    git("add", ".")
    git("commit", "-qm", "base")
    (tmp_path / "src/a.py").write_text("x = 1\nkey = secrets.token_hex(16)\n")
    git("commit", "-qam", "change")
    return tmp_path


def test_it_reads_the_change_from_git(tmp_path):
    repo = _repo(tmp_path)
    assert tmc.added_lines("HEAD~1", cwd=repo) == {"src/a.py": ["key = secrets.token_hex(16)"]}
    assert tmc.changed_files("HEAD~1", cwd=repo) == ["src/a.py"]


def test_main_fails_without_the_table_and_passes_with_a_reason(tmp_path, monkeypatch, capsys):
    repo = _repo(tmp_path)
    real_added, real_files = tmc.added_lines, tmc.changed_files
    monkeypatch.setattr(tmc, "added_lines", lambda base: real_added(base, cwd=repo))
    monkeypatch.setattr(tmc, "changed_files", lambda base: real_files(base, cwd=repo))
    monkeypatch.delenv("PR_BODY", raising=False)
    assert tmc.main(["--base", "HEAD~1"]) == 1
    assert "a credential" in capsys.readouterr().err
    body = tmp_path / "body.txt"
    body.write_text("Threat model: no change, a test fixture key that never leaves the process")
    assert tmc.main(["--base", "HEAD~1", "--body-file", str(body)]) == 0
    monkeypatch.setattr(tmc, "added_lines", lambda base: {})
    assert tmc.main(["--base", "HEAD~1"]) == 0
    assert "nothing in this change" in capsys.readouterr().out
