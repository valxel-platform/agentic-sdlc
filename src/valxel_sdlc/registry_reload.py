"""The registry, read while the tool runs (ADR 0018, T-211).

Which products exist is a deployment's own registry repo (VALXEL_REGISTRY_REPO), mounted as a file
(VALXEL_REGISTRY_FILE) that its sync keeps current. A merged registration takes effect without a
release: every process checks the file at most once a minute (the API from its request middleware,
the watcher as a job) and takes a changed one that parses and names only known data classes; a
broken one is logged and the last good one stays. The products, workspaces, platform limits and
inception settings change; where governance is read from and the platform repo need a restart.
"""

from __future__ import annotations

import hashlib
import logging
import time

import yaml

from .config import registry_parts

log = logging.getLogger(__name__)
EVERY_S = 60.0
_checked: dict[int, float] = {}


def maybe(settings, every_s: float = EVERY_S) -> bool:
    """reload(), at most once every `every_s` seconds for these settings."""
    now = time.monotonic()
    last = _checked.get(id(settings))
    if last is not None and now - last < every_s:
        return False
    _checked[id(settings)] = now
    return reload(settings)


def reload(settings) -> bool:
    """Take the registry file if it changed and it's valid. True when the settings changed."""
    path = settings.registry_file
    if path is None:
        return False
    try:
        raw = path.read_bytes()
    except OSError as exc:
        log.warning("The registry %s can't be read (%s); keeping the one loaded", path, exc)
        return False
    seen = hashlib.sha256(raw).hexdigest()
    if seen == settings.registry_seen:
        return False
    settings.registry_seen = seen  # a broken version is reported once, not every minute
    try:
        parts = registry_parts(yaml.safe_load(raw) or {})
        unknown = sorted({e.data_class for e in parts["registry"].values()} - set(settings.data_classes))
        if unknown:
            raise ValueError(f"data class {', '.join(unknown)} isn't in models.yaml")
    except Exception as exc:  # noqa: BLE001 - any mistake in the file leaves the running registry alone
        log.error("The registry %s changed but wasn't applied: %s", path, exc)
        return False
    added = sorted(set(parts["registry"]) - set(settings.registry))
    removed = sorted(set(settings.registry) - set(parts["registry"]))
    for name, value in parts.items():
        setattr(settings, name, value)
    log.info("Registry reloaded from %s: added %s, removed %s", path, added or "none", removed or "none")
    return True
