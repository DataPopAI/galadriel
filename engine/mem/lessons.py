"""The latest weekend review's lessons, for the agents' memory facts (engine/mem/review.py)."""

from __future__ import annotations

import json
from typing import Any

from engine.plumbing.paths import state_dir

__all__ = ["weekend_lessons"]


def weekend_lessons() -> dict[str, Any] | None:
    """``{"date", "lessons": [...]}`` from ``learning/lessons.json``; None before the first review."""
    try:
        doc = json.loads((state_dir() / "learning" / "lessons.json").read_text())
    except (OSError, ValueError):
        return None
    return {"date": doc.get("date"), "lessons": list(doc.get("lessons") or [])[:8]}
