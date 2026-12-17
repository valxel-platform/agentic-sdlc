"""ADR 0018: the registry is read while the tool runs, and what steers the agents has one copy."""

from __future__ import annotations

import shutil

import pytest

from valxel_sdlc import registry_reload
from valxel_sdlc.agents import context, untrusted
from valxel_sdlc.config import _repo_root, default_config_dir, load_settings

NEW = ("  NEW: { kind: product, org: acme-new, repo: new-governance, ref: main, data_class: general,"
       " workspace: wrkspc-shared }\n")


@pytest.fixture
def settings(tmp_path, monkeypatch):
    reg = tmp_path / "registry.yaml"
    shutil.copy(_repo_root() / "config" / "registry.yaml", reg)
    monkeypatch.setenv("VALXEL_REGISTRY_FILE", str(reg))
    return load_settings(mode="stub", database_url="")


def _add(settings, line: str) -> None:
    text = settings.registry_file.read_text()
    settings.registry_file.write_text(text.replace("products:\n", "products:\n" + line, 1))


def test_a_merged_registration_is_taken_without_a_restart(settings):
    assert "NEW" not in settings.registry and not registry_reload.reload(settings)  # unchanged: nothing to do
    _add(settings, NEW)
    assert registry_reload.reload(settings)
    assert settings.registry["NEW"].workspace == "wrkspc-shared" and settings.registry["NEW"].data_class == "general"


def test_a_broken_registry_leaves_the_running_one(settings, caplog):
    before = dict(settings.registry)
    settings.registry_file.write_text("products: [not, a, map\n")
    assert not registry_reload.reload(settings) and settings.registry == before
    assert "wasn't applied" in caplog.text
    caplog.clear()
    assert not registry_reload.reload(settings) and "wasn't applied" not in caplog.text  # reported once


def test_a_data_class_models_yaml_doesnt_know_is_refused(settings):
    _add(settings, NEW.replace("data_class: general", "data_class: secret-sauce"))
    assert not registry_reload.reload(settings) and "NEW" not in settings.registry


def test_processes_check_at_most_once_a_minute(settings):
    registry_reload._checked.pop(id(settings), None)
    assert not registry_reload.maybe(settings)  # checked now: nothing changed
    _add(settings, NEW)
    assert not registry_reload.maybe(settings)  # within the minute: not read again
    assert registry_reload.maybe(settings, every_s=0) and "NEW" in settings.registry


def test_the_watcher_reloads_it(settings):
    from types import SimpleNamespace

    from valxel_sdlc.engine_parts.watching import WatchingMixin

    eng = SimpleNamespace(services=SimpleNamespace(settings=settings, db_pool=None))
    _add(settings, NEW)
    assert WatchingMixin.reload_registry(eng) is True and "NEW" in settings.registry  # type: ignore[arg-type]


def test_personas_come_only_from_the_config_and_keep_the_rules_in_code(tmp_path, monkeypatch):
    assert not (_repo_root() / "src" / "valxel_sdlc" / "agents" / "personas").exists()
    text = context.persona("critic")
    assert untrusted.RULE in text  # appended by the code, whatever the config says
    cfg = tmp_path / "config"
    shutil.copytree(default_config_dir(), cfg)
    (cfg / "personas" / "critic.md").unlink()
    monkeypatch.setenv("VALXEL_CONFIG_DIR", str(cfg))
    context.persona.cache_clear()
    try:
        with pytest.raises(FileNotFoundError, match="No persona for the critic role"):
            context.persona("critic")
    finally:
        monkeypatch.delenv("VALXEL_CONFIG_DIR")
        context.persona.cache_clear()
