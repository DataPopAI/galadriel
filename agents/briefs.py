"""Step 2: the desk brief — the one format every desk agent hands the Execution agent.

```json
{"desk": "orderbook", "ts": "...", "bias": "LONG|SHORT|NEUTRAL", "conviction": 0.0-1.0,
 "key_levels": [{"price": 25450, "kind": "support|resistance|magnet|trap|pivot", "why": "..."}],
 "changed": "...", "warnings": ["..."], "note": "...", "facts": {...the code's numbers, verbatim...}}
```

The model writes only the judgement fields. ``facts`` are attached here from the code, never from the reply.
Every judgement field is validated and clipped; a brief that fails becomes NEUTRAL / 0 with the reason as a
warning, so a bad reply can only make the fund more cautious, never less.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

__all__ = ["BIASES", "BRIEF_SCHEMA_TEXT", "LEVEL_KINDS", "neutral_brief", "validate_brief"]

BIASES = ("LONG", "SHORT", "NEUTRAL")
LEVEL_KINDS = ("support", "resistance", "magnet", "trap", "pivot")
MAX_LEVELS = 5
MAX_WARNINGS = 5
LEVEL_BAND_FRAC = 0.03  # a key level more than 3% from the price is a hallucination: dropped

BRIEF_SCHEMA_TEXT = (
    'Reply with ONE JSON object, no prose: {"bias": "LONG"|"SHORT"|"NEUTRAL", "conviction": 0.0-1.0, '
    '"key_levels": [{"price": number, "kind": "support"|"resistance"|"magnet"|"trap"|"pivot", "why": "<=12 words"}] '
    '(at most 5, prices copied from the facts), "changed": "<=20 words: what moved since your last brief", '
    '"warnings": ["<=15 words each", at most 5], "note": "<=25 words: your interpretation", '
    '"evidence": ["<=15 words each: OBSERVED facts with their numbers, at most 6"], '
    '"contradictory_evidence": ["<=15 words each: facts against your bias, at most 5"], '
    '"invalidation_conditions": ["<=15 words each: what would prove your bias wrong, at most 4"], '
    '"recommendation": "<=20 words", "data_quality": "HIGH"|"MEDIUM"|"LOW" (how complete and fresh your facts '
    "are)}. Keep observed facts (evidence) apart from interpretation (note). "
    "LONG = favours buying CE (Nifty up); SHORT = favours buying PE (Nifty down). Use NEUTRAL with low "
    "conviction when the facts are thin, stale or contradictory. Never invent a number that is not in the facts."
)


def _s(x: Any, n: int) -> str:
    return " ".join(str(x or "").split())[:n]


def neutral_brief(desk: str, ts: str, facts: Mapping[str, Any], reason: str) -> dict[str, Any]:
    return {"desk": desk, "ts": ts, "bias": "NEUTRAL", "conviction": 0.0, "key_levels": [], "changed": "",
            "warnings": [reason], "note": "", "facts": dict(facts), "valid": False}  # fmt: skip


def validate_brief(
    desk: str, ts: str, reply: Mapping[str, Any], facts: Mapping[str, Any], price: float | None
) -> dict[str, Any]:
    bias = str(reply.get("bias", "")).upper()
    if bias not in BIASES:
        return neutral_brief(desk, ts, facts, f"brief rejected: bias {bias!r}")
    try:
        conv = float(reply.get("conviction"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return neutral_brief(desk, ts, facts, "brief rejected: conviction not a number")
    conv = min(1.0, max(0.0, conv))
    warnings = [_s(w, 120) for w in list(reply.get("warnings") or [])[:MAX_WARNINGS] if w]
    levels = []
    for lv in list(reply.get("key_levels") or []):
        if not isinstance(lv, Mapping):
            continue
        try:
            p = float(lv.get("price"))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        if price and abs(p - price) > LEVEL_BAND_FRAC * price:
            warnings.append(f"dropped level {p:g}: too far from price")
            continue
        kind = str(lv.get("kind", "pivot")).lower()
        levels.append({"price": p, "kind": kind if kind in LEVEL_KINDS else "pivot", "why": _s(lv.get("why"), 90)})
        if len(levels) >= MAX_LEVELS:
            break
    return {"desk": desk, "ts": ts, "bias": bias, "conviction": round(conv, 2), "key_levels": levels,
            "changed": _s(reply.get("changed"), 160), "warnings": warnings[:MAX_WARNINGS + 2],
            "note": _s(reply.get("note"), 200), "facts": dict(facts), "valid": True}  # fmt: skip
