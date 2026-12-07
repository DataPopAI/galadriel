"""The strategy registry loader (BUILD_PLAN 9.1; Strategies §5.0, Execution §3.A.1b).

Two files define every tradeable hypothesis: ``spec/strategy_registry.yaml`` (25 entries, 7
exclusions, 2 baselines) and the six book setups in ``spec/orderflow_knowledge.yaml`` (four in
``setups``, two in ``liquidity_setups``). Together they are **31 trials** (29 before day_extreme_breakout and
flow_surge_momentum, 2026-12-07) for Benjamini-Hochberg and the expected-maximum-Sharpe deflation — always the
full count (Strategies §5.0.1).

Startup halts (``RegistryError``) on any broken declaration rather than defaulting:

* ``assert_auction_relation_declared()`` — every entry and setup declares WITH / AGAINST /
  PER_TRADE / NOT_AN_ENTRY. The old silent WITH default hid every reversal strategy (§3.A.1b).
* an entry-capable strategy with a time stop under ``MIN_TIME_STOP_MIN`` or a target under
  ``MIN_TARGET_PTS`` is a scalp and is refused at registration (Strategies §5.1.1, test 23e).
* duplicate ids, unknown tiers, an entry-capable strategy missing its entry rule, falsification
  or sample target (the pre-registration contract).

Each entry carries a content hash over the fields that define it (rule, params, falsification,
translation). The no-silent-revision rule (§16.D) is enforced against the stored hash in the
trials ledger: a changed hash under an unchanged id is a new strategy, never an edit.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

__all__ = [
    "RELATIONS",
    "Entry",
    "Registry",
    "RegistryError",
    "assert_auction_relation_declared",
    "load_registry",
]

RELATIONS = ("WITH", "AGAINST", "PER_TRADE", "NOT_AN_ENTRY")
TIERS = ("IDEA", "HYPOTHESIS", "PAPER", "LIVE_PROBATION", "LIVE", "ANALYSIS_ONLY", "RETIRED")
SPEC_DIR = Path(__file__).resolve().parents[2] / "spec"
_DELTA_RE = re.compile(r"delta(?:\s+in)?\s+(0\.\d+)\s*-\s*(0\.\d+)")
_TARGET_RE = re.compile(r"max\(\s*(\d+(?:\.\d+)?)\s*,")
# The fields whose change makes a new strategy (no-silent-revision, §16.D / registry contract).
_IDENTITY_FIELDS = (
    "entry_rule",
    "entry_conditions",
    "params",
    "exit_rule",
    "options_translation",
    "regime_filter",
    "falsification",
    "claimed_edge",
    "sample_target",
    "auction_relation",
)


class RegistryError(RuntimeError):
    """A broken registration. Startup halts; nothing defaults."""


@dataclass(frozen=True)
class Entry:
    id: str
    source: str  # REGISTRY | BOOK
    family: str
    tier: str
    auction_relation: str
    params: Mapping[str, Any]
    time_stop_min: float | None
    min_target_pts: float | None
    delta_band: tuple[float, float] | None
    blocked: bool
    claimed_edge: Mapping[str, Any]
    sample_target: int | None
    content_hash: str
    raw: Mapping[str, Any] = field(repr=False)

    @property
    def entry_capable(self) -> bool:
        return self.auction_relation != "NOT_AN_ENTRY"

    def param(self, name: str) -> Any:
        """A registered parameter's value. A missing one is a registry bug, not a default."""
        p = self.params.get(name)
        if p is None:
            raise RegistryError(f"{self.id}: parameter {name} is not registered")
        return p.get("value") if isinstance(p, Mapping) else p


@dataclass(frozen=True)
class Registry:
    entries: Mapping[str, Entry]
    exclusions: Sequence[Mapping[str, Any]]
    book_exclusions: Sequence[Mapping[str, Any]]
    baselines: Sequence[Mapping[str, Any]]
    n_trials: int
    registry_hash: str

    def entry_capable(self) -> list[Entry]:
        return [e for e in self.entries.values() if e.entry_capable]

    def get(self, sid: str) -> Entry:
        return self.entries[sid]


def _hash(obj: Mapping[str, Any]) -> str:
    body = {k: obj.get(k) for k in _IDENTITY_FIELDS if k in obj}
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _delta_band(e: Mapping[str, Any]) -> tuple[float, float] | None:
    tr = e.get("options_translation") or {}
    band = tr.get("delta_band")
    if isinstance(band, Sequence) and len(band) == 2:
        return float(band[0]), float(band[1])
    m = _DELTA_RE.search(str(tr.get("strike") or ""))
    return (float(m.group(1)), float(m.group(2))) if m else None


def _min_target(tr: Mapping[str, Any]) -> float | None:
    if tr.get("min_target_pts") is not None:
        return float(tr["min_target_pts"])
    m = _TARGET_RE.search(str(tr.get("target_rule") or ""))  # book setups: "max(15, 1.5 * stop_distance)"
    return float(m.group(1)) if m else None


def _entry(e: Mapping[str, Any], source: str) -> Entry:
    tr = e.get("options_translation") or {}
    ts = tr.get("time_stop_min")
    tier = str(e.get("tier") or ("HYPOTHESIS" if source == "BOOK" else ""))
    return Entry(
        id=str(e["id"]),
        source=source,
        family=str(e.get("family") or ("book_setup" if source == "BOOK" else "")),
        tier=tier,
        auction_relation=str(e.get("auction_relation") or ""),
        params=dict(e.get("params") or {}),
        time_stop_min=None if ts is None else float(ts),
        min_target_pts=_min_target(tr),
        delta_band=_delta_band(e),
        blocked=bool(e.get("blocked", False)),
        claimed_edge=dict(e.get("claimed_edge") or {}),
        sample_target=None if e.get("sample_target") is None else int(e["sample_target"]),
        content_hash=_hash(e),
        raw=e,
    )


def assert_auction_relation_declared(entries: Sequence[Entry]) -> None:
    """Execution §3.A.1b: an undeclared or unknown relation halts startup."""
    bad = [f"{e.id}={e.auction_relation or '<missing>'}" for e in entries if e.auction_relation not in RELATIONS]
    if bad:
        raise RegistryError(f"auction_relation undeclared or unknown: {', '.join(bad)}")


def _validate(entries: Sequence[Entry], min_time_stop: float, min_target: float) -> None:
    ids = [e.id for e in entries]
    dup = sorted({i for i in ids if ids.count(i) > 1})
    if dup:
        raise RegistryError(f"duplicate strategy ids: {dup}")
    assert_auction_relation_declared(entries)
    for e in entries:
        if e.tier not in TIERS:
            raise RegistryError(f"{e.id}: unknown tier {e.tier!r}")
        if not e.entry_capable:
            continue
        rule = e.raw.get("entry_rule") or e.raw.get("entry_conditions")
        if not rule:
            raise RegistryError(f"{e.id}: entry-capable strategy without an entry rule")
        if e.source == "REGISTRY" and (not e.raw.get("falsification") or e.sample_target is None):
            raise RegistryError(f"{e.id}: pre-registration incomplete (falsification and sample_target required)")
        # Anti-scalping floors at design time (Strategies §5.1.1, test 23e): refused before any trial.
        if e.time_stop_min is None or e.time_stop_min < min_time_stop:
            raise RegistryError(f"{e.id}: time_stop_min {e.time_stop_min} below MIN_TIME_STOP_MIN {min_time_stop}")
        if e.min_target_pts is None or e.min_target_pts < min_target:
            raise RegistryError(f"{e.id}: min_target_pts {e.min_target_pts} below MIN_TARGET_PTS {min_target}")
        if e.delta_band is None:
            raise RegistryError(f"{e.id}: no delta band in options_translation")


def load_registry(
    min_time_stop_min: float,
    min_target_pts: float,
    registry_path: Path | None = None,
    knowledge_path: Path | None = None,
) -> Registry:
    """Load and validate both files. Raises ``RegistryError`` on any broken registration."""
    rp = registry_path or SPEC_DIR / "strategy_registry.yaml"
    kp = knowledge_path or SPEC_DIR / "orderflow_knowledge.yaml"
    rtext, ktext = rp.read_text(), kp.read_text()
    reg, kb = yaml.safe_load(rtext), yaml.safe_load(ktext)
    entries = [_entry(e, "REGISTRY") for e in reg.get("strategies") or []]
    book = [_entry(e, "BOOK") for e in (kb.get("setups") or []) + (kb.get("liquidity_setups") or [])]
    allx = entries + book
    _validate(allx, min_time_stop_min, min_target_pts)
    n_trials = len(allx)
    declared = (reg.get("expected_survival") or {}).get("total_trials")
    if declared is not None and int(declared) != n_trials:
        raise RegistryError(f"trial count: file declares {declared}, entries + book setups = {n_trials}")
    h = hashlib.sha256(rtext.encode() + b"\0" + ktext.encode()).hexdigest()[:16]
    return Registry(
        entries={e.id: e for e in allx},
        exclusions=list(reg.get("exclusions") or []),
        book_exclusions=list(kb.get("exclusions") or []),
        baselines=list(reg.get("baselines") or []),
        n_trials=n_trials,
        registry_hash=h,
    )
