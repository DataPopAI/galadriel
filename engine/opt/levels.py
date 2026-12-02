"""Levels: OI walls, strength, lifecycle, break confirmation and the published set (Options §4.2, §4.8–4.10).

The published set is the single source of truth for every level drawn anywhere (§4.10): the Orderbook
Desk renders it and computes none of its own. Levels are **prices**, never distances (§2.3A.1a).
``role`` always travels with ``buildup`` and the writers' state, so a resistance being bought rather
than written stays visible as the contradiction it is (§4.2.4).

Confluence counts **distinct families** (§4.8): ``OI_WALL`` (OI and writer walls), ``GEX_WALL`` (only
once the gamma convention is validated), ``PROFILE``, ``MAGNET``, ``FOOTPRINT``, ``IV_WALL`` (persistent
static walls only). ``EM_BAND`` and ``MAX_PAIN`` never count. While gamma is unvalidated ``v3 = 0`` and
its weight is redistributed proportionally (test 21).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from engine.core import norm_by_max, percentile_rank

__all__ = [
    "ExternalLevel",
    "LevelTracker",
    "StrikeInfo",
    "Zone",
    "confluence",
    "level_candidates",
    "proximity",
    "publish",
    "strength_weights",
]

FAMILIES = ("OI_WALL", "GEX_WALL", "PROFILE", "MAGNET", "FOOTPRINT", "IV_WALL")


@dataclass(frozen=True, slots=True)
class StrikeInfo:
    """Per strike, one side (CE for resistance candidates above, PE for support below)."""

    strike: float
    kind: str
    oi: float
    d_oi_window: float | None
    volume: float
    buildup: str
    writer_state: str | None  # WRITERS_SQUEEZED | WRITERS_COMFORTABLE | NORMAL | None
    gex_abs: float | None


@dataclass(frozen=True, slots=True)
class ExternalLevel:
    price: float
    family: str  # PROFILE | MAGNET | FOOTPRINT | IV_WALL | GEX_WALL
    source: str  # e.g. ORDERBOOK_VAH_25488, SELL_MAGNET_25495


def proximity(k: float, ref: float, decay_pts: float) -> float:
    return math.exp(-abs(k - ref) / decay_pts)


def confluence(families: set[str], cap: int) -> float:
    return min(max(len(families) - 1, 0), cap) / cap


def strength_weights(w: Mapping[str, float], gamma_validated: bool) -> dict[str, float]:
    """``v3 = 0`` until the convention is validated, its weight spread proportionally over the rest."""
    if gamma_validated:
        return dict(w)
    rest = {k: v for k, v in w.items() if k != "v3"}
    tot = sum(rest.values())
    out = {k: v / tot for k, v in rest.items()}
    out["v3"] = 0.0
    return out


@dataclass
class Candidate:
    strike: float
    role: str  # RESISTANCE | SUPPORT
    info: StrikeInfo
    concentration: float
    rank_score: float | None
    quality: str | None  # CHURN | STALE_OI | None
    credibility: str  # CREDIBLE | BREAKOUT_TARGET | WEAKENING | UNCONFIRMED
    weakening: bool
    families: set[str] = field(default_factory=set)
    sources: list[str] = field(default_factory=list)
    strength: float | None = None


def level_candidates(  # noqa: PLR0917
    calls: Sequence[StrikeInfo],
    puts: Sequence[StrikeInfo],
    ref: float,
    top_n: int,
    conc_min: float,
    churn_ratio: float,
    oi_sig: float,
    stale_pct: Mapping[str, float],
) -> list[Candidate]:
    """§4.2: resistance above by call OI, support below by put OI; background (< OI_CONCENTRATION_MIN) is
    never a level; top ``LEVEL_TOP_N`` per side ranked by ``0.45·oi + 0.40·ΔOI_window + 0.15·volume``."""
    out: list[Candidate] = []
    all_vol = [x.volume for x in (*calls, *puts)]
    all_oi = [x.oi for x in (*calls, *puts)]
    for side, rows, role in (("CE", calls, "RESISTANCE"), ("PE", puts, "SUPPORT")):
        tot = sum(x.oi for x in rows) or 0.0
        cands = [x for x in rows if (x.strike > ref if side == "CE" else x.strike < ref)]
        if tot <= 0 or not cands:
            continue
        ois = [x.oi for x in cands]
        dois = [max(x.d_oi_window or 0.0, 0.0) for x in cands]
        vols = [x.volume for x in cands]
        scored = []
        for x in cands:
            n_oi, n_d, n_v = (
                norm_by_max(x.oi, ois),
                norm_by_max(max(x.d_oi_window or 0.0, 0.0), dois),
                norm_by_max(x.volume, vols),
            )
            rank = None if n_oi is None else 0.45 * n_oi + 0.40 * (n_d or 0.0) + 0.15 * (n_v or 0.0)
            weakening = x.d_oi_window is not None and x.d_oi_window < -oi_sig * x.oi
            if weakening and rank is not None:
                rank *= 0.5  # a wall being exited is down-ranked (§4.2.3)
            scored.append((rank or 0.0, x, weakening))
        scored.sort(key=lambda t: -t[0])
        for rank, x, weakening in scored:
            conc = x.oi / tot
            if conc < conc_min:
                continue
            turnover = x.volume / x.oi if x.oi else None
            flat = x.d_oi_window is not None and abs(x.d_oi_window) < oi_sig * x.oi
            vp, op = percentile_rank(x.volume, all_vol, 4), percentile_rank(x.oi, all_oi, 4)
            quality = (
                "CHURN" if turnover is not None and turnover > churn_ratio and flat
                else "STALE_OI" if vp is not None and op is not None
                and vp < stale_pct["volume"] and op > stale_pct["oi"]
                else None
            )  # fmt: skip
            writing = "CALL_WRITING" if side == "CE" else "PUT_WRITING"
            buying = "CALL_LONG_BUILDUP" if side == "CE" else "PUT_LONG_BUILDUP"
            cred = (
                "WEAKENING" if x.writer_state == "WRITERS_SQUEEZED" or weakening
                else "CREDIBLE" if x.buildup == writing or x.writer_state == "WRITERS_COMFORTABLE"
                else "BREAKOUT_TARGET" if x.buildup == buying
                else "UNCONFIRMED"
            )  # fmt: skip
            c = Candidate(x.strike, role, x, conc, rank, quality, cred, weakening)
            c.families.add("OI_WALL")
            c.sources.append(f"{'CALL' if side == 'CE' else 'PUT'}_OI_WALL_{x.strike:g}")
            out.append(c)
            if sum(1 for o in out if o.role == role) >= top_n:
                break
    return out


@dataclass
class Zone:
    zone_low: float
    zone_high: float
    role: str
    state: str
    strength: float
    klass: str  # MAJOR | MINOR
    sources: list[str]
    families: list[str]
    oi: float | None
    oi_change_pct: float | None
    buildup: str | None
    writer_state: str | None
    credibility: str | None
    flipped: bool = False

    def as_dict(self) -> dict[str, object]:
        return {
            "zone_low": self.zone_low, "zone_high": self.zone_high, "role": self.role, "state": self.state,
            "strength": self.strength, "class": self.klass, "sources": self.sources, "families": self.families,
            "oi": self.oi, "oi_change_pct": self.oi_change_pct, "buildup": self.buildup,
            "writer_state": self.writer_state, "credibility": self.credibility,
            **({"role_note": "FLIPPED"} if self.flipped else {}),
        }  # fmt: skip


def publish(  # noqa: PLR0917
    cands: Sequence[Candidate],
    externals: Sequence[ExternalLevel],
    ref: float,
    w: Mapping[str, float],
    gamma_validated: bool,
    decay_pts: float,
    cap: int,
    merge_pts: float,
    min_strength: float,
    major: float,
    max_published: int,
    states: Mapping[tuple[float, str], str],
    flipped: Sequence[tuple[float, str]] = (),
) -> tuple[list[Zone], list[Zone]]:
    """Score, merge within ``LEVEL_MERGE_PTS`` and publish ≤ ``MAX_PUBLISHED_LEVELS`` (half each side).
    Returns (published, all_scored) — the rest stays in the feature snapshot, never displayed."""
    ww = strength_weights(w, gamma_validated)
    for c in cands:
        for e in externals:
            if e.family == "GEX_WALL" and not gamma_validated:
                continue
            if abs(e.price - c.strike) <= merge_pts:
                c.families.add(e.family)
                c.sources.append(e.source)
    oi_all = [c.info.oi for c in cands]
    d_all = [max(c.info.d_oi_window or 0.0, 0.0) for c in cands]
    g_all = [c.info.gex_abs or 0.0 for c in cands]
    for c in cands:
        terms = {
            "v1": norm_by_max(c.info.oi, oi_all) or 0.0,
            "v2": norm_by_max(max(c.info.d_oi_window or 0.0, 0.0), d_all) or 0.0,
            "v3": (norm_by_max(c.info.gex_abs or 0.0, g_all) or 0.0) if gamma_validated else 0.0,
            "v4": proximity(c.strike, ref, decay_pts),
            "v5": confluence(c.families, cap),
        }
        c.strength = sum(ww[k] * v for k, v in terms.items())
    # merge candidates (and external-only levels, which carry no strike strength) into zones
    items: list[tuple[float, str, Candidate | ExternalLevel]] = [(c.strike, c.role, c) for c in cands]
    for e in externals:
        if e.family == "GEX_WALL" and not gamma_validated:
            continue
        items.append((e.price, "RESISTANCE" if e.price > ref else "SUPPORT", e))  # widens the zone it joins
    items.sort(key=lambda t: t[0])
    zones: list[Zone] = []
    group: list[tuple[float, str, Candidate | ExternalLevel]] = []

    def flush() -> None:
        if not group:
            return
        cs = [x for _, _, x in group if isinstance(x, Candidate)]
        es = [x for _, _, x in group if isinstance(x, ExternalLevel)]
        lo, hi = min(p for p, _, _ in group), max(p for p, _, _ in group)
        fam = sorted({f for c in cs for f in c.families} | {e.family for e in es})
        srcs = sorted({s for c in cs for s in c.sources} | {e.source for e in es})
        oi: float | None
        pct: float | None
        buildup: str | None
        wst: str | None
        cred: str | None
        if cs:
            best = max(cs, key=lambda c: c.strength or 0.0)
            # merged families raise confluence for the zone as a whole (§4.10: priced into strength once)
            st = (
                (best.strength or 0.0)
                - ww["v5"] * confluence(best.families, cap)
                + ww["v5"] * confluence(set(fam), cap)
            )
            role, info = best.role, best.info
            oi, pct = info.oi, (None if info.d_oi_window is None or not info.oi else info.d_oi_window / info.oi)
            buildup, wst, cred = info.buildup, info.writer_state, best.credibility
            state = states.get((best.strike, role), "FORMING")
        else:
            st = ww["v4"] * proximity((lo + hi) / 2, ref, decay_pts) + ww["v5"] * confluence(set(fam), cap)
            role = group[0][1]
            oi, pct, buildup, wst, cred = None, None, None, None, None
            state = "FORMING"
        zones.append(
            Zone(
                lo,
                hi,
                role,
                state,
                st,
                "MAJOR" if st >= major else "MINOR",
                srcs,
                fam,
                oi,
                pct,
                buildup,
                wst,
                cred,
                any(abs(f[0] - lo) <= merge_pts and f[1] == role for f in flipped),
            )
        )
        group.clear()

    for it in items:
        if group and it[0] - group[-1][0] > merge_pts:
            flush()
        group.append(it)
    flush()
    eligible = [z for z in zones if z.strength >= min_strength]
    per_side = max_published // 2
    pub: list[Zone] = []
    for role in ("RESISTANCE", "SUPPORT"):
        side = sorted((z for z in eligible if z.role == role), key=lambda z: abs((z.zone_low + z.zone_high) / 2 - ref))
        pub += side[:per_side]
    return pub, zones


@dataclass
class _Track:
    role: str
    state: str = "FORMING"
    tests: int = 0
    near: bool = False
    beyond_since: float | None = None
    oi_at_pressure: float | None = None
    oi_hist: list[tuple[float, float]] = field(default_factory=list)
    flipped_at: float | None = None


@dataclass
class LevelTracker:
    """§4.9 lifecycle per (strike, role): FORMING → TESTED → HOLDING → WEAKENING → BROKEN, and
    PIERCED_NOT_BROKEN when price is through but the defending OI holds or rises (test 18). A broken level
    flips role for ``FLIP_MEMORY_MIN`` (test 19)."""

    test_pts: float
    confirm_pts: float
    hold_sec: float
    unwind_frac: float
    window_sec: float
    oi_sig: float
    flip_sec: float
    t: dict[tuple[float, str], _Track] = field(default_factory=dict)

    def update(self, strike: float, role: str, price: float, oi: float | None, now: float) -> str:
        tr = self.t.setdefault((strike, role), _Track(role))
        if oi is not None:
            tr.oi_hist.append((now, oi))
            tr.oi_hist = [(t, v) for t, v in tr.oi_hist if now - t <= self.window_sec]
        if tr.state == "BROKEN":
            return tr.state
        up = role == "RESISTANCE"
        dist = (strike - price) if up else (price - strike)  # > 0: price still on the level's defended side
        beyond = -dist  # how far price is through the level
        if beyond >= self.confirm_pts:
            if tr.beyond_since is None:
                tr.beyond_since = now
                tr.oi_at_pressure = tr.oi_hist[0][1] if tr.oi_hist else oi
            held = now - tr.beyond_since >= self.hold_sec
            base = tr.oi_at_pressure
            unwound = base is not None and oi is not None and base > 0 and (base - oi) / base >= self.unwind_frac
            if held and unwound:
                tr.state = "BROKEN"
                tr.flipped_at = now
                flip = (strike, "SUPPORT" if up else "RESISTANCE")
                self.t[flip] = _Track(flip[1], "FORMING", flipped_at=now)
            elif held:
                tr.state = "PIERCED_NOT_BROKEN"
            return tr.state
        tr.beyond_since = None
        if abs(dist) <= self.test_pts:
            tr.near = True
        elif tr.near and dist > self.test_pts:
            tr.near = False
            tr.tests += 1
        falling = len(tr.oi_hist) > 1 and tr.oi_hist[0][1] > 0 and (
            (tr.oi_hist[0][1] - tr.oi_hist[-1][1]) / tr.oi_hist[0][1] > self.oi_sig
        )  # fmt: skip
        if falling and tr.near:
            tr.state = "WEAKENING"
        elif tr.tests >= 2:
            tr.state = "HOLDING"
        elif tr.tests == 1:
            tr.state = "TESTED"
        else:
            tr.state = "FORMING"
        return tr.state

    def flipped(self, now: float) -> list[tuple[float, str]]:
        out = []
        for (k, role), tr in list(self.t.items()):
            if tr.flipped_at is not None and tr.state != "BROKEN":
                if now - tr.flipped_at <= self.flip_sec:
                    out.append((k, role))
                else:
                    del self.t[(k, role)]
        return out

    def states(self) -> dict[tuple[float, str], str]:
        return {k: v.state for k, v in self.t.items()}
