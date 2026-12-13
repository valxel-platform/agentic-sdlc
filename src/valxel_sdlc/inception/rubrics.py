"""What the critic judges in each inception document, read from config/inception.yaml so a change to
a checklist goes through the config gate's replay like a prompt change. Each must-have item is met
only with a quote that is really in the document."""

from __future__ import annotations

from pathlib import Path

import yaml

from ..evaluators.rubrics import Item


def for_doc(config_dir: str | Path, doc: str) -> tuple[Item, ...]:
    """The checklist for one inception document. A missing file or document is a broken config: raise."""
    data = yaml.safe_load((Path(config_dir) / "inception.yaml").read_text()) or {}
    rows = (data.get("rubrics") or {}).get(doc)
    if not rows:
        raise KeyError(f"config/inception.yaml has no rubric for the {doc}")
    return tuple(Item(str(r["id"]), str(r["text"]), bool(r.get("must", True))) for r in rows)
