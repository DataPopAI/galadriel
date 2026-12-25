"""The S/R battle engine: who controls each support / resistance level, and BUY / SELL setups there (owner 2026-12-17
23:46, "Institutional-style support/resistance buy-sell signal engine").

DISPLAY ONLY. It places no order, sizes nothing, never calls the Risk or Execution desks and changes no existing
calculation: it READS the touch analysis (engine/ind/touch_analysis.py: the touches, their candles, footprint, options
and futures readings), the level map, the 1-minute bars, the Orderbook Desk snapshot (imbalance I1–I50, OFI,
absorption events, stacked imbalances), the option chain, today's profile, the session VWAP and market structure
(engine/ind/smc.py), and derives new measurements beside them.

Only the level map's six DRAWN levels (≤ 3 supports, ≤ 3 resistances) are analysed and listed (owner 2026-12-18 00:41);
the map's other active levels serve only as the pool a level's quality percentile is ranked against.

Three outputs, kept apart (a buyer-won touch is not a BUY):

1. TOUCH VERDICT — who won one completed 5-minute touching candle: BUYERS / SELLERS / INCONCLUSIVE.
2. LEVEL DOMINANCE — who has controlled the level across all its touches (recency-weighted): BUYERS / SELLERS / MIXED.
3. SIGNAL — a BUY / SELL setup that passed every gate, with entry, invalidation, target and quality; otherwise the
   decision says why not (NO TRADE — INSUFFICIENT CONFIRMATION, LEVEL UNDER TEST — WAIT, BREAKOUT / BREAKDOWN
   UNCONFIRMED, …).

TOUCH SCORING. Eight evidence groups, each a signed reading e ∈ [−1, +1] (+ = buyers) with a reliability r ∈ [0, 1]
(0 = its data was missing: missing data is never evidence) and a weight w:

    price action & rejection 0.20 · delta & CVD 0.18 · executed flow & absorption 0.15 · volume & profile 0.08
    footprint & clusters 0.12 · depth & liquidity 0.07 · options positioning 0.12 · market context 0.08

Buyer score = 100 · Σ w·r·max(e, 0) / Σ w·r, seller score likewise with max(−e, 0); D = buyer − seller. The weights
are priors (no outcome data exists yet to fit them); they are published with every result, and overlapping evidence
is discounted by MEASURED correlation: CVD's share inside the delta group by (1 − |ρ(5m delta, 3-bar CVD)|), and the
footprint group by (1 − ½·max(0, ρ(delta z, in-band aggression))) over today's candles / touches (ρ = 0.7 assumed,
and said so, until 8 samples exist).

Inputs added 2026-12-18 01:01 (owner: "build the remaining open factors"):
* executed flow: large executed size in the band (rows whose executed lots are in the session's top decile) at the
  ask vs the bid;
* depth & liquidity: icebergs (iceberg_score), cancelled / pulled orders, big resting orders per side in the band,
  and liquidity sweeps (the Orderbook Desk's trap zones) during the candle;
* options: net GEX at the wall convention (long gamma favours the defender), PCR change and 25-delta risk-reversal
  change over the candle (the Options Desk's first and last publish in it), with the gamma flip shown;
* context votes: 5-minute structure, VWAP side, the agents' trend regime (agents/trend.py), day type
  (agents/daytype.py), the noise area (agents/noise_area.py, NOISE mode), Wilder ADX(14) / DI on 1-minute bars,
  the efficiency ratio, and the Lee–Mykland jump statistic (a jump makes gate 5 stricter).
Grading: each decisive verdict is checked three candles later (RIGHT / WRONG / FLAT by 0.25 ATR5), each signal's
outcome is kept in R multiples, and earlier sessions' grading comes from galadriel.sr_battle_*.

Effort versus result is read explicitly (aggression is not victory): an aggressive delta (|z| ≥ 0.8) that moved price
less than 0.1 ATR5 its way is ABSORPTION and scores for the other side; one that moved it ≥ 0.3 ATR5 is EFFECTIVE.
Pending depth (imbalance, OFI) is the lowest-weighted group and can never decide a verdict on its own.

Verdict: BUYERS when D ≥ the separation threshold AND at least two reliable groups (r ≥ 0.5) read ≥ +0.2 AND no single
group supplies more than 60 % of the buyer score; SELLERS mirrored; else INCONCLUSIVE. The separation threshold is
data-driven: the 60th percentile of |D| over today's touches (floor 15; 20 until 10 touches exist). Coverage
Σw·r / Σw below 0.5 is INCONCLUSIVE (insufficient data).

LEVEL DOMINANCE: recency-weighted means of the touches' buyer and seller scores (each older touch × 0.75), BUYERS /
SELLERS when they differ by ≥ 10 with at least two decisive touches, else MIXED; ``shift`` says when the latest two
decisive touches went against the cumulative side.

BREAKOUT / FAKEOUT on closed 5-minute candles against the level's band [low, high]. ATR5 = the fund's Wilder ATR(14)
on closed 5-minute candles (before 14 exist: their median true range, an early range scale, not called the ATR):
* a close beyond the band = an ATTEMPT (BREAKOUT up / BREAKDOWN down); CONFIRMED when a second close beyond comes within
  the next 3 candles with no close back on the other side of the level price; FAILED when a close returns to the other
  side of the level price within 3 candles; UNCONFIRMED while neither has happened;
* SWEEP: a wick ≥ 0.25 ATR5 beyond the band that closes back across the level price in the same candle with the close
  in the reversing third (CLV ≥ 0.67 / ≤ 0.33) — a liquidity grab, and a reversal only with that response;
* FLIP: a confirmed break makes the level's battle role the opposite one (its id and history are kept).

REJECTIONS ARE BACK ON (owner 2026-12-20 23:48: "a system that can catch all types of moves"; they were off from
2026-12-18 07:27, BREAKOUT_ONLY). A support-rejection BUY (A) / resistance-rejection SELL (B) needs (gate 11) a HELD
REJECTION with the breakout's own limits, not loosened — the touching candle leaves a wick ≥ 40 % of its range into the
band and closes on the defended side; summed delta z of the touch and confirmation candles ≥ 0.5 the defender's way;
RVol ≥ 1.1 (touch or confirmation candle vs the same 5-minute slots of the stored sessions); no order-book trap
against the defender — and (gate 12) the candle AFTER the touch closing beyond the band the defender's way with delta
≥ +5 % of its volume; the entry is that close. Gates 1–8 as for every family.
A breakout-retest signal needs (gate 11) a CLEAN confirmed break — a close
≥ 0.3 ATR5 beyond the band, aggressive delta with it (z ≥ 0.5 over the attempt and confirmation candles), volume
≥ the recent median, a confirmation candle without a ≥ 50 % wick back, no CVD divergence — nothing undoing it before
the retest (an opposite attempt, a sweep, a failed break), no liquidity sweep trapping the breakout side on the
retest, and (gate 12) the candle AFTER the retest closing beyond the band; the entry is that candle's close.

SETUPS (four families): A support-rejection BUY, B resistance-rejection SELL, C breakout-retest BUY (a retest from
above of a level after a confirmed breakout, no failed breakout since), D breakdown-retest SELL. Each finalised touch
is checked once; gates, all of which must pass:
1 location (the touch is at the level, the right side for the family) · 2 valid level (not retired, quality ≥ 40) ·
3 evidence (the verdict is the family's side, ≥ 2 groups and ≥ 1 EXECUTED group — delta, executed flow, footprint —
agree, no single group dominant) · 4 consistency (against the cumulative dominance only with D ≥ threshold + 10) ·
5 context (countertrend to 5-minute structure and VWAP needs D ≥ threshold + 10 and level quality ≥ 60) · 6 data
(delta and ATR known; the touch decided live, not in a catch-up after a restart) · 7 risk / reward (entry = the close;
invalidation 0.25 ATR5 beyond the band and the candle's extreme; target = the nearest VALID (quality ≥ 40) opposing
level ≥ 0.5 ATR5 away;
reward / risk ≥ 1.5; the favourable option's modeled gain at target ≥ 2 × its round-trip cost, existing cost model)
· 8 deduplication (one signal per setup; none while one is active at the level in the same direction) · 9 risk
controls: a signal is display-only and is never routed to the Risk Desk or Execution (paper trading is stopped).
Lifecycle: SETUP DETECTED / WAITING FOR CONFIRMATION (live candle) → BUY / SELL CONFIRMED (candle close) → SIGNAL
INVALIDATED (a 5-minute close beyond the invalidation) or SETUP EXPIRED (target reached, or 6 candles).

Finalised verdicts and signals are written per day to ``sr_battle_<date>.json`` beside live_view.json and reloaded on
restart, so a restart reproduces them instead of recomputing them without the order book samples it no longer has.
"""

from __future__ import annotations

import datetime as dt
import itertools
import json
import logging
import math
import os
import statistics
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from engine.ind.auction_marks import auction_refs, extremes
from engine.ind.buildup import BuildUp
from engine.ind.extras import jump_flag, jump_stat, lm_window
from engine.ind.smc import smc_state
from engine.ind.touch_analysis import IST, _clip, _f, _ist, bars_5m
from engine.opt.adx import WilderAdx
from engine.opt.atr import WilderAtr, true_range
from engine.opt.economics import CostSchedule, per_lot

__all__ = ["GROUP_W", "SrBattle"]

log = logging.getLogger(__name__)

GROUP_W = {"price_action": 0.20, "delta_cvd": 0.18, "executed_flow": 0.15, "volume_profile": 0.08,
           "footprint": 0.12, "depth": 0.07, "options": 0.12, "context": 0.08}  # fmt: skip
EXECUTED = ("delta_cvd", "executed_flow", "footprint")
GROUP_NAMES = {"price_action": "Price action & rejection", "delta_cvd": "Delta & CVD",
               "executed_flow": "Executed flow & absorption", "volume_profile": "Volume & profile",
               "footprint": "Footprint & clusters", "depth": "Depth & liquidity (pending)",
               "options": "Options positioning", "context": "Market context"}  # fmt: skip
DOM_DECAY = 0.75
RHO_ASSUMED = 0.7
RR_MIN = 1.1  # owner 2026-12-21 00:08: reward-to-risk ≥ 1.1 for every signal / paper trade (was 1.5)
COST_MULT = 2.0
# owner 2026-12-18 11:32: a signal is tracked until the target, the stop, an exit warning, or the 15:15 IST close of
# the day's tracking — no longer a fixed 6 candles (30 minutes)
TRACK_UNTIL = dt.time(15, 15)
# 1-minute exit check (owner 2026-12-18 12:27): a 1-minute close back through the broken level (its price, not just
# the band's edge) with strong opposite flow is a STRIKE; the trade closes only if the NEXT 1-minute candle also closes
# through the level. If that next candle closes back on the trade's side, the strike is withdrawn as a retracement.
EXIT1_DELTA_SHARE = 0.20  # the strike candle's delta ≥ 20 % of its volume against the trade
EXIT1_REL_VOLUME = 1.0  # and its volume ≥ the median of the 10 minutes before
# 1-minute exit PRESSURE (owner 2026-12-18 12:49 / 12:52): order flow and options evidence on each closed 1-minute
# candle, + = pressure against the trade. High pressure on a close beyond the entry exits at once; low pressure
# (absorption, bids refilling) lets a dip through the level stand. Weights and thresholds are priors.
PRESSURE_W = {"flow": 0.25, "cvd": 0.15, "footprint": 0.15, "big_prints": 0.10, "book": 0.15, "options": 0.10,
              "structure": 0.10}  # fmt: skip
PRESSURE_EXIT = 0.6  # a 1-minute close beyond the entry with pressure ≥ 0.6 exits immediately
PRESSURE_HOLD = 0.2  # a 1-minute strike through the level with pressure ≤ 0.2 is an absorbed dip: no strike
PRESSURE_MIN_PARTS = 3
PRESSURE_ENTRY_MAX = 0.0  # a fast / 1-minute pullback entry needs pressure ≤ 0 (in the trade's favour) on its minute
PRESSURE_WARN = 0.4  # 2 consecutive minutes ≥ 0.4 while the trade is in profit: "pressure building" warning
QUALITY_MIN = 40.0
SETUP_MIN = 55.0
DELTA_BAND = (0.45, 0.65)
# owner 2026-12-18 07:27: signals ONLY on confirmed breakouts — never on fake breakouts or traps. The rejection
# families (A, B) stay analysed and shown in the popover but never issue a signal.
BREAKOUT_ONLY = False  # owner 2026-12-20 23:48: rejection setups A / B signal again (gate 11: held rejection)
REJ_MIN_WICK = 0.4  # the touching candle's wick into the band, share of its range
TRAP_MIN_DISPLACEMENT_ATR = 0.3
BREAK_DISP_TIERS = {
    "NORMAL": 0.30,
    "STRONG": 0.20,
    "VERY_STRONG": 0.15,
}  # see _trap_check  # the breakout must CLOSE at least this far beyond the band (attempt or confirmation)
# aggressive flow with the break: z of the SUMMED delta of n candles = Σdelta / (σ·√n), σ = the robust delta scale
# of the 24 candles before (owner 2026-12-21 00:08 asked whether it was mathematically right: the sum of n candles has a
# spread √n times one candle's, so the old Σdelta / σ overstated z by √n). 0.35 on the corrected z is the same bar the
# old 0.5 set for the usual two candles (0.5 / √2 ≈ 0.35), so nothing is loosened or tightened for two candles
TRAP_MIN_DELTA_Z = 0.35
TRAP_MIN_REL_VOLUME = 1.0  # fallback (no history): participation at least the recent median on the breakout candles
# owner 2026-12-18 08:48: time-of-day relative volume — the breakout and confirmation candles' volume over the mean
# volume of the same 5-minute slots in the stored sessions (the intraday median under-reads breaks after the open and
# over-reads midday ones); owner 2026-12-18 11:07: 1.1 (was 1.2) — above what is usual for that time of day
TRAP_MIN_RVOL = 1.1
# gate 9 (owner 2026-12-19 23:13): signals are paper-traded through the Risk Desk; never a real order
GATE9_WHY = "paper trading only, through the Risk Desk and the PaperBroker (agents/sr_paper.py); no real orders"
CONF_MIN_DELTA_SHARE = 0.05  # the confirmation candle's delta the break's way, ≥ 5 % of its volume
# exit warnings after a signal (owner 2026-12-18 08:43): display only, never an order
WARN_STRONG_DELTA_SHARE = 0.15  # a 5-minute candle with delta ≥ 15 % of its volume against the trade
WARN_GIVEBACK = 0.5  # gives back ≥ half of the best open gain
WARN_NEAR_TARGET_ATR = 0.25
TRAP_MAX_WICK = 0.5  # a confirmation candle with a ≥ 50 % wick back toward the level is a rejection, not acceptance
# owner 2026-12-18 07:43: a clean breakout that runs without a 5-minute retest — enter on the 1-minute pullback.
# The impulse runs from the level band's far edge to the extreme since the break; a pullback that retraces into the
# 38.2–61.8 % zone (the "half-back" area traders defend), never closes back inside the band, and is then resumed by a
# 1-minute close beyond the high (low) of the bar that made the pullback's extreme, with delta the breakout's way,
# is the entry. Shallower than 38.2 % is chasing (no pullback yet), deeper than 61.8 % is a failing break.
PB_MIN, PB_MAX = 0.382, 0.618
# fast entry (owner 2026-12-18 11:40): enter at the close of the breakout candle itself when that one candle already
# shows a clean break — stricter than the two-candle test because it stands alone — else at the confirmation
# candle's close when the confirmed break is clean. Never on a forming candle (it could repaint).
# early 1-minute entry after a sound breakout candle — families M / N (owner 2026-12-21 00:59)
EARLY_MIN_DELTA_Z = 0.5  # the breakout candle's own delta z (one candle: Σ/(σ·√1)) the break's way
EARLY_WINDOW_MIN = 5  # the five 1-minute bars after the breakout candle, until the next 5-minute close
EARLY_MAX_CHASE_ATR = 0.25  # a directional 1-minute entry no more than this beyond the breakout candle's close
FAST_MIN_DISP_ATR = 0.5  # the close ≥ 0.5 ATR5 beyond the band
FAST_MIN_DELTA_Z = 1.0  # that candle's delta z ≥ 1.0 the break's way
FAST_MIN_DELTA_SHARE = 0.10  # delta ≥ 10 % of its volume the break's way
FAST_MIN_CLOSE_LOC = 0.75  # closes in the top (bottom) quarter of its range
# trapped traders / absorption at a level (owner 2026-12-19 20:03), families K (BUY) / L (SELL)
TRAP_WICK = 0.4  # the candle that pierces the band leaves a wick ≥ 40 % of its range back toward the level
TRAP_DELTA_SHARE = 0.2  # its delta ≥ 20 % of its volume — against the push (trapped) or with it (absorbed)
# owner 2026-12-21 01:30 (phase 2): every confirmation window is the same dynamic 3-candle window as rejections and
# held retests — each candle is tried in turn while price holds, flow summed over the whole run (z = Σ/(σ·√n))
TRAP_CONFIRM_WINDOW = 3  # trapped traders: a close back beyond the band's far side within 3 candles
HELD_RETEST_WINDOW = (
    3  # a held retest may confirm on any of the 3 candles after it, while each holds (owner 2026-12-19)
)
REVERSAL_WINDOW = 3  # a failed break must close through the band's other side within 3 candles of the failure
# stops (owner 2026-12-21 03:19): beyond the setup's own extreme AND the previous candle's low (high for a SELL), with
# a 0.2 ATR5 buffer (was 0.1 — about the size of ordinary tick noise, so wicks stopped out good trades)
STOP_BUFFER_ATR = 0.2
# reasons the learning engine can tune (a failed gate whose every reason contains one of these)
TUNABLE_KEYS = (
    "displacement",
    "flow",
    "delta z",
    "relative volume",
    "participation",
    "of its volume",
    "wick",
    "R:R",
    "level quality",
)
REBREAK_WINDOW = 12  # O / P: a contested break is followed for up to 12 five-minute candles (an hour)
# the resolving candle's minimum close beyond the band, by how strong the contest's evidence is (owner 2026-12-21
# 02:57): STRONG 0.15 ATR5 (flow z ≥ 2× the bar, RVol ≥ 1.5, lows rising, order book or options agreeing), MODERATE
# 0.20 (the contest passes, nothing extra), WEAK 0.30 (flow z below 1.5× the bar). Delta, RVol, wick limits unchanged.
REBREAK_DISP_TIERS = {"STRONG": 0.15, "MODERATE": 0.20, "WEAK": 0.30}
REBREAK_MIN_DISP_ATR = REBREAK_DISP_TIERS["STRONG"]
REBREAK_HOLD_ATR = 1.0  # while contested, no close more than 1 ATR5 back on the other side of the band
BREAK_MAX_AGE_CANDLES = 12  # a breakout-retest needs a break confirmed within the last hour (12 five-minute candles)
PB_WINDOW_MIN = 30  # the pullback setup lives 30 minutes after the confirmation candle closes


def _sgn(x: float) -> int:
    return 1 if x > 0 else -1 if x < 0 else 0


def _corr(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    if len(xs) < 8 or len(set(xs)) < 2 or len(set(ys)) < 2:
        return None
    try:
        return statistics.correlation(xs, ys)
    except statistics.StatisticsError:
        return None


def _pctile(xs: Sequence[float], q: float) -> float:
    s = sorted(xs)
    return s[min(len(s) - 1, max(0, round(q * (len(s) - 1))))]


# the 5-minute ATR carried on from earlier sessions (owner 2026-12-21 03:42): {"value", "close"} — set each session by
# the live view (engine/plumbing/live_view.py) from the previous sessions' candles; None: today's candles only
ATR_SEED: dict[str, Any] | None = None


def set_atr_seed(seed: Mapping[str, Any] | None) -> None:
    global ATR_SEED  # noqa: PLW0603 — one engine per process and session, like the learned overrides
    ATR_SEED = dict(seed) if seed and seed.get("value") else None


def _seeded(n: int) -> tuple[WilderAtr, float | None]:
    w = WilderAtr(n)
    if ATR_SEED and n == 14:
        w.seed(float(ATR_SEED["value"]), None if ATR_SEED.get("close") is None else float(ATR_SEED["close"]))
        return w, w._prev_close
    return w, None


def range5(b5: Sequence[Mapping[str, Any]], n: int = 14) -> float | None:
    """The 5-minute volatility unit ("ATR5" in the docs): the fund's Wilder ATR (engine/opt/atr.py) over the closed
    5-minute candles once ``n`` exist; before that (the first ~70 minutes) the median true range of at least three
    candles, published as an early range scale, never as the ATR. With ``ATR_SEED`` the series continues from the
    previous sessions, as on any charting platform, so the ATR exists from the first candle."""
    w, prev = _seeded(n)
    trs: list[float] = []
    for b in b5:
        h, lo, c = float(b["h"]), float(b["l"]), float(b["c"])
        trs.append(true_range(h, lo, prev))
        prev = c
        w.update(h, lo, c)
    if w.value is not None:
        return w.value
    return statistics.median(trs) if len(trs) >= 3 else None


def range5_series(b5: Sequence[Mapping[str, Any]], n: int = 14) -> list[float | None]:
    """``range5`` of every prefix in one pass: out[i] == range5(b5[: i + 1]). The replay after a restart called
    range5 on each prefix per level per update (quadratic); this keeps the same values at linear cost."""
    w, prev = _seeded(n)
    trs: list[float] = []
    out: list[float | None] = []
    for b in b5:
        h, lo, c = float(b["h"]), float(b["l"]), float(b["c"])
        trs.append(true_range(h, lo, prev))
        prev = c
        w.update(h, lo, c)
        out.append(w.value if w.value is not None else (statistics.median(trs) if len(trs) >= 3 else None))
    return out


# settings the learning engine may change (agents/strategy_learner.py, owner 2026-12-21 03:19): it writes
# <state>/learning/overrides.json and every SrBattle applies it when it starts (each session)
LEARNABLE = (
    "BREAK_DISP_TIERS.NORMAL",
    "BREAK_DISP_TIERS.STRONG",
    "BREAK_DISP_TIERS.VERY_STRONG",
    "REBREAK_DISP_TIERS.STRONG",
    "REBREAK_DISP_TIERS.MODERATE",
    "REBREAK_DISP_TIERS.WEAK",
    "QUALITY_MIN",
    "STOP_BUFFER_ATR",
    "TRAP_MAX_WICK",
    "TRAP_MIN_RVOL",
    "TRAP_MIN_DELTA_Z",
    "CONF_MIN_DELTA_SHARE",
    "RR_MIN",
)


def apply_overrides(path: Path | None = None) -> dict[str, float]:
    """Set this module's learnable settings from the learning engine's overrides (none, or an unreadable file: the
    defaults stand). Only LEARNABLE names are applied; returns what was applied."""
    from engine.plumbing.paths import state_dir  # noqa: PLC0415

    p = path or (state_dir() / "learning" / "overrides.json")
    try:
        params = (json.loads(p.read_text()) or {}).get("params") or {}
    except (OSError, ValueError):
        return {}
    return apply_overrides_dict(params if isinstance(params, dict) else {})


def apply_overrides_dict(params: Mapping[str, Any]) -> dict[str, float]:
    """Set the LEARNABLE settings named in ``params``; returns what was applied."""
    done: dict[str, float] = {}
    g = globals()
    for name, val in params.items():
        if name not in LEARNABLE or not isinstance(val, (int, float)):
            continue
        if "." in name:
            d, k = name.split(".", 1)
            if isinstance(g.get(d), dict) and k in g[d]:
                g[d][k] = float(val)
                done[name] = float(val)
        elif name in g:
            g[name] = float(val)
            done[name] = float(val)
    if "REBREAK_DISP_TIERS.STRONG" in done:
        g["REBREAK_MIN_DISP_ATR"] = g["REBREAK_DISP_TIERS"]["STRONG"]
    return done


def current_params() -> dict[str, float]:
    """The learnable settings as the engine uses them now."""
    g = globals()
    out: dict[str, float] = {}
    for name in LEARNABLE:
        if "." in name:
            d, k = name.split(".", 1)
            out[name] = float(g[d][k])
        else:
            out[name] = float(g[name])
    return out


class SrBattle:
    def __init__(self, path: Path | None = None, costs: CostSchedule | None = None, lot: int = 65) -> None:
        self.path, self.costs, self.lot = path, costs, lot
        self.day: dt.date | None = None
        self.records: dict[str, dict[str, Any]] = {}  # "<level id>@<5m start>" → finalised battle touch
        self.signals: dict[str, dict[str, Any]] = {}  # setup id → signal
        self.samples: dict[int, dict[str, list[float]]] = {}  # 5m start → I1…I50 / OFI samples while it formed
        self.absorb_seen: dict[int, list[dict[str, Any]]] = {}  # 5m start → absorption events during it
        self.stacked_seen: dict[int, list[dict[str, Any]]] = {}  # 5m start → stacked imbalances during it
        self.ofi_abs: list[float] = []
        # owner 2026-12-18 01:01: the open factors — per 5m candle, the book's per-row flow near price (icebergs,
        # cancels / pulled liquidity, big resting orders, executed size), liquidity sweeps, and the Options Desk's
        # GEX / gamma flip / PCR / 25-delta risk reversal at the candle's first and last publish
        self.rows_at: dict[int, dict[tuple[str, float], dict[str, float]]] = {}
        self.traps_seen: dict[int, list[dict[str, Any]]] = {}
        self.early: dict[str, dict[str, Any]] = {}  # M / N: the early 1-minute entry's status per level
        self.rebreak: dict[str, dict[str, Any]] = {}  # O / P: a contested break's resolution, per level
        self.cands: dict[str, dict[str, Any]] = {}  # every setup evaluation, for the learning engine
        self.learned = apply_overrides() if path is not None else {}  # live only; tests and replays use the code
        self._cands_loaded = False
        # the evidence layer (owner 2026-12-21 01:30, display / recording only): build-up per level, cleaned chain
        self.buildup_calc = BuildUp()
        self.buildup: dict[str, dict[str, Any]] = {}
        self.chain_clean: Any = None
        self._bu_min: str | None = None
        # the day's expected range (set by the live view): projected high / low at p80, futures (target fallback)
        self.expected: dict[str, Any] = {}
        self.desk_at: dict[int, dict[str, dict[str, float | None]]] = {}
        self.exec_sizes: list[float] = []
        self.day_ctx: dict[str, Any] = {}
        self.noise_rule: dict[str, Any] | None = None
        self.pullbacks: dict[str, dict[str, Any]] = {}  # level id → the 1-minute pullback setup being watched
        self.reversals: dict[str, dict[str, Any]] = {}
        self.trapped: dict[str, dict[str, Any]] = {}  # level id → the trapped-trader / absorption setup watched
        self.auction: dict[str, Any] = {}
        self.fast: dict[
            str, dict[str, Any]
        ] = {}  # level id → the latest fast-entry decision  # level id → the failed-break reversal setup being watched
        self.vol_slots: dict[str, float] = {}
        # "HH:MM" → order-book / option readings sampled during that minute (first, last), for the exit pressure
        self.min_samples: dict[str, dict[str, Any]] = {}  # "HH:MM" → mean 5-minute volume of the stored sessions
        self.prior_record: dict[str, Any] = {}  # earlier sessions' grading (galadriel.sr_battle_*), set at start
        self.dirty = False

    # -- persistence ------------------------------------------------------------------------------------------------
    def _load(self) -> None:
        if self.path is None or not self.path.exists():
            return
        try:
            body = json.loads(self.path.read_text())
        except (OSError, ValueError):
            return
        if body.get("day") == (self.day.isoformat() if self.day else None):
            self.records = dict(body.get("records") or {})
            self.signals = dict(body.get("signals") or {})
            self.min_samples = dict(body.get("min_samples") or {})
            for r in self.records.values():
                r["restored"] = True

    def _save(self) -> None:
        if self.path is None or not self.dirty or self.day is None:
            return
        tmp = self.path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps({"day": self.day.isoformat(), "records": self.records,
                                       "signals": self.signals, "min_samples": self.min_samples},
                                      default=str))  # fmt: skip
            os.replace(tmp, self.path)
            self.dirty = False
        except OSError:
            pass

    # -- per-publish sampling of the forming candle -----------------------------------------------------------------
    def _observe(self, st: int, ob: Mapping[str, Any], desk: Mapping[str, Any] | None = None) -> None:
        rows = self.rows_at.setdefault(st, {})
        for r in ob.get("per_row") or []:
            p, side = _f(r.get("price")), str(r.get("side") or "")
            if p is None or side not in ("BID", "ASK"):
                continue
            acc = rows.setdefault((side, p), {"n": 0, "ice": 0.0, "cancel": 0.0, "pulled": 0, "big": 0, "exec": 0.0})
            acc["n"] += 1
            acc["ice"] = max(acc["ice"], _f(r.get("iceberg_score")) or 0.0)
            acc["cancel"] += _f(r.get("cancelled_lots")) or 0.0
            acc["pulled"] += 1 if r.get("pulled_est") else 0
            acc["big"] += 1 if r.get("big_tag") else 0
            ex = _f(r.get("executed")) or 0.0
            acc["exec"] += ex
            if ex > 0:
                self.exec_sizes.append(ex)
        tseen = {(z.get("source"), z.get("low"), z.get("high"), z.get("side")) for z in self.traps_seen.get(st, [])}
        for z in ob.get("trap_zones") or []:
            key = (z.get("source"), z.get("low"), z.get("high"), z.get("side"))
            if z.get("source") == "liquidity_sweep" and key not in tseen:
                self.traps_seen.setdefault(st, []).append(dict(z))
        if desk:
            gam = desk.get("gamma") or {}
            conv = gam.get("convention")
            vals = {"net_gex": _f((gam.get("net_gex") or {}).get(conv)) if conv else None,
                    "flip": _f((gam.get("flip_level") or {}).get(conv)) if conv else None,
                    "pcr_oi": _f(desk.get("pcr_oi")), "rr25": _f((desk.get("writers") or {}).get("rr25"))}  # fmt: skip
            d0 = self.desk_at.setdefault(st, {})
            d0.setdefault("first", vals)
            d0["last"] = vals
        imb = ob.get("imbalance") or {}
        smp = self.samples.setdefault(st, {})
        for k in ("I1", "I5", "I10", "I20", "I50", "ofi_depth3"):
            v = _f(imb.get(k))
            if v is not None:
                smp.setdefault(k, []).append(v)
                if k == "ofi_depth3":
                    self.ofi_abs.append(abs(v))
        seen = {(e.get("label"), e.get("ts")) for e in self.absorb_seen.get(st, [])}
        for e in ob.get("absorption") or []:
            if (e.get("label"), e.get("ts")) not in seen:
                self.absorb_seen.setdefault(st, []).append(dict(e))
        sseen = {(s.get("name"), tuple(s.get("price_range") or [])) for s in self.stacked_seen.get(st, [])}
        for s in ob.get("signals") or []:
            if str(s.get("name", "")).startswith("STACKED") and (s.get("name"), tuple(s.get("price_range") or [])) \
                    not in sseen:  # fmt: skip
                self.stacked_seen.setdefault(st, []).append(dict(s))

    # -- the session ------------------------------------------------------------------------------------------------
    def update(  # noqa: PLR0917
        self, now: dt.datetime, finals: Sequence[Mapping[str, Any]], live: Sequence[Mapping[str, Any]],
        bars: Sequence[Mapping[str, Any]], levels: Sequence[Mapping[str, Any]], ob: Mapping[str, Any] | None,
        options: Mapping[str, Any] | None, profile: Mapping[str, Any] | None, vwap: float | None,
        naked: Sequence[Any] | None, lag_sec: float | None, pool: Sequence[Mapping[str, Any]] | None = None,
        day_ctx: Mapping[str, Any] | None = None, noise_rule: Mapping[str, Any] | None = None,
        prior_record: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:  # fmt: skip
        """finals / live: the touch analysis' finalised and forming touches; levels: every active level of the map
        (drawn or not); lag_sec: how far the live view is behind the recording (a catch-up decides no signal)."""
        if self.day != now.date():
            self.__init__(self.path, self.costs, self.lot)  # type: ignore[misc]
            self.day = now.date()
            self._load()
        b5 = bars_5m(bars)
        forming = b5[-1] if b5 and (b5[-1]["forming"] or b5[-1]["minutes"] < 5) else None
        closed = [b for b in b5 if b is not forming]
        live_now = lag_sec is not None and lag_sec <= 30
        if day_ctx is not None:
            self.day_ctx = dict(day_ctx)
            self.vol_slots = {str(k): float(x) for k, x in (day_ctx.get("vol_slots") or {}).items()}
        if noise_rule is not None:
            self.noise_rule = dict(noise_rule)
        if prior_record is not None:
            self.prior_record = dict(prior_record)
        if forming is not None and ob and live_now:
            self._observe(int(forming["start"]), ob, (options or {}).get("desk"))
        a = range5(closed)
        lv_by = {str(z["id"]): dict(z) for z in levels if z.get("id") is not None}
        for t in finals:  # a level the map no longer lists keeps its touches
            lv_by.setdefault(str(t["level_id"]), {
                "id": t["level_id"], "price": t["level"], "low": t["band"][0], "high": t["band"][1],
                "role": t["role"], "state": "UNLISTED"})  # fmt: skip
        opts = options or {}
        rows = [r for r in opts.get("rows") or [] if r.get("expiry") in (None, opts.get("expiry"))]
        if live_now and bars and bars[-1].get("forming"):
            self._sample_minute(str(bars[-1]["t"])[11:16], ob, rows, _f(bars[-1].get("c")))
        ctx = self._context(
            closed,
            a,
            vwap,
            smc_state(closed, a) if len(closed) >= 3 else {"trend": None},
            [b for b in bars if not b.get("forming")],
        )
        events = {lid: self._breaks(lv, closed, self.vol_slots) for lid, lv in lv_by.items()}
        prof = profile or {}
        # quality ranks a level against every active level of the map (``pool``), not just the six drawn
        rank_pool = list(pool) if pool else list(lv_by.values())
        quality = {lid: self._level_quality(lv, rank_pool, prof, naked or []) for lid, lv in lv_by.items()}
        # a target is the next VALID opposing level: a weak level (quality below the gate) is not an obstacle
        targets = [lv for lid, lv in lv_by.items() if float(quality[lid]["score"]) >= QUALITY_MIN]
        # finalise new touches in time order (verdict, dominance, setups)
        fin = sorted(finals, key=lambda x: (int(x["start"]), float(x["level"])))
        scale = self._delta_scale(closed)
        rho = self._rhos(closed, fin, scale)
        for t in fin:
            key = f"{t['level_id']}@{t['start']}"
            if key in self.records:
                continue
            # everything AS OF the touch's close: no later candle informs its verdict (a restart's catch-up included)
            st = int(t["start"])
            cl = [b for b in closed if int(b["start"]) <= st]
            a_t = range5(cl)
            sc_t = self._delta_scale(cl)
            rho_t = self._rhos(cl, [x for x in fin if int(x["start"]) <= st], sc_t)
            end = _ist(t["t"])
            vw_t = None if end is None else _vwap_until(bars, end + dt.timedelta(minutes=5))
            b1 = [b for b in bars if not b.get("forming") and (bt := _ist(b.get("t"))) is not None and end is not None
                  and bt < end + dt.timedelta(minutes=5)]  # fmt: skip
            ctx_t = self._context(cl, a_t, vw_t, smc_state(cl, a_t) if len(cl) >= 3 else {"trend": None}, b1)
            rec = self._evaluate(t, cl, a_t, sc_t, rho_t, ctx_t)
            rec["context"], rec["atr5"], rec["correlations"] = ctx_t, a_t, rho_t
            rec["decided_live"] = live_now
            rec["verdict"] = self._verdict(rec, self._threshold())  # fixed at the close: never repainted
            rec["threshold"] = round(self._threshold(), 1)
            self.records[key] = rec
            self.dirty = True
        thr = self._threshold()
        by_level: dict[str, list[dict[str, Any]]] = {}
        for rec in sorted(self.records.values(), key=lambda r: int(r["start"])):
            by_level.setdefault(str(rec["level_id"]), []).append(rec)
        # setups, once per finalised touch, in time order
        for rec in sorted(self.records.values(), key=lambda r: (int(r["start"]), float(r["level"]))):
            if "decision" in rec and not (rec["decision"] or {}).get("pending"):
                continue
            lid = str(rec["level_id"])
            prior = [x for x in by_level.get(lid, []) if int(x["start"]) < int(rec["start"])]
            rec["decision"] = self._decide(rec, lv_by.get(lid) or {}, prior, events.get(lid) or [], quality.get(lid),
                                           closed, rec.get("atr5") or a, float(rec.get("threshold") or thr),
                                           rec.get("context") or ctx, targets, rows)  # fmt: skip
            self.dirty = True
        self.pullbacks = {}
        for lid, lv in lv_by.items():
            if lv.get("state") == "UNLISTED":
                continue
            pb = self._pullback(lid, lv, events.get(lid) or [], bars, closed, a, ctx, targets, rows,
                                quality.get(lid), live_now)  # fmt: skip
            if pb is not None:
                self.pullbacks[lid] = pb
            fe = self._fast(
                lid, lv, events.get(lid) or [], closed, ctx, targets, rows, quality.get(lid), live_now, bars
            )
            if fe is not None:
                self.fast[lid] = fe
            ee = self._early(
                lid, lv, events.get(lid) or [], closed, ctx, targets, rows, quality.get(lid), live_now, bars
            )
            if ee is not None:
                self.early[lid] = ee
            else:
                self.early.pop(lid, None)
            rb = self._rebreak(lid, lv, events.get(lid) or [], closed, ctx, targets, rows, quality.get(lid), live_now,
                               bars)  # fmt: skip
            if rb is not None:
                self.rebreak[lid] = rb
            else:
                self.rebreak.pop(lid, None)
            rv = self._reversal(lid, lv, events.get(lid) or [], closed, ctx, targets, rows, quality.get(lid),
                                live_now)  # fmt: skip
            if rv is not None:
                self.reversals[lid] = rv
            else:
                self.reversals.pop(lid, None)
            tr = self._trapped(lid, lv, closed, ctx, targets, rows, quality.get(lid), live_now, bars)
            if tr is not None:
                self.trapped[lid] = tr
            else:
                self.trapped.pop(lid, None)
        # failed auctions (owner 2026-12-19): previous-day and opening-range extremes as pseudo-levels for the
        # reversal test; excess / poor highs and lows for display and the trapped-trader notes
        self.auction = {"extremes": extremes(bars, a)}
        refs = auction_refs(bars, _f(self.day_ctx.get("pdh")), _f(self.day_ctx.get("pdl")), a)
        fails: list[dict[str, Any]] = []
        for ref in refs:
            ev = self._breaks(ref, closed, self.vol_slots)
            fails += [{"ref": ref["id"], "label": ref["label"], "price": round(float(ref["price"]), 1),
                       "t": e["t"], "kind": e["kind"]} for e in ev if e["kind"].startswith("FAILED_")]  # fmt: skip
            ra = self._reversal(str(ref["id"]), ref, ev, closed, ctx, targets, rows,
                                {"score": QUALITY_MIN}, live_now)  # fmt: skip
            if ra is not None:
                self.reversals[str(ref["id"])] = ra
        self.auction["failed"] = fails[-10:]
        self.auction["refs"] = [{"id": r["id"], "label": r["label"], "price": round(float(r["price"]), 1)}
                                for r in refs]  # fmt: skip
        try:
            self._buildups(now, lv_by, closed, a, bars)
        except Exception:  # the evidence layer never stops the engine
            log.exception("build-up score failed")
        self._lifecycle(closed, bars)
        self._check_verdicts(closed)
        # forming candle: the provisional reading and any setup waiting for the close
        live_out = []
        for t in live:
            r = self._evaluate(t, closed, a, scale, rho, ctx, provisional=True)
            r["context"], r["atr5"] = ctx, a
            r["verdict"] = self._verdict(r, thr)
            lid = str(r["level_id"])
            dec = self._decide(r, lv_by.get(lid) or {}, by_level.get(lid, []), events.get(lid) or [],
                               quality.get(lid), closed, a, thr, ctx, targets, rows,
                               provisional=True)  # fmt: skip
            r["decision"] = dec
            live_out.append(r)
        table = []
        price = _f(bars[-1].get("c")) if bars else None
        for lid, lv in sorted(lv_by.items(), key=lambda kv: -float(kv[1]["price"])):
            recs = by_level.get(lid, [])
            if lv.get("state") == "UNLISTED":  # only the drawn levels are listed (owner 2026-12-18 00:41)
                continue
            table.append(self._level_row(lv, recs, events.get(lid) or [], quality.get(lid), live_out, price, a))
        self._save()
        sigs = sorted(self.signals.values(), key=lambda s: str(s["t"]))
        active = [s for s in sigs if s["state"] in ("BUY_CONFIRMED", "SELL_CONFIRMED")]
        return {
            "version": 1, "atr5": None if a is None else round(a, 2), "threshold": round(thr, 1),
            "weights": GROUP_W, "group_names": GROUP_NAMES, "correlations": rho, "context": ctx,
            "touches": sorted(self.records.values(), key=lambda r: (int(r["start"]), float(r["level"])))[-120:],
            "live": live_out, "levels": table, "signals": sigs[-40:], "active_signals": active,
            "favourable": self._favourable(rows, price, active, live_out),
            "grading": self.grading(self.prior_record),
            "auction": self.auction, "trapped": self.trapped, "early": self.early,
            "chain_clean": None if self.chain_clean is None else self.chain_clean.summary(),
            "display_only": "Signals are analysis only: not sent to the Risk Desk or Execution; paper trading is off.",
        }  # fmt: skip

    # -- measurements -----------------------------------------------------------------------------------------------
    @staticmethod
    def _delta_scale(closed: Sequence[Mapping[str, Any]]) -> float | None:
        ds = [abs(float(b["delta"])) for b in closed if b.get("delta_known")][-24:]
        if len(ds) < 3:
            return None
        return 1.4826 * statistics.median(ds) or statistics.pstdev(ds) or None

    @staticmethod
    def _rhos(
        closed: Sequence[Mapping[str, Any]], fin: Sequence[Mapping[str, Any]], scale: float | None
    ) -> dict[str, Any]:
        d = [float(b["delta"]) for b in closed if b.get("delta_known")]
        cv = [sum(d[max(0, i - 2) : i + 1]) for i in range(len(d))]
        r1 = _corr(d, cv)
        xs, ys = [], []
        for t in fin:
            z, r = _f((t.get("candle") or {}).get("delta_z")), _f((t.get("footprint") or {}).get("aggression"))
            if z is not None and r is not None:
                xs.append(z)
                ys.append(r)
        r2 = _corr(xs, ys)
        return {"delta_vs_cvd3": None if r1 is None else round(r1, 3),
                "delta_vs_footprint": None if r2 is None else round(r2, 3),
                "assumed": RHO_ASSUMED, "samples": [len(d), len(xs)], "scale": scale}  # fmt: skip

    def _context(
        self, closed: Sequence[Mapping[str, Any]], a: float | None, vwap: float | None, smc: Mapping[str, Any],
        b1: Sequence[Mapping[str, Any]] = (),
    ) -> dict[str, Any]:  # fmt: skip
        """Market context AS OF the last bar given: 5-minute structure (engine/ind/smc.py), session VWAP, the agents'
        trend regime (agents/trend.py trend_state), the day type (agents/daytype.py), the time-of-day noise area
        (agents/noise_area.py), Wilder ADX(14) on 1-minute bars (engine/opt/adx.py), the 5-minute efficiency ratio and
        the Lee–Mykland jump statistic of the last 1-minute return (engine/ind/extras.py). Each directional reading
        is one vote; bias = the side with at least two more votes than the other, else NEUTRAL."""
        from agents.daytype import bars5, day_type  # noqa: PLC0415  (agents builds on engine; pure functions)
        from agents.noise_area import NoiseArea  # noqa: PLC0415
        from agents.trend import trend_state  # noqa: PLC0415

        c = float(closed[-1]["c"]) if closed else None
        trend = smc.get("trend")
        votes: dict[str, int] = {}
        side = 0
        if c is not None and vwap is not None:
            side = _sgn(c - vwap)
            votes["vwap"] = side
        if trend:
            votes["structure"] = 1 if trend == "BULLISH" else -1
        out: dict[str, Any] = {"structure": trend, "vwap": vwap,
                               "price_vs_vwap": {1: "ABOVE", -1: "BELOW", 0: None}[side],
                               "last_bos": (smc.get("last_bos") or {}).get("t") if smc.get("last_bos") else None,
                               "last_choch": (smc.get("last_choch") or {}).get("t")
                               if smc.get("last_choch") else None}  # fmt: skip
        if b1:
            try:
                ts = trend_state({"bars": list(b1), "ind_live": {}, "indicators": {}})
                out["trend_regime"], out["trend_score"] = ts.get("regime"), ts.get("score")
                if ts.get("regime") in ("TREND_UP", "TREND_DOWN"):
                    votes["trend_regime"] = 1 if ts["regime"] == "TREND_UP" else -1
            except Exception:  # a context reading never stops the engine
                out["trend_regime"] = None
            try:
                b5d = bars5(b1)
                dtp = day_type(b5d, vwap, _f(self.day_ctx.get("atr_d"))) if b5d else {"type": "NO_DATA"}
                out["day_type"], out["er5"] = dtp.get("type"), dtp.get("er5")
                if dtp.get("type") in ("TREND_UP", "TREND_DOWN"):
                    votes["day_type"] = 1 if dtp["type"] == "TREND_UP" else -1
            except Exception:
                out["day_type"] = None
            if self.day_ctx.get("noise_sigma") and self.day_ctx.get("atr_d"):
                try:
                    na = NoiseArea(self.noise_rule or {})
                    m = int(na.rule["m"])
                    last_out: dict[str, Any] = {}
                    end_t = _ist(b1[-1].get("t"))
                    for i in range(0, len(b1), max(m, 1)):  # its state changes only on the check minutes
                        last_out = na.update(end_t or dt.datetime.now(IST), b1[: i + 1], self.day_ctx)
                    last_out = na.update(end_t or dt.datetime.now(IST), b1, self.day_ctx)
                    out["noise_area"] = last_out.get("direction") or last_out.get("status")
                    if last_out.get("direction") in ("UP", "DOWN"):
                        votes["noise_area"] = 1 if last_out["direction"] == "UP" else -1
                except Exception:
                    out["noise_area"] = None
            w = WilderAdx(14)
            for b in b1:
                h_, l_, c_ = _f(b.get("h")), _f(b.get("l")), _f(b.get("c"))
                if h_ is not None and l_ is not None and c_ is not None:
                    w.update(h_, l_, c_)
            if w.adx is not None:
                out["adx"] = round(w.adx, 1)
                out["di"] = None if w.plus_di is None or w.minus_di is None else round(w.plus_di - w.minus_di, 1)
                if w.adx >= 20 and out["di"]:
                    votes["adx"] = _sgn(out["di"])
            cs = [_f(b.get("c")) for b in b1]
            rets = [math.log(b_ / a_) for a_, b_ in itertools.pairwise(cs) if a_ and b_ and a_ > 0 and b_ > 0]
            k = lm_window(375)
            js = jump_stat(rets, k) if len(rets) >= k else None
            out["jump_stat"] = None if js is None else round(js, 2)
            out["jump"] = bool(jump_flag(js, 375, 0.01)) if js is not None else None
        net = sum(votes.values())
        out["votes"] = votes
        out["bias"] = "BULLISH" if net >= 2 else "BEARISH" if net <= -2 else "NEUTRAL"
        return out

    def _evaluate(  # noqa: PLR0917
        self, t: Mapping[str, Any], closed: Sequence[Mapping[str, Any]], a: float | None, scale: float | None,
        rho: Mapping[str, Any], ctx: Mapping[str, Any], provisional: bool = False,
    ) -> dict[str, Any]:  # fmt: skip
        c_ = t.get("candle") or {}
        o, h, lo, c = (float(c_[k]) for k in ("o", "h", "l", "c"))
        px, lo_b, hi_b = float(t["level"]), float(t["band"][0]), float(t["band"][1])
        st = int(t["start"])
        rng = max(h - lo, 1e-9)
        clv = (c - lo) / rng
        aa = a or None
        g: dict[str, dict[str, Any]] = {}
        missing: list[str] = []
        # 1 price action & rejection
        if aa:
            acc = math.tanh((c - px) / (0.5 * aa))
            lw, uw = (min(o, c) - lo) / rng, (h - max(o, c)) / rng
            rb = lw if (lo <= hi_b + 2 and clv >= 0.5) else 0.0
            rs = uw if (h >= lo_b - 2 and clv <= 0.5) else 0.0
            disp = math.tanh((c - o) / aa)
            e = 0.35 * acc + 0.25 * (2 * clv - 1) + 0.20 * _clip(2 * (rb - rs)) + 0.20 * disp
            g["price_action"] = {"e": e, "r": 1.0, "detail": {
                "acceptance_atr": round((c - px) / aa, 2), "close_location": round(clv, 2),
                "rejection_buy": round(rb, 2), "rejection_sell": round(rs, 2), "body_atr": round((c - o) / aa, 2),
                "body_range": round(abs(c - o) / rng, 2), "upper_wick": round(uw, 2),
                "lower_wick": round(lw, 2)}}  # fmt: skip
        else:
            missing.append("ATR5 (too few closed candles)")
        d = _f(c_.get("delta"))
        dz = None if d is None or not scale else d / scale
        # 2 delta & CVD
        idx = next((i for i, b in enumerate(closed) if int(b["start"]) == st), None)
        prev = closed[idx - 1] if idx else (closed[-1] if provisional and closed else None)
        if dz is not None:
            prior = [float(b["delta"]) for b in closed if int(b["start"]) < st and b.get("delta_known")][-2:]
            cvd3 = (d or 0.0) + sum(prior)
            e_c = math.tanh(cvd3 / ((scale or 1) * math.sqrt(1 + len(prior))))
            r1 = rho.get("delta_vs_cvd3")
            wc = 0.5 * (1 - abs(RHO_ASSUMED if r1 is None else r1))
            pd_ = _f(prev.get("delta")) if prev and prev.get("delta_known") else None
            acc_d = 0.0 if pd_ is None else math.tanh(((d or 0.0) - pd_) / (1.5 * (scale or 1)))
            div = 0.0
            lows = [float(b["l"]) for b in closed if int(b["start"]) < st][-6:]
            highs = [float(b["h"]) for b in closed if int(b["start"]) < st][-6:]
            if lows and lo < min(lows) and cvd3 > 0:
                div = 0.3
            elif highs and h > max(highs) and cvd3 < 0:
                div = -0.3
            e = _clip((math.tanh(dz) + wc * e_c + 0.25 * acc_d) / (1 + wc + 0.25) + div)
            g["delta_cvd"] = {"e": e, "r": 1.0, "detail": {
                "delta": d, "delta_z": round(dz, 2), "cvd_3bar": round(cvd3), "delta_acceleration": round(acc_d, 2),
                "divergence": {0.3: "BULLISH", -0.3: "BEARISH"}.get(div), "cvd_weight": round(wc, 3),
                "confirms": None}}  # fmt: skip
        else:
            missing.append("candle delta")
        # 3 executed flow & absorption
        if dz is not None and aa:
            dd = d or 0.0
            prog = (c - o) / aa * _sgn(dd)
            mag = min(1.0, abs(dz) / 2)
            kind = "NONE"
            if abs(dz) >= 0.8:
                if prog <= 0.1:
                    e, kind = -_sgn(d or 0.0) * mag, "ABSORBED"
                elif prog >= 0.3:
                    e, kind = _sgn(d or 0.0) * mag, "EFFECTIVE"
                else:
                    e, kind = 0.5 * _sgn(d or 0.0) * mag, "PARTIAL"
            elif abs(dz) >= 0.5:
                e, kind = 0.5 * _sgn(d or 0.0) * mag if prog > 0 else 0.0, "MILD"
            else:
                e = 0.0
            ab = [x for x in self.absorb_seen.get(st, []) if lo_b - 5 <= float(x.get("price") or 0) <= hi_b + 5]
            nb = sum(1 for x in ab if x.get("side") == "BID")
            na = sum(1 for x in ab if x.get("side") == "ASK")
            e = _clip(e + 0.3 * (nb - na))
            # large executed size in the band: lots executed against resting asks (buyers lifting) vs bids, counted
            # only where a row's executed size is in the session's top decile (engine/ob per_row "executed")
            rows_b = {k: v for k, v in (self.rows_at.get(st) or {}).items() if lo_b - 5 <= k[1] <= hi_b + 5}
            big_cut = sorted(self.exec_sizes)[int(0.9 * (len(self.exec_sizes) - 1))] if len(self.exec_sizes) >= 20 \
                else None  # fmt: skip
            lg_ask = sum(v["exec"] / max(v["n"], 1) for (sd, _p), v in rows_b.items() if sd == "ASK"
                         and big_cut is not None and v["exec"] / max(v["n"], 1) >= big_cut)  # fmt: skip
            lg_bid = sum(v["exec"] / max(v["n"], 1) for (sd, _p), v in rows_b.items() if sd == "BID"
                         and big_cut is not None and v["exec"] / max(v["n"], 1) >= big_cut)  # fmt: skip
            if lg_ask + lg_bid > 0:
                e = _clip(e + 0.3 * (lg_ask - lg_bid) / (lg_ask + lg_bid))
            g["executed_flow"] = {"e": e, "r": 1.0, "detail": {
                "large_executed_lots_at_ask": round(lg_ask, 1), "large_executed_lots_at_bid": round(lg_bid, 1),
                "aggressor": {1: "BUYERS", -1: "SELLERS", 0: None}[_sgn(d or 0.0)] if abs(dz) >= 0.5 else None,
                "result": kind, "progress_atr": round(prog, 2), "absorbed_at_bid": nb,
                "absorbed_at_ask": na}}  # fmt: skip
        # 4 volume & profile
        rv = _f(c_.get("relative_volume"))
        if rv is not None and aa:
            e = _clip(rv - 1, 0.0, 1.0) * math.tanh((c - px) / (0.5 * aa))
            pv = _f(prev.get("v")) if prev else None
            g["volume_profile"] = {"e": e, "r": 1.0, "detail": {
                "relative_volume": rv, "vs_previous_touch": c_.get("volume_vs_previous_touch"),
                "vs_preceding_candle": None if not pv else round(float(c_.get("volume") or 0) / pv, 2),
                "reading": "HIGH-VOLUME ACCEPTANCE" if rv >= 1.3 and (c - px) * _sgn(c - o) > 0
                           else "HIGH-VOLUME REJECTION" if rv >= 1.3 else "ORDINARY VOLUME",
                "profile_near": (t.get("profile") or {}).get("near")}}  # fmt: skip
        else:
            missing.append("relative volume")
        # 5 footprint & clusters
        fp = t.get("footprint") or {}
        r_ = _f(fp.get("aggression"))
        if r_ is not None:
            if abs(r_) >= 0.2 and ((r_ < 0 and clv >= 0.6) or (r_ > 0 and clv <= 0.4)):
                e, kind = -r_, "ABSORPTION"
            elif abs(r_) >= 0.2 and ((r_ > 0 and clv >= 0.5) or (r_ < 0 and clv <= 0.5)):
                e, kind = r_, "FOLLOW-THROUGH"
            else:
                e, kind = 0.5 * r_, "NEUTRAL"
            stk = [
                s
                for s in self.stacked_seen.get(st, [])
                if (pr := s.get("price_range")) and float(pr[0]) <= hi_b + 5 and float(pr[1]) >= lo_b - 5
            ]
            sb = sum(1 for s in stk if "BUY" in str(s.get("name")))
            ss = sum(1 for s in stk if "SELL" in str(s.get("name")))
            e += 0.4 * (sb - ss)
            # exhaustion: thin volume at the extreme the candle pushed into the level
            cells: dict[float, list[float]] = {}
            src = next((b for b in closed if int(b["start"]) == st), None)
            if src is not None:
                cells = src.get("cells") or {}
            exh = None
            if cells:
                vols = {p: v[0] + v[1] for p, v in cells.items()}
                mean_v = statistics.fmean(vols.values()) if vols else 0
                if mean_v > 0:
                    if t.get("approach") == "FROM_ABOVE":
                        ext = vols[min(vols)]
                        if ext < 0.25 * mean_v:
                            e, exh = e + 0.3, "SELLERS EXHAUSTED AT THE LOW"
                    else:
                        ext = vols[max(vols)]
                        if ext < 0.25 * mean_v:
                            e, exh = e - 0.3, "BUYERS EXHAUSTED AT THE HIGH"
            r2 = rho.get("delta_vs_footprint")
            rel = 1 - 0.5 * max(0.0, RHO_ASSUMED if r2 is None else r2)
            g["footprint"] = {"e": _clip(e), "r": rel, "detail": {
                "aggression_in_band": r_, "reading": kind, "stacked_buy": sb, "stacked_sell": ss,
                "exhaustion": exh, "sold_at_bid": fp.get("sold_at_bid_in_band"),
                "bought_at_ask": fp.get("bought_at_ask_in_band")}}  # fmt: skip
        else:
            missing.append("footprint cells in the band")
        # 6 depth & liquidity (pending orders: lowest weight)
        smp = self.samples.get(st) or {}
        imb = [statistics.fmean(smp[k]) for k in ("I5", "I10", "I20") if smp.get(k)]
        if imb:
            m = statistics.fmean(imb)
            ref = smp.get("I10") or smp.get("I5") or []
            pers = sum(1 for x in ref if _sgn(x) == _sgn(m)) / len(ref) if ref else 0.0
            ofi = smp.get("ofi_depth3") or []
            sc = statistics.median(self.ofi_abs) if len(self.ofi_abs) >= 10 else None
            e_ofi = math.tanh(statistics.fmean(ofi) / sc) if ofi and sc else 0.0
            n = len(ref)
            # icebergs (passive size reloading), cancels / pulled liquidity, big resting orders in the band, and
            # liquidity sweeps (trap zones) during the candle — pending orders, so this group stays the lightest
            rows_b = {k: v for k, v in (self.rows_at.get(st) or {}).items() if lo_b - 5 <= k[1] <= hi_b + 5}
            ice_b = max((v["ice"] for (sd, _p), v in rows_b.items() if sd == "BID"), default=0.0)
            ice_a = max((v["ice"] for (sd, _p), v in rows_b.items() if sd == "ASK"), default=0.0)
            can_b = sum(v["cancel"] / max(v["n"], 1) for (sd, _p), v in rows_b.items() if sd == "BID")
            can_a = sum(v["cancel"] / max(v["n"], 1) for (sd, _p), v in rows_b.items() if sd == "ASK")
            big_b = sum(v["big"] for (sd, _p), v in rows_b.items() if sd == "BID")
            big_a = sum(v["big"] for (sd, _p), v in rows_b.items() if sd == "ASK")
            traps = [z for z in self.traps_seen.get(st, []) if (zl := _f(z.get("low"))) is not None
                     and (zh := _f(z.get("high"))) is not None and zl <= hi_b + 5 and zh >= lo_b - 5]  # fmt: skip
            sweep = sum(1 if z.get("side") == "TRAPPED_SELLERS" else -1 for z in traps)
            parts = [0.5 * m * pers + 0.5 * e_ofi]
            if rows_b:
                parts.append(_clip(ice_b - ice_a))
                if can_a + can_b > 0:
                    parts.append((can_a - can_b) / (can_a + can_b))  # the side pulling its orders is giving way
                if big_a + big_b > 0:
                    parts.append(0.5 * (big_b - big_a) / (big_a + big_b))
            if traps:
                parts.append(_clip(0.8 * sweep))
            g["depth"] = {"e": _clip(statistics.fmean(parts)), "r": min(1.0, n / 10), "detail": {
                "iceberg_bid": round(ice_b, 2), "iceberg_ask": round(ice_a, 2), "cancelled_bid": round(can_b, 1),
                "cancelled_ask": round(can_a, 1), "big_bid": big_b, "big_ask": big_a,
                "sweeps": [z.get("side") for z in traps],
                "I1": None if not smp.get("I1") else round(statistics.fmean(smp["I1"]), 3),
                "I5": None if not smp.get("I5") else round(statistics.fmean(smp["I5"]), 3),
                "I10": None if not smp.get("I10") else round(statistics.fmean(smp["I10"]), 3),
                "I20": None if not smp.get("I20") else round(statistics.fmean(smp["I20"]), 3),
                "I50": None if not smp.get("I50") else round(statistics.fmean(smp["I50"]), 3),
                "persistence": round(pers, 2), "ofi_mean": None if not ofi else round(statistics.fmean(ofi), 1),
                "samples": n}}  # fmt: skip
        else:
            missing.append("order-book samples for this candle")
        # 7 options positioning (the touch analysis' build-up and writers reading)
        e_o = _f((t.get("factors") or {}).get("options"))
        dsk = self.desk_at.get(st) or {}
        f0, f1 = dsk.get("first") or {}, dsk.get("last") or {}
        oparts: list[tuple[float, float]] = []  # (weight, reading)
        if e_o is not None:
            oparts.append((0.5, e_o))
        dfd = 1 if t.get("approach") == "FROM_ABOVE" else -1  # the side defending the level at this touch
        gex = _f(f1.get("net_gex"))
        flip = _f(f1.get("flip"))
        if gex is not None:
            # dealers long gamma (net GEX > 0) damp moves: the defender's side; short gamma amplifies the attack
            oparts.append((0.2, 0.6 * _sgn(gex) * dfd))
        p0, p1 = _f(f0.get("pcr_oi")), _f(f1.get("pcr_oi"))
        if p0 is not None and p1 is not None:
            oparts.append((0.15, math.tanh((p1 - p0) / 0.02)))  # put OI building faster than call OI: supportive
        r0, r1 = _f(f0.get("rr25")), _f(f1.get("rr25"))
        if r0 is not None and r1 is not None:
            oparts.append((0.15, math.tanh((r1 - r0) / 0.5)))  # skew moving toward calls (vol points): bullish
        if oparts:
            w = (t.get("options") or {}).get("writers") or {}
            e_opt = sum(wt * x for wt, x in oparts) / sum(wt for wt, _ in oparts)
            g["options"] = {"e": _clip(e_opt), "r": 1.0, "detail": {
                "writers": w.get("state"), "strikes": w.get("strikes"),
                "buildup": [f"{x.get('strike'):.0f} {x.get('type')} {x.get('pattern')}"
                            for x in (t.get("options") or {}).get("buildup") or []][:4],
                "net_gex": gex, "gamma_flip": flip,
                "price_vs_flip": None if flip is None else ("ABOVE" if c > flip else "BELOW"),
                "pcr_change_in_candle": None if p0 is None or p1 is None else round(p1 - p0, 4),
                "rr25_change_in_candle": None if r0 is None or r1 is None else round(r1 - r0, 2)}}  # fmt: skip
        else:
            missing.append("option chain snapshot for this candle")
        # 8 market context
        parts = []
        vw = _f(ctx.get("vwap"))
        if vw is not None and aa:
            parts.append(math.tanh((c - vw) / aa))
        if ctx.get("structure"):
            parts.append(0.6 if ctx["structure"] == "BULLISH" else -0.6)
        e_f = _f((t.get("factors") or {}).get("futures"))
        if e_f is not None:
            parts.append(e_f)
        for key in ("trend_regime", "day_type", "noise_area", "adx"):
            v_ = (ctx.get("votes") or {}).get(key)
            if v_:
                parts.append(0.5 * v_)
        if parts:
            g["context"] = {"e": _clip(statistics.fmean(parts)), "r": 1.0, "detail": {
                "structure": ctx.get("structure"), "price_vs_vwap": ctx.get("price_vs_vwap"),
                "futures": (t.get("futures") or {}).get("pattern"), "trend_regime": ctx.get("trend_regime"),
                "day_type": ctx.get("day_type"), "noise_area": ctx.get("noise_area"), "adx": ctx.get("adx"),
                "di": ctx.get("di"), "er5": ctx.get("er5"), "jump": ctx.get("jump"),
                "bias": ctx.get("bias")}}  # fmt: skip
        num_b = num_s = den = 0.0
        for k, x in g.items():
            wr = GROUP_W[k] * x["r"]
            x["e"] = round(x["e"], 3)
            x["buyer"] = round(100 * GROUP_W[k] * x["r"] * max(x["e"], 0.0), 2)
            x["seller"] = round(100 * GROUP_W[k] * x["r"] * max(-x["e"], 0.0), 2)
            num_b += wr * max(x["e"], 0.0)
            num_s += wr * max(-x["e"], 0.0)
            den += wr
        bs = 100 * num_b / den if den else 0.0
        ss_ = 100 * num_s / den if den else 0.0
        if "delta_cvd" in g:
            g["delta_cvd"]["detail"]["confirms"] = _sgn(g["delta_cvd"]["e"]) == _sgn(bs - ss_)
        return {
            "level_id": t["level_id"], "level": px, "band": [lo_b, hi_b], "role": t.get("role"), "t": t["t"],
            "start": st, "approach": t.get("approach"), "touch_type": t.get("touch_type"),
            "near_gap": t.get("near_gap"),
            "outcome": t.get("outcome"), "candle": {"o": o, "h": h, "l": lo, "c": c, "volume": c_.get("volume"),
                                                     "delta": d, "delta_z": None if dz is None else round(dz, 2)},
            "groups": g, "buyer": round(bs, 1), "seller": round(ss_, 1), "D": round(bs - ss_, 1),
            "coverage": round(den / sum(GROUP_W.values()), 2), "missing": missing,
            "touch_verdict_v1": t.get("winner"), "provisional": provisional,
        }  # fmt: skip

    def _threshold(self) -> float:
        ds = [abs(float(r["D"])) for r in self.records.values()]
        if len(ds) < 10:
            return 20.0
        return max(15.0, _pctile(ds, 0.60))

    @staticmethod
    def _verdict(rec: Mapping[str, Any], thr: float) -> dict[str, Any]:
        g = rec["groups"]
        D = float(rec["D"])  # noqa: N806
        why = []
        if float(rec["coverage"]) < 0.5:
            return {"side": "INCONCLUSIVE", "why": ["less than half the evidence weight had data"]}
        side = 1 if D > 0 else -1
        agree = [k for k, x in g.items() if x["r"] >= 0.5 and x["e"] * side >= 0.2]
        tot = sum(x["buyer" if side > 0 else "seller"] for x in g.values())
        top = max(g.items(), key=lambda kv: kv[1]["buyer" if side > 0 else "seller"], default=(None, None))
        top_share = (top[1]["buyer" if side > 0 else "seller"] / tot) if top[1] and tot else 1.0
        if abs(D) < thr:
            why.append(f"separation {abs(D):.0f} below {thr:.0f}")
        if len(agree) < 2:
            why.append(f"only {len(agree)} evidence group(s) agree")
        if top_share > 0.6:
            why.append(f"{GROUP_NAMES.get(str(top[0]), top[0])} alone supplies {100 * top_share:.0f}%")
        if why:
            return {"side": "INCONCLUSIVE", "lean": "BUYERS" if D > 0 else "SELLERS", "why": why, "agree": agree}
        return {
            "side": "BUYERS" if side > 0 else "SELLERS",
            "agree": agree,
            "why": [f"D {D:+.0f} (threshold {thr:.0f}); agreeing: " + ", ".join(GROUP_NAMES[k] for k in agree)],
        }

    # -- break / fakeout --------------------------------------------------------------------------------------------
    @staticmethod
    def _breaks(lv: Mapping[str, Any], closed: Sequence[Mapping[str, Any]],
                slots: Mapping[str, float] | None = None) -> list[dict[str, Any]]:  # fmt: skip
        """Break / fakeout events, each candle judged with the ATR5 known at its close."""
        lo_b, hi_b, px = float(lv["low"]), float(lv["high"]), float(lv["price"])
        ev: list[dict[str, Any]] = []
        side = None  # where price was last decisively: ABOVE / BELOW
        pend: dict[str, Any] | None = None
        series = range5_series(closed)
        for i, b in enumerate(closed):
            aa = series[i] or 5.0
            h, lo, c = (float(b[k]) for k in ("h", "l", "c"))
            clv = (c - lo) / max(h - lo, 1e-9)
            if pend is None and side == "ABOVE" and lo < lo_b - 0.25 * aa and c >= px and clv >= 0.67:
                ev.append({"kind": "SWEEP_BELOW", "t": b["t"], "i": i, "bias": "BULLISH",
                           "depth_atr": round((lo_b - lo) / aa, 2)})  # fmt: skip
            if pend is None and side == "BELOW" and h > hi_b + 0.25 * aa and c <= px and clv <= 0.33:
                ev.append({"kind": "SWEEP_ABOVE", "t": b["t"], "i": i, "bias": "BEARISH",
                           "depth_atr": round((h - hi_b) / aa, 2)})  # fmt: skip
            now_side = "ABOVE" if c > hi_b else "BELOW" if c < lo_b else None
            if pend is not None:
                up = pend["dir"] == "UP"
                back = (c < px) if up else (c > px)
                beyond = now_side == ("ABOVE" if up else "BELOW")
                if back:
                    ev.append({"kind": "FAILED_BREAKOUT" if up else "FAILED_BREAKDOWN", "t": b["t"], "i": i,
                               "attempt_t": pend["t"], "bias": "BEARISH" if up else "BULLISH"})  # fmt: skip
                    pend = None
                    side = "BELOW" if up else "ABOVE"
                elif beyond:
                    trap = SrBattle._trap_check(closed, int(pend["i"]), i, up, lo_b, hi_b, slots)
                    ev.append({"kind": "BREAKOUT_CONFIRMED" if up else "BREAKDOWN_CONFIRMED", "t": b["t"], "i": i,
                               "attempt_t": pend["t"], "bias": "BULLISH" if up else "BEARISH",
                               "displacement_atr": pend["disp"], "flow": pend["flow"], **trap})  # fmt: skip
                    ev.append({"kind": "FLIP", "t": b["t"], "i": i, "to": "SUPPORT" if up else "RESISTANCE"})
                    pend = None
                    side = "ABOVE" if up else "BELOW"
                elif i - pend["i"] >= 3:
                    ev.append({"kind": "BREAKOUT_STALLED" if up else "BREAKDOWN_STALLED", "t": b["t"], "i": i,
                               "attempt_t": pend["t"]})  # fmt: skip
                    pend = None
                continue
            if now_side is None:
                continue
            if side is None:
                side = now_side
            elif now_side != side:
                up = now_side == "ABOVE"
                d = float(b["delta"]) if b.get("delta_known") else None
                pend = {"dir": "UP" if up else "DOWN", "t": b["t"], "i": i,
                        "disp": round(((c - hi_b) if up else (lo_b - c)) / aa, 2),
                        "flow": None if d is None else ("WITH" if (d > 0) == up else "AGAINST")}  # fmt: skip
                ev.append({"kind": "BREAKOUT_ATTEMPT" if up else "BREAKDOWN_ATTEMPT", "t": b["t"], "i": i,
                           "displacement_atr": pend["disp"], "flow": pend["flow"]})  # fmt: skip
        if pend is not None:
            ev.append({"kind": "BREAKOUT_UNCONFIRMED" if pend["dir"] == "UP" else "BREAKDOWN_UNCONFIRMED",
                       "t": pend["t"], "i": pend["i"], "open": True})  # fmt: skip
        for e in ev:
            e.pop("i", None)
        return ev

    @staticmethod
    def _trap_check(  # noqa: PLR0917
        closed: Sequence[Mapping[str, Any]],
        ia: int,
        ic: int,
        up: bool,
        lo_b: float,
        hi_b: float,
        slots: Mapping[str, float] | None = None,
        run: bool = False,
        confirm: bool = False,
    ) -> dict[str, Any]:
        """The anti-trap test of a confirmed breakout (owner 2026-12-18 07:27): the break is CLEAN only when all of
        displacement (a close ≥ 0.3 ATR5 beyond the band), aggressive flow with it (summed delta z ≥ 0.5 over the
        attempt and confirmation candles), participation (their mean volume ≥ the median of the 12 candles before),
        acceptance (the confirmation candle's wick back toward the level < 50 % of its range) and no CVD divergence
        (a new 12-candle extreme with the 3-candle delta sum against it) hold. Each failure is a named trap sign."""
        aa = range5(closed[: ic + 1]) or 5.0
        a, cf = closed[ia], closed[ic]
        sgn = 1 if up else -1
        disp = max(((float(x["c"]) - hi_b) if up else (lo_b - float(x["c"]))) for x in (a, cf)) / aa
        prior = [float(x["delta"]) for x in closed[max(0, ia - 24) : ia] if x.get("delta_known")]
        scale = 1.4826 * statistics.median([abs(x) for x in prior]) if len(prior) >= 3 else None
        # ``run`` (a held retest, owner 2026-12-21 00:36): the flow and volume of EVERY candle from the retest to the
        # candidate, so a strong candle can neither hide nor be hidden by a weak one; else the break's two candles
        seq = list(closed[ia : ic + 1]) if run else [a, cf]
        kn = [x for x in seq if x.get("delta_known")]
        dsum = sum(float(x["delta"]) for x in kn)
        dz = None if not scale or not kn else sgn * dsum / (scale * math.sqrt(len(kn)))
        vols = [float(x.get("v") or 0) for x in closed[max(0, ia - 12) : ia]]
        rv = None if len(vols) < 3 or statistics.median(vols) <= 0 else (
            (float(a.get("v") or 0) + float(cf.get("v") or 0)) / 2 / statistics.median(vols))  # fmt: skip
        # the stronger of the two candles (owner 2026-12-18 10:56): a quiet attempt candle must not hide a heavy
        # confirmation candle (18 Dec 10:35 / 10:40 at 25697 averaged 0.76 while 10:40 alone was 1.13)
        rv_each = [x for x in (rvol_of((b,), slots) for b in seq) if x is not None]
        rvol = max(rv_each) if rv_each else None
        cfv, cfd = float(cf.get("v") or 0), (float(cf["delta"]) if cf.get("delta_known") else None)
        cf_share = None if cfd is None or cfv <= 0 else sgn * cfd / cfv
        h, lo, c, o = (float(cf[k]) for k in ("h", "l", "c", "o"))
        rng = max(h - lo, 1e-9)
        wick = ((min(o, c) - lo) if up else (h - max(o, c))) / rng
        ext = [float(x["h"] if up else x["l"]) for x in closed[max(0, ia - 12) : ia]]
        new_ext = bool(ext) and ((max(float(a["h"]), h) > max(ext)) if up else (min(float(a["l"]), lo) < min(ext)))
        d3 = [float(x["delta"]) for x in closed[max(0, ic - 2) : ic + 1] if x.get("delta_known")]
        div = new_ext and bool(d3) and sgn * sum(d3) <= 0
        reasons = []
        # displacement by evidence tier (owner 2026-12-21 03:19, live): STRONG flow (delta z ≥ 2× the bar, RVol ≥ 1.5,
        # a close in the top quarter of its range, no CVD divergence) needs 0.20 ATR5; with the order book / options
        # agreeing as well (``confirm``) 0.15; otherwise 0.30 as before
        cloc = ((c - lo) if up else (h - c)) / rng
        strong = (dz is not None and dz >= 2 * TRAP_MIN_DELTA_Z and rvol is not None and rvol >= 1.5
                  and cloc >= 0.75 and not div)  # fmt: skip
        tier = ("VERY_STRONG" if confirm else "STRONG") if strong else "NORMAL"
        min_disp = BREAK_DISP_TIERS[tier]
        if disp < min_disp:
            reasons.append(f"weak displacement ({disp:.2f} ATR5 beyond the band, min {min_disp} for {tier.lower()} "
                           "evidence)")  # fmt: skip
        if dz is None:
            reasons.append("delta unknown on the breakout")
        elif dz < TRAP_MIN_DELTA_Z:
            reasons.append(f"no aggressive flow with the break (delta z {dz:+.2f})")
        if rvol is not None:
            if rvol < TRAP_MIN_RVOL:
                reasons.append(f"low relative volume (RVol {rvol:.2f}× usual for this time, min {TRAP_MIN_RVOL})")
        elif rv is not None and rv < TRAP_MIN_REL_VOLUME:
            reasons.append(f"low participation (volume {rv:.2f}× the recent median)")
        if cf_share is None:
            reasons.append("confirmation candle delta unknown")
        elif cf_share < CONF_MIN_DELTA_SHARE:
            reasons.append(
                f"confirmation candle delta {cf_share:+.0%} of its volume (needs ≥ +{CONF_MIN_DELTA_SHARE:.0%} "
                "the break's way)"
            )
        if wick >= TRAP_MAX_WICK:
            reasons.append(f"confirmation candle rejected back toward the level ({wick:.0%} wick)")
        if div:
            reasons.append("CVD divergence: a new extreme without the flow behind it")
        return {"clean": not reasons, "trap_signs": reasons, "displacement_atr": round(disp, 2),
                "delta_z": None if dz is None else round(dz, 2), "rel_volume": None if rv is None else round(rv, 2),
                "rvol": None if rvol is None else round(rvol, 2),
                "conf_delta_share": None if cf_share is None else round(cf_share, 3),
                "wick": round(wick, 2), "cvd_divergence": div, "tier": tier, "disp_min": min_disp}  # fmt: skip

    @staticmethod
    def _role_at(lv: Mapping[str, Any], events: Sequence[Mapping[str, Any]], t: str, approach: str | None,
                 closed: Sequence[Mapping[str, Any]] = ()) -> str:  # fmt: skip
        """The level's battle role when a touch began: the last confirmed flip before it; else where price last
        CLOSED outside the band before it (above = a support); else the side it came from."""
        flips = [e for e in events if e["kind"] == "FLIP" and str(e["t"]) < t]
        if flips:
            return str(flips[-1]["to"])
        lo_b, hi_b = float(lv.get("low", 0)), float(lv.get("high", 0))
        for b in reversed([x for x in closed if str(x["t"]) < t]):
            if float(b["c"]) > hi_b:
                return "SUPPORT"
            if float(b["c"]) < lo_b:
                return "RESISTANCE"
        if approach:
            return "SUPPORT" if approach == "FROM_ABOVE" else "RESISTANCE"
        return str(lv.get("role") or "SUPPORT")

    # -- level quality ----------------------------------------------------------------------------------------------
    @staticmethod
    def _level_quality(lv: Mapping[str, Any], all_lv: Sequence[Mapping[str, Any]], prof: Mapping[str, Any],
                       naked: Sequence[Any]) -> dict[str, Any]:  # fmt: skip
        if lv.get("state") in ("RETIRED", "UNLISTED"):
            return {"score": 0.0, "parts": {"state": lv.get("state")}}
        sc = _f(lv.get("score"))
        pool = [x for x in (_f(z.get("score")) for z in all_lv) if x is not None]
        parts: dict[str, Any] = {}
        q = 0.0
        if sc is not None and pool:
            pr = sum(1 for x in pool if x <= sc) / len(pool)
            parts["map_score_percentile"] = round(pr, 2)
            q += 50 * pr
        lo_b, hi_b = float(lv["low"]) - 2, float(lv["high"]) + 2
        conf = [k.upper() for k in ("poc", "vah", "val") if (v := _f(prof.get(k))) is not None and lo_b <= v <= hi_b]
        if conf:
            parts["profile"] = conf
            q += 15
        nk = []
        for n in naked:
            p = _f(n.get("price") if isinstance(n, Mapping) else n)
            if p is not None and lo_b <= p <= hi_b:
                nk.append(p)
        if nk:
            parts["naked_poc"] = nk
            q += 10
        wall = lv.get("wall")
        if isinstance(wall, Mapping) and str(wall.get("state") or "").upper() not in ("UNWOUND", "PULLED", "BROKEN"):
            parts["oi_wall"] = wall.get("state") or "PRESENT"
            q += 15
        if lv.get("structural"):
            parts["structural"] = True
            q += 10
        return {"score": round(min(100.0, q), 1), "parts": parts}

    # -- setups -----------------------------------------------------------------------------------------------------
    def _decide(  # noqa: PLR0917
        self, rec: dict[str, Any], lv: Mapping[str, Any], prior: Sequence[Mapping[str, Any]],
        events: Sequence[Mapping[str, Any]], quality: Mapping[str, Any] | None, closed: Sequence[Mapping[str, Any]],
        a: float | None, thr: float, ctx: Mapping[str, Any], all_lv: Sequence[Mapping[str, Any]],
        rows: Sequence[Mapping[str, Any]], provisional: bool = False,
    ) -> dict[str, Any]:  # fmt: skip
        t = str(rec["t"])
        v = rec["verdict"]
        role = self._role_at(lv, events, t, rec.get("approach"), closed)
        rec["battle_role"] = role
        before = [e for e in events if str(e["t"]) <= t]
        open_break = None
        for e in before:
            if e["kind"].endswith(("_ATTEMPT", "_UNCONFIRMED")):
                open_break = e
            elif e["kind"].endswith(("_CONFIRMED", "_STALLED")) or e["kind"].startswith("FAILED"):
                open_break = None
        conf_up = next((e for e in reversed(before) if e["kind"] in ("BREAKOUT_CONFIRMED", "FAILED_BREAKOUT")), None)
        conf_dn = next((e for e in reversed(before) if e["kind"] in ("BREAKDOWN_CONFIRMED", "FAILED_BREAKDOWN")), None)
        app = rec.get("approach")
        c = float(rec["candle"]["c"])
        # which family this touch could be
        fam = None
        if app == "FROM_ABOVE":
            fam = "C_BREAKOUT_RETEST_BUY" if conf_up and conf_up["kind"] == "BREAKOUT_CONFIRMED" else (
                "A_SUPPORT_REJECTION_BUY" if role == "SUPPORT" else None)  # fmt: skip
        elif app == "FROM_BELOW":
            fam = "D_BREAKDOWN_RETEST_SELL" if conf_dn and conf_dn["kind"] == "BREAKDOWN_CONFIRMED" else (
                "B_RESISTANCE_REJECTION_SELL" if role == "RESISTANCE" else None)  # fmt: skip
        direction = None if fam is None else ("BUY" if fam.endswith("BUY") else "SELL")
        if BREAKOUT_ONLY and fam in ("A_SUPPORT_REJECTION_BUY", "B_RESISTANCE_REJECTION_SELL"):
            return {
                "status": "NO TRADE — REJECTION SETUPS ARE OFF",
                "family": fam,
                "direction": direction,
                "gates": [],
                "role": role,
                "why": ["owner 2026-12-18: signals only on confirmed breakouts (breakout-retest setups)"],
            }
        gates: list[dict[str, Any]] = []

        def gate(n: int, name: str, ok: bool, why: str) -> None:
            gates.append({"n": n, "gate": name, "pass": ok, "why": why})

        if fam is None:
            status = "LEVEL UNDER TEST — WAIT" if open_break is None else (
                "BREAKOUT UNCONFIRMED" if "BREAKOUT" in open_break["kind"] else "BREAKDOWN UNCONFIRMED")  # fmt: skip
            return {"status": status, "family": None, "direction": None, "gates": [], "role": role,
                    "why": [f"a {role.lower()} approached {str(app or '').replace('_', ' ').lower()}: "
                            "no setup family"]}  # fmt: skip
        side = 1 if direction == "BUY" else -1
        want = "BUYERS" if side > 0 else "SELLERS"
        # 1 location
        lo_b, hi_b = float(rec["band"][0]), float(rec["band"][1])
        loc_ok = (c >= float(rec["level"])) if side > 0 else (c <= float(rec["level"]))
        near_txt = (f"; NEAR retest ({float(rec['near_gap']):.1f} pts short of the band)"
                    if rec.get("touch_type") == "NEAR" and rec.get("near_gap") is not None else "")  # fmt: skip
        gate(1, "Location", loc_ok, ("closed on the defended side of the level" if loc_ok
             else "closed on the attacker's side of the level") + near_txt)  # fmt: skip
        # 2 valid level
        q = float((quality or {}).get("score") or 0.0)
        lv_ok = lv.get("state") not in ("RETIRED",) and q >= QUALITY_MIN
        gate(2, "Valid level", lv_ok, f"level quality {q:.0f} (min {QUALITY_MIN:.0f}), state {lv.get('state')}")
        # 3 evidence
        agree = [k for k, x in rec["groups"].items() if x["r"] >= 0.5 and x["e"] * side >= 0.2]
        ex = [k for k in agree if k in EXECUTED]
        ev_ok = v["side"] == want and len(agree) >= 2 and bool(ex)
        gate(3, "Evidence", ev_ok, f"verdict {v['side']}; {len(agree)} groups agree ({len(ex)} executed)")
        # 3b breakout quality: the confirmed break was clean (no trap signs), nothing has undone it since, and the
        # order book showed no liquidity sweep trapping the breakout side during the retest
        brk = conf_up if side > 0 else conf_dn
        after = [e for e in events if brk is not None and str(brk["t"]) < str(e["t"]) <= t
                 and e["kind"] in (("BREAKDOWN_ATTEMPT", "SWEEP_ABOVE", "FAILED_BREAKOUT") if side > 0
                                   else ("BREAKOUT_ATTEMPT", "SWEEP_BELOW", "FAILED_BREAKDOWN"))]  # fmt: skip
        traps = [z for z in self.traps_seen.get(int(rec["start"]), [])
                 if z.get("side") == ("TRAPPED_BUYERS" if side > 0 else "TRAPPED_SELLERS")]  # fmt: skip
        signs = list((brk or {}).get("trap_signs") or []) if brk and "clean" in brk else ["breakout not trap-checked"]
        signs += [f"{e['kind'].replace('_', ' ').lower()} at {str(e['t'])[11:16]} after the break" for e in after]
        signs += ["order book: liquidity sweep trapped the breakout side on the retest" for _ in traps[:1]]
        # owner 2026-12-19: a HELD retest clears a trap flag — when the break itself was flagged (its trap signs only;
        # nothing has undone it since) and the retest candle with the candle after it pass the same anti-trap test
        # as a breakout (displacement, delta z, RVol, confirmation delta, wick, CVD), the break is accepted
        cleared = None
        held_wait = False
        rej = fam in ("A_SUPPORT_REJECTION_BUY", "B_RESISTANCE_REJECTION_SELL")
        if rej:  # a rejection is not a break: its own anti-trap test (owner 2026-12-20 23:48)
            traps_d = [z for z in self.traps_seen.get(int(rec["start"]), [])
                       if z.get("side") == ("TRAPPED_BUYERS" if side > 0 else "TRAPPED_SELLERS")]  # fmt: skip
            rj = self._rejection_check(closed, rec, side, lo_b, hi_b)
            signs = list(rj["signs"])
            signs += ["order book: liquidity sweep trapped the defenders on the touch" for _ in traps_d[:1]]
            if rj["held"] and not signs:
                cleared = {"conf_start": rj["conf_start"], "candles_after_touch": rj["candles_after_touch"]}
            elif rj["waiting"] and not traps_d:
                held_wait, signs = True, []
        elif brk is not None and "clean" in brk and not brk.get("clean") and not after and not traps:
            held = self._held_retest(closed, str(rec["t"]), side > 0, lo_b, hi_b)
            if held is not None and held["clean"]:
                cleared = held
                signs = []
            elif held is not None and held.get("waiting"):
                held_wait = True
        conf_dyn: int | None = None
        if not rej and brk is not None:
            # phase 2: a breakout-retest needs a FRESH break — confirmed within BREAK_MAX_AGE_CANDLES of the retest
            age = sum(1 for b in closed if str(brk["t"]) < str(b["t"]) <= t)
            if age > BREAK_MAX_AGE_CANDLES:
                signs.append(f"the break was confirmed {age} candles before this retest (max {BREAK_MAX_AGE_CANDLES})")
            # phase 2: the confirmation may come on any of the next HELD_RETEST_WINDOW candles while price holds
            if cleared is None and not provisional:
                dyn = self._dyn_confirm(closed, rec, side, lo_b, hi_b)
                conf_dyn = dyn["conf_start"]
                held_wait = held_wait or bool(dyn["waiting"])
        gate(11, "Rejection held, no trap" if rej else "Breakout confirmed, no trap", not signs, (
            (f"held rejection, confirmed {cleared.get('candles_after_touch')} candle(s) after the touch: wick, delta "
             "and volume with the defender" if cleared is not None
             else "rejection: watching the candles after the touch")
            if rej else
            "trap flag cleared by a held retest: " + ", ".join(
            f"{k} {cleared.get(k)}" for k in ("displacement_atr", "delta_z", "rvol", "conf_delta_share",
                                              "candles_after_retest"))
            if cleared is not None else "clean break: " + ", ".join(
            f"{k} {brk.get(k)}" for k in ("displacement_atr", "delta_z", "rel_volume") if brk)
            ) if not signs else "; ".join(signs))  # fmt: skip
        # 4 consistency with the level's cumulative dominance
        dom = self._dominance(prior)
        D = float(rec["D"])  # noqa: N806
        against = dom["side"] in ("BUYERS", "SELLERS") and dom["side"] != want
        cons_ok = (not against) or abs(D) >= thr + 10
        gate(4, "Consistency", cons_ok, f"level dominance {dom['side']}" + (
            f"; against it, reversal needs D ≥ {thr + 10:.0f}" if against else ""))  # fmt: skip
        # 5 context
        bias = ctx.get("bias")
        counter = (bias == "BEARISH" and side > 0) or (bias == "BULLISH" and side < 0)
        jump = bool(ctx.get("jump"))
        ctx_ok = (not counter or (abs(D) >= thr + 10 and q >= 60)) and (not jump or abs(D) >= thr + 10)
        votes = ", ".join(f"{k} {'+' if v > 0 else '−'}" for k, v in (ctx.get("votes") or {}).items() if v)
        gate(5, "Context", ctx_ok, f"market bias {bias} ({votes or 'no votes'})"
             + ("; countertrend: stricter" if counter else "; with trend")
             + ("; a price jump (Lee–Mykland) on the touch: stricter" if jump else ""))  # fmt: skip
        # 6 data
        crit = [m for m in rec["missing"] if m in ("candle delta", "ATR5 (too few closed candles)")]
        live_ok = bool(rec.get("decided_live", True)) or provisional
        dq_ok = not crit and live_ok
        gate(6, "Data quality", dq_ok, "; ".join([*(f"missing {m}" for m in crit),
                                                  *([] if live_ok else ["decided in a catch-up after a restart"])])
             or f"coverage {float(rec['coverage']):.0%}" + (f"; missing {', '.join(rec['missing'])}"
                                                            if rec["missing"] else ""))  # fmt: skip
        # 6b confirmation candle: the candle AFTER the retest must close beyond the band the breakout's way
        # (a cleared trap flag: the candle whose close passed the held-retest test confirms)
        conf_start = (int(cleared["conf_start"]) if cleared is not None
                      else conf_dyn if conf_dyn is not None else int(rec["start"]) + 5)  # fmt: skip
        nxt = next((b for b in closed if int(b["start"]) == conf_start), None)
        pending = (nxt is None or held_wait) and not provisional
        if nxt is not None:
            nc = float(nxt["c"])
            beyond = nc > hi_b if side > 0 else nc < lo_b
            nv, nd = float(nxt.get("v") or 0), (float(nxt["delta"]) if nxt.get("delta_known") else None)
            share = None if nd is None or nv <= 0 else side * nd / nv
            flow_ok = share is not None and share >= CONF_MIN_DELTA_SHARE
            conf_ok = beyond and flow_ok
            verdict_txt = ("beyond the band: accepted" if beyond else "back in / through the band: not confirmed") + (
                "; delta unknown" if share is None else f"; delta {share:+.0%} of its volume"
                + ("" if flow_ok else f" (needs ≥ +{CONF_MIN_DELTA_SHARE:.0%} the break's way)"))  # fmt: skip
            gate(12, "Confirmation candle", conf_ok, f"{str(nxt['t'])[11:16]} closed {nc:.1f} {verdict_txt}")
        elif not provisional:
            gate(12, "Confirmation candle", False, "waiting for the next 5-minute candle to close")
        # 7 risk / reward
        aa = a or 5.0
        entry = float(nxt["c"]) if nxt is not None else c
        if side > 0:
            stop = min(lo_b, float(rec["candle"]["l"]), float(nxt["l"]) if nxt is not None else lo_b) - 0.25 * aa
            opp = sorted(float(z["low"]) for z in all_lv if float(z["low"]) >= entry + 0.5 * aa
                         and str(z.get("id")) != str(rec["level_id"]) and z.get("state") != "RETIRED")  # fmt: skip
        else:
            stop = max(hi_b, float(rec["candle"]["h"]), float(nxt["h"]) if nxt is not None else hi_b)
            stop += 0.25 * aa
            opp = sorted((float(z["high"]) for z in all_lv if float(z["high"]) <= entry - 0.5 * aa
                          and str(z.get("id")) != str(rec["level_id"]) and z.get("state") != "RETIRED"),
                         reverse=True)  # fmt: skip
        target = self._target_for(entry, direction == "BUY", opp, aa)
        risk = abs(entry - stop)
        rr = None if target is None or risk <= 0 else abs(target - entry) / risk
        econ = self._economics(rows, direction, None if target is None else abs(target - entry))
        rr_ok = rr is not None and rr >= RR_MIN and (econ is None or econ.get("edge_ok", False))
        gate(7, "Risk / reward", rr_ok, "no opposing level for a target" if target is None else
             f"R:R {rr:.2f} (min {RR_MIN})" + ("" if econ is None else
                                               f"; option gain {econ['gain_per_lot']:.0f} vs cost "
                                               f"{econ['cost_per_lot']:.0f} per lot"))  # fmt: skip
        # 8 dedup
        active = [s for s in self.signals.values() if s["level_id"] == rec["level_id"] and s["direction"] == direction
                  and s["state"] in ("BUY_CONFIRMED", "SELL_CONFIRMED")]  # fmt: skip
        dup_ok = not active
        gate(8, "Deduplication", dup_ok, "no active signal here" if dup_ok else f"{active[0]['id']} still active")
        gate(9, "Risk controls", True, GATE9_WHY)
        ok = all(g["pass"] for g in gates)
        quality_score = self._setup_score(rec, q, rr, econ, counter, dom, want)
        q_ok = quality_score >= SETUP_MIN
        if ok and not q_ok:
            gates.append({"n": 10, "gate": "Setup quality", "pass": False,
                          "why": f"setup score {quality_score:.0f} below {SETUP_MIN:.0f}"})  # fmt: skip
            ok = False
        only_waiting = pending and all(g["pass"] for g in gates if g["gate"] != "Confirmation candle")
        clearable = brk is not None and "clean" in brk and not brk.get("clean") and not after and not traps
        trap_wait = (
            pending
            and clearable
            and all(g["pass"] for g in gates if g["gate"] not in ("Confirmation candle", "Breakout confirmed, no trap"))
        )
        if only_waiting:
            status = "SETUP DETECTED — WAITING FOR THE CONFIRMATION CANDLE"
        elif trap_wait:
            status = "TRAP FLAG — WAITING TO SEE IF THE RETEST HOLDS"
        elif open_break and not ok:
            status = "BREAKOUT UNCONFIRMED" if "BREAKOUT" in open_break["kind"] else "BREAKDOWN UNCONFIRMED"
        elif any(g["gate"] == "Breakout confirmed, no trap" and not g["pass"] for g in gates):
            status = "NO TRADE — POSSIBLE TRAP / FAKE BREAKOUT"
        elif not ok:
            status = "NO TRADE — INSUFFICIENT CONFIRMATION"
        else:
            status = "WAITING FOR CONFIRMATION" if provisional else f"{direction} CONFIRMED"
        out = {"status": status, "family": fam, "direction": direction, "gates": gates, "role": role,
               "dominance_before": dom, "setup_score": round(quality_score, 1),
               "entry": round(entry, 2), "invalidation": round(stop, 2),
               "target": None if target is None else round(target, 2), "rr": None if rr is None else round(rr, 2),
               "economics": econ, "countertrend": counter, "pending": only_waiting or trap_wait,
               "breakout": None if brk is None else {k: brk.get(k) for k in (
                   "t", "attempt_t", "displacement_atr", "delta_z", "rel_volume", "wick", "cvd_divergence", "clean",
                   "trap_signs")}}  # fmt: skip
        if not out["pending"] and not provisional:  # the learning engine's record (owner 2026-12-21 03:19)
            b0 = brk or {}
            self._cand(fam, str(rec["level_id"]), (nxt or rec)["t"], direction, entry, stop, target, gates, 5,
                       {"disp": b0.get("displacement_atr"), "dz": b0.get("delta_z"), "rvol": b0.get("rvol"),
                        "share": b0.get("conf_delta_share"), "wick": b0.get("wick"), "tier": b0.get("tier"),
                        "disp_min": b0.get("disp_min"), "rr": rr, "q": q, "atr": aa})  # fmt: skip
        if (
            ok
            and not provisional
            and nxt is not None
            and brk is not None
            and self._fast_for(str(rec["level_id"]), brk.get("attempt_t"))
        ):
            out["status"] = "NO TRADE — ALREADY ENTERED ON THE BREAKOUT CANDLE"
            ok = False
        if ok and not provisional and nxt is not None:
            sid = f"{fam}:{rec['level_id']}:{rec['start']}"
            self.signals[sid] = {
                "id": sid, "family": fam, "direction": direction, "level_id": rec["level_id"], "level": rec["level"],
                "band": [lo_b, hi_b], "t": nxt["t"], "touch_t": rec["t"], "entry": out["entry"],
                "invalidation": out["invalidation"],
                "option": self._contract(rows, str(direction), float(out["entry"]), float(out["invalidation"]),  # type: ignore[arg-type]
                                        None if out["target"] is None else float(out["target"])),  # type: ignore[arg-type]
                "target": out["target"],
                "rr": out["rr"], "score": out["setup_score"], "D": rec["D"], "state": f"{direction}_CONFIRMED",
                "history": [{"t": nxt["t"], "state": f"{direction}_CONFIRMED",
                             "why": "clean breakout, retest held, confirmation candle closed beyond the band"}],
                "confidence": "HIGH" if quality_score >= 70 else "MEDIUM",
            }  # fmt: skip
            out["signal_id"] = sid
            self.dirty = True
        return out

    def _pullback(  # noqa: PLR0917
        self, lid: str, lv: Mapping[str, Any], events: Sequence[Mapping[str, Any]], bars: Sequence[Mapping[str, Any]],
        closed: Sequence[Mapping[str, Any]], a: float | None, ctx: Mapping[str, Any],
        targets: Sequence[Mapping[str, Any]], rows: Sequence[Mapping[str, Any]], quality: Mapping[str, Any] | None,
        live_now: bool,
    ) -> dict[str, Any] | None:  # fmt: skip
        """Families E (breakout pullback BUY) / F (breakdown pullback SELL) on 1-minute bars after a CLEAN confirmed
        break; returns what is being watched (shown in the table) or None. A signal is created once per break."""
        brk = next((e for e in reversed(events) if e["kind"] in ("BREAKOUT_CONFIRMED", "BREAKDOWN_CONFIRMED")), None)
        if brk is None:
            return None
        up = brk["kind"] == "BREAKOUT_CONFIRMED"
        fam = "E_BREAKOUT_PULLBACK_BUY" if up else "F_BREAKDOWN_PULLBACK_SELL"
        direction = "BUY" if up else "SELL"
        conf = _ist(brk["t"])
        att = _ist(brk.get("attempt_t"))
        if conf is None or att is None:
            return None
        sid = f"{fam}:{lid}:{brk['t'][11:16]}"
        if self._fast_for(lid, brk.get("attempt_t")):
            return {"family": fam, "status": "ALREADY ENTERED ON THE BREAKOUT CANDLE", "why": []}
        if sid in self.signals:
            return None
        lo_b, hi_b = float(lv["low"]), float(lv["high"])
        edge = hi_b if up else lo_b
        start = conf + dt.timedelta(minutes=5)  # the confirmation candle's close
        undone = [e for e in events if str(e["t"]) > str(brk["t"]) and e["kind"] in (
            ("BREAKDOWN_ATTEMPT", "SWEEP_ABOVE", "FAILED_BREAKOUT") if up
            else ("BREAKOUT_ATTEMPT", "SWEEP_BELOW", "FAILED_BREAKDOWN"))]  # fmt: skip
        if not brk.get("clean"):
            return {"family": fam, "status": "NO TRADE — POSSIBLE TRAP / FAKE BREAKOUT",
                    "why": brk.get("trap_signs") or ["breakout not trap-checked"]}  # fmt: skip
        if undone:
            return None
        imp = [b for b in bars if not b.get("forming") and (t := _ist(b.get("t"))) is not None and att <= t < start]
        after = [b for b in bars if not b.get("forming") and (t := _ist(b.get("t"))) is not None and t >= start]
        if not imp:
            return None
        ext = max(float(b["h"]) for b in imp) if up else min(float(b["l"]) for b in imp)
        # owner 2026-12-21 (phase 2; 17 Dec 11:55): the impulse runs from the breakout's own start (its lowest 1-minute
        # low for a BUY), not from the band's edge — measured from the edge, one ordinary dip read 82 % and cancelled
        edge = min(float(b["l"]) for b in imp) if up else max(float(b["h"]) for b in imp)
        sgn = 1 if up else -1
        pb_i: int | None = None  # the bar that made the pullback's extreme
        deepest = 0.0
        for i, b in enumerate(after):
            t = _ist(b["t"])
            if t is None or t >= start + dt.timedelta(minutes=PB_WINDOW_MIN):
                return {"family": fam, "status": "EXPIRED — NO PULLBACK ENTRY IN 30 MIN",
                        "why": [f"deepest pullback {deepest:.0%} of the impulse"]}  # fmt: skip
            h, lo, c = float(b["h"]), float(b["l"]), float(b["c"])
            if (c < hi_b) if up else (c > lo_b):
                return {"family": fam, "status": "NO TRADE — CLOSED BACK INSIDE THE LEVEL",
                        "why": [f"{b['t'][11:16]} 1-minute close {c:.1f} back in the band"]}  # fmt: skip
            if pb_i is None and ((h > ext) if up else (lo < ext)):
                ext = h if up else lo  # a new extreme before any pullback: the impulse is still running
            span = abs(ext - edge)
            if span <= 0:
                continue
            retr = ((ext - lo) if up else (h - ext)) / span
            deepest = max(deepest, retr)
            if retr > PB_MAX:
                return {"family": fam, "status": "NO TRADE — PULLBACK TOO DEEP",
                        "why": [f"{b['t'][11:16]} retraced {retr:.0%} of the impulse (> {PB_MAX:.0%}): the break is "
                                "failing"]}  # fmt: skip
            if retr >= PB_MIN and (pb_i is None or ((lo < float(after[pb_i]["l"])) if up
                                                    else (h > float(after[pb_i]["h"])))):  # fmt: skip
                pb_i = i
                continue
            if pb_i is None:
                continue
            ref = float(after[pb_i]["h"]) if up else float(after[pb_i]["l"])
            d1 = _f(b.get("delta"))
            if ((c > ref) if up else (c < ref)) and d1 is not None and d1 * sgn > 0:
                # the trigger: resumption past the pullback bar, with flow the breakout's way
                pb_bars = after[:i]
                pv = statistics.fmean(float(x.get("v") or 0) for x in pb_bars) if pb_bars else 0.0
                iv = statistics.fmean(float(x.get("v") or 0) for x in imp)
                aa = a or 5.0
                pext = float(after[pb_i]["l"]) if up else float(after[pb_i]["h"])
                stop = self._stop(pext, up, after[i - 1 : i], aa)
                entry = c
                opp = sorted((float(z["low"]) for z in targets if float(z["low"]) >= entry + 0.5 * aa
                              and str(z.get("id")) != lid), reverse=False) if up else sorted(
                    (float(z["high"]) for z in targets if float(z["high"]) <= entry - 0.5 * aa
                     and str(z.get("id")) != lid), reverse=True)  # fmt: skip
                target = self._target_for(entry, direction == "BUY", opp, aa)
                risk = abs(entry - stop)
                rr = None if target is None or risk <= 0 else abs(target - entry) / risk
                econ = self._economics(rows, direction, None if target is None else abs(target - entry))
                q = float((quality or {}).get("score") or 0.0)
                bias = ctx.get("bias")
                counter = (bias == "BEARISH" and up) or (bias == "BULLISH" and not up)
                gates = [
                    {"n": 11, "gate": "Breakout confirmed, no trap", "pass": True,
                     "why": f"clean break: displacement {brk.get('displacement_atr')} ATR5, delta z "
                            f"{brk.get('delta_z')}, volume {brk.get('rel_volume')}×"},
                    {"n": 13, "gate": "Pullback", "pass": True,
                     "why": f"retraced {deepest:.0%} of the impulse ({PB_MIN:.0%}–{PB_MAX:.0%}), "
                            "held outside the band"},
                    {"n": 14, "gate": "Pullback volume", "pass": pv <= iv,
                     "why": f"pullback volume {pv:.0f}/min vs impulse {iv:.0f}/min"
                            + ("" if pv <= iv else ": selling into the pullback is heavier than the break")},
                    {"n": 15, "gate": "1-minute trigger", "pass": True,
                     "why": f"{b['t'][11:16]} closed {c:.1f} past the pullback bar's {ref:.1f} with delta {d1:+.0f}"},
                    self._entry_pressure_gate(direction, self._contract(rows, direction, entry, stop, target), bars,
                                              str(b["t"])),
                    {"n": 2, "gate": "Valid level", "pass": q >= QUALITY_MIN, "why": f"level quality {q:.0f}"},
                    {"n": 5, "gate": "Context", "pass": not counter and not ctx.get("jump"),
                     "why": f"market bias {bias}" + ("; countertrend" if counter else "")
                            + ("; price jump" if ctx.get("jump") else "")},
                    {"n": 6, "gate": "Data quality", "pass": live_now, "why": "live" if live_now
                     else "decided in a catch-up after a restart"},
                    {"n": 7, "gate": "Risk / reward", "pass": rr is not None and rr >= RR_MIN
                     and (econ is None or bool(econ.get("edge_ok"))),
                     "why": "no opposing level for a target" if rr is None else f"R:R {rr:.2f} (min {RR_MIN})"},
                    {"n": 9, "gate": "Risk controls", "pass": True,
                     "why": GATE9_WHY},
                ]  # fmt: skip
                self._cand(fam, lid, b["t"], direction, entry, stop, target, gates, 1, {"rr": rr, "q": q, "atr": aa})
                if not all(g["pass"] for g in gates):
                    return {"family": fam, "status": "NO TRADE — INSUFFICIENT CONFIRMATION", "gates": gates,
                            "why": [g["why"] for g in gates if not g["pass"]]}  # fmt: skip
                self.signals[sid] = {
                    "id": sid, "family": fam, "direction": direction, "level_id": lid, "level": float(lv["price"]),
                    "band": [lo_b, hi_b], "t": b["t"], "entry": round(entry, 2), "invalidation": round(stop, 2),
                    "option": self._contract(rows, direction, entry, stop, target),
                    "target": None if target is None else round(target, 2), "rr": None if rr is None else round(rr, 2),
                    "score": round(min(100.0, 50 + 10 * (rr or 0) + (q - 40) / 2), 1), "D": 0.0,
                    "state": f"{direction}_CONFIRMED", "confidence": "MEDIUM", "gates": gates,
                    "history": [{"t": b["t"], "state": f"{direction}_CONFIRMED",
                                 "why": f"clean break, {deepest:.0%} pullback, 1-minute resumption"}],
                }  # fmt: skip
                self.dirty = True
                return {"family": fam, "status": f"{direction} CONFIRMED", "signal_id": sid}
        return {"family": fam, "status": "WATCHING THE 1-MINUTE PULLBACK" if pb_i is None
                else "PULLBACK IN THE ZONE — WAITING FOR THE 1-MINUTE TRIGGER",
                "why": [f"impulse {abs(ext - edge):.1f} pts; deepest pullback {deepest:.0%} "
                        f"(entry zone {PB_MIN:.0%}–{PB_MAX:.0%})"]}  # fmt: skip

    def _buildups(
        self, now: dt.datetime, lv_by: Mapping[str, Mapping[str, Any]], closed: Sequence[Mapping[str, Any]],
        a: float | None, bars: Sequence[Mapping[str, Any]],
    ) -> None:  # fmt: skip
        """Once a minute: the build-up score (engine/ind/buildup.py) of each level for a break away from the price,
        kept on the level row, copied onto every signal at its creation and recorded per minute
        (``buildup_<date>.jsonl``). Display / recording only: no gate reads it."""
        minute = now.strftime("%H:%M")
        if minute == self._bu_min or not closed:
            return
        self._bu_min = minute
        last = float((bars[-1] if bars else closed[-1])["c"])
        atr = a or range5(closed) or 5.0
        ofi_sc = statistics.median(self.ofi_abs) if len(self.ofi_abs) >= 10 else None
        rec: dict[str, Any] = {}
        for lid, lv in lv_by.items():
            if lv.get("state") == "UNLISTED":
                continue
            up = last < float(lv["price"])
            feats = self.buildup_calc.features(lv, up, closed, atr, self.rows_at, self.samples, self.stacked_seen,
                                               self.desk_at, self.chain_clean, now, ofi_sc)  # fmt: skip
            if not feats:
                continue
            bu = self.buildup_calc.score(feats) | {"direction": "BUY" if up else "SELL", "t": now.isoformat()}
            self.buildup[lid] = bu
            rec[lid] = {"d": bu["direction"], "s": bu["score"], "agree": bu["agree"], "ok": bu["eligible"],
                        "f": {f: x["score"] for f, x in bu["families"].items()}}  # fmt: skip
        for sg_ in self.signals.values():
            if "buildup" not in sg_:
                sg_["buildup"] = self.buildup.get(str(sg_.get("level_id")))
            if "regime" not in sg_:  # phase 2: recorded with every signal so grading can split by it later
                st = _ist(sg_.get("t"))
                hm = "" if st is None else st.strftime("%H:%M")
                sg_["regime"] = {"time": "OPEN_15" if hm < "09:30" else "LAST_30" if hm >= "15:00" else "MID",
                                 "expiry_day": bool(self.day_ctx.get("expiry_day")),
                                 "day_type": (self.day_ctx.get("day_type") or None)}  # fmt: skip
        if self.path is not None and self.cands:  # the learning engine's candidates of the day (rewritten whole)
            try:
                cp = self.path.with_name(f"candidates_{now.date().isoformat()}.json")
                if not self._cands_loaded:  # a restart keeps the morning's candidates
                    self._cands_loaded = True
                    if cp.exists():
                        old = {
                            f"{c['family']}:{c['level_id']}:{str(c['t'])[11:16]}": c for c in json.loads(cp.read_text())
                        }
                        self.cands = old | self.cands
                tmp = cp.with_suffix(".tmp")
                tmp.write_text(json.dumps(list(self.cands.values()), default=str))
                tmp.replace(cp)
            except (OSError, ValueError, KeyError):
                log.debug("candidates not written", exc_info=True)
        if self.path is not None and rec:
            try:
                with self.path.with_name(f"buildup_{now.date().isoformat()}.jsonl").open("a") as fh:
                    fh.write(json.dumps({"t": now.isoformat(timespec="seconds"), "levels": rec,
                                         "chain": None if self.chain_clean is None else self.chain_clean.summary()})
                             + "\n")  # fmt: skip
            except OSError:
                log.debug("build-up record not written", exc_info=True)

    def _cand(  # noqa: PLR0917
        self, fam: str | None, lid: str, t: Any, direction: str | None, entry: float | None, stop: float | None,
        target: float | None, gates: Sequence[Mapping[str, Any]], bar_min: int, m: Mapping[str, Any],
    ) -> None:  # fmt: skip
        """The learning engine's record of one setup evaluation (agents/strategy_learner.py, owner 2026-12-21 03:19):
        its numbers (``m``), entry / stop / target, whether every gate passed, and the failed reasons the learner
        cannot tune (context, data, pressure, structure …) — a candidate with any of those is never re-admitted."""
        if fam is None or entry is None or stop is None:
            return
        untuned = []
        for g in gates:
            if g.get("pass"):
                continue
            for part in (x.strip() for x in str(g.get("why") or "").split(";") if x.strip()):
                if not any(k in part for k in TUNABLE_KEYS):
                    untuned.append(f"{g.get('n')}:{part[:60]}")
        self.cands[f"{fam}:{lid}:{str(t)[11:16]}"] = {
            "family": fam, "level_id": lid, "t": str(t), "bar_min": bar_min, "direction": direction,
            "entry": round(float(entry), 2), "stop": round(float(stop), 2),
            "target": None if target is None else round(float(target), 2),
            "passed": all(g.get("pass") for g in gates), "untuned": untuned,
            "m": {k: (round(float(v), 4) if isinstance(v, (int, float)) and not isinstance(v, bool) else v)
                  for k, v in [*m.items(), ("stop_buf", STOP_BUFFER_ATR)] if v is not None},
        }  # fmt: skip

    def _bu_confirm(self, lid: str, up: bool) -> bool:
        """Whether the evidence layer's order-book or options family agrees (score ≥ 0.2) with a break this way."""
        bu = self.buildup.get(lid) or {}
        sg = 1.0 if bu.get("direction") == ("BUY" if up else "SELL") else -1.0
        return any(float(((bu.get("families") or {}).get(f) or {}).get("score") or 0.0) * sg >= 0.2
                   for f in ("liquidity", "options"))  # fmt: skip

    @staticmethod
    def _stop(ext: float, up: bool, prevs: Sequence[Mapping[str, Any]], aa: float) -> float:
        """The stop (owner 2026-12-21 03:19): beyond the setup's extreme and the previous candle's low (high for a
        SELL), plus STOP_BUFFER_ATR · ATR5."""
        lows = [float(p["l"] if up else p["h"]) for p in prevs if p.get("l" if up else "h") is not None]
        e = min([ext, *lows]) if up else max([ext, *lows])
        return e - STOP_BUFFER_ATR * aa if up else e + STOP_BUFFER_ATR * aa

    def _target_for(self, entry: float, up: bool, opp: Sequence[float], aa: float) -> float | None:
        """The trade's target: the nearest valid opposing level; with none (owner 2026-12-20 23:48: never reject a
        trade for want of a level), the day's projected high / low at p80 (engine/ind/expected_range.py) when it is
        at least 0.5 ATR5 beyond the entry, else a measured move of 2 ATR5. R:R ≥ RR_MIN still applies to it."""
        if opp:
            return float(opp[0])
        sg = 1.0 if up else -1.0
        proj = _f((self.expected or {}).get("proj_high_p80" if up else "proj_low_p80"))
        if proj is not None and (proj - entry) * sg >= 0.5 * aa:
            return round(proj, 1)
        return round(entry + sg * 2.0 * aa, 1)

    def _rejection_check(
        self, closed: Sequence[Mapping[str, Any]], rec: Mapping[str, Any], side: int, lo_b: float, hi_b: float,
    ) -> dict[str, Any]:  # fmt: skip
        """Is the rejection at the level held — judged on EVERY candle after the touch, not one (owner 2026-12-21
        00:08: "the analysis should be dynamic, just like markets are").

        The touch candle must leave a wick into the band ≥ REJ_MIN_WICK of its range and close on the defended side.
        Then each candle j of the next HELD_RETEST_WINDOW is tried in turn, while every candle so far has held (no close
        through the band): the first j at which (a) j closes beyond the band the defender's way with delta ≥
        CONF_MIN_DELTA_SHARE of its volume, (b) the summed delta of the touch … j, as z = Σdelta / (σ·√n), is ≥
        TRAP_MIN_DELTA_Z the defender's way and (c) RVol ≥ TRAP_MIN_RVOL on one of them, confirms; the entry is j's
        close. Returns {"held", "waiting", "conf_start", "candles_after_touch", "signs"}."""
        i = next((k for k, b in enumerate(closed) if int(b["start"]) == int(rec["start"])), None)
        if i is None:
            return {"held": False, "waiting": False, "signs": ["touch candle not found"]}
        x = closed[i]
        o, h, lo, c = (float(x[k]) for k in ("o", "h", "l", "c"))
        rng = h - lo
        wick = 0.0 if rng <= 0 else ((min(o, c) - lo) if side > 0 else (h - max(o, c))) / rng
        base: list[str] = []
        if wick < REJ_MIN_WICK:
            base.append(f"no rejection wick ({wick:.0%} of the touch candle, min {REJ_MIN_WICK:.0%})")
        if (side > 0 and c < lo_b) or (side < 0 and c > hi_b):
            base.append("the touch candle closed through the band")
        if base:
            return {"held": False, "waiting": False, "signs": base}
        prior = [float(b["delta"]) for b in closed[max(0, i - 24) : i] if b.get("delta_known")]
        scale = 1.4826 * statistics.median([abs(d) for d in prior]) if len(prior) >= 3 else None
        last: list[str] = []
        for j in range(i + 1, min(i + 1 + HELD_RETEST_WINDOW, len(closed))):
            cj = float(closed[j]["c"])
            if (side > 0 and cj < lo_b) or (side < 0 and cj > hi_b):
                return {"held": False, "waiting": False,
                        "signs": [f"{str(closed[j]['t'])[11:16]} closed through the band", *last]}  # fmt: skip
            run = closed[i : j + 1]
            kn = [b for b in run if b.get("delta_known")]
            dz = (
                None
                if not scale or not kn
                else side * sum(float(b["delta"]) for b in kn) / (scale * math.sqrt(len(kn)))
            )
            rv = [r for r in (rvol_of((b,), self.vol_slots) for b in run) if r is not None]
            v, d = float(closed[j].get("v") or 0), closed[j].get("delta")
            share = None if d is None or not closed[j].get("delta_known") or v <= 0 else side * float(d) / v
            beyond = cj > hi_b if side > 0 else cj < lo_b
            signs = []
            if not beyond:
                signs.append(f"{str(closed[j]['t'])[11:16]} has not closed beyond the band")
            elif share is None or share < CONF_MIN_DELTA_SHARE:
                signs.append(
                    f"{str(closed[j]['t'])[11:16]} delta "
                    f"{'unknown' if share is None else f'{share:+.0%}'} (needs ≥ +{CONF_MIN_DELTA_SHARE:.0%})"
                )
            if dz is None:
                signs.append("delta unknown")
            elif dz < TRAP_MIN_DELTA_Z:
                signs.append(f"no defending flow over {len(run)} candles (delta z {dz:+.2f}, min +{TRAP_MIN_DELTA_Z})")
            if rv and max(rv) < TRAP_MIN_RVOL:
                signs.append(f"low relative volume (RVol {max(rv):.2f}× usual for this time, min {TRAP_MIN_RVOL})")
            if not signs:
                return {"held": True, "waiting": False, "conf_start": int(closed[j]["start"]),
                        "candles_after_touch": j - i, "signs": []}  # fmt: skip
            last = signs
        if i + HELD_RETEST_WINDOW >= len(closed):
            return {"held": False, "waiting": True, "signs": last or ["waiting for the candles after the touch"]}
        return {"held": False, "waiting": False, "signs": last}

    @staticmethod
    def _dyn_confirm(
        closed: Sequence[Mapping[str, Any]], rec: Mapping[str, Any], side: int, lo_b: float, hi_b: float
    ) -> dict[str, Any]:
        """The breakout-retest's confirmation candle, judged dynamically (owner 2026-12-21, phase 2): the first of the
        next HELD_RETEST_WINDOW candles that closes beyond the band the break's way with delta ≥ CONF_MIN_DELTA_SHARE
        of its volume, while no candle before it closed back through the band. Returns its start, or ``waiting``
        while the window is open, or neither (then gate 12 judges the candle after the retest, as before)."""
        i = next((k for k, b in enumerate(closed) if int(b["start"]) == int(rec["start"])), None)
        if i is None:
            return {"conf_start": None, "waiting": False}
        for j in range(i + 1, min(i + 1 + HELD_RETEST_WINDOW, len(closed))):
            b = closed[j]
            c = float(b["c"])
            if (side > 0 and c < lo_b) or (side < 0 and c > hi_b):
                return {"conf_start": None, "waiting": False}
            v = float(b.get("v") or 0)
            share = None if not b.get("delta_known") or v <= 0 else side * float(b["delta"]) / v
            if ((c > hi_b) if side > 0 else (c < lo_b)) and share is not None and share >= CONF_MIN_DELTA_SHARE:
                return {"conf_start": int(b["start"]), "waiting": False}
        return {"conf_start": None, "waiting": i + HELD_RETEST_WINDOW >= len(closed)}

    def _held_retest(
        self, closed: Sequence[Mapping[str, Any]], t: str, up: bool, lo_b: float, hi_b: float
    ) -> dict[str, Any] | None:
        """The anti-trap test applied to a retest candle (as the attempt) with each of the next HELD_RETEST_WINDOW
        candles (as the confirmation), owner 2026-12-19 21:25: the first candle that passes clears the flag, as long
        as every candle up to it has held beyond the band. A candle closing back inside / through the band ends it.
        Returns the passing check (with ``conf_start`` / ``conf_t``), ``{"clean": False, "waiting": True}`` while the
        window is still open, the last failed check when it is over, or None before the first candle closes."""
        i = next((k for k, b in enumerate(closed) if str(b.get("t")) == t), None)
        if i is None or i + 1 >= len(closed):
            return None
        last: dict[str, Any] | None = None
        for j in range(i + 1, min(i + 1 + HELD_RETEST_WINDOW, len(closed))):
            cj = float(closed[j]["c"])
            if not (cj > hi_b if up else cj < lo_b):
                return {**(last or {}), "clean": False, "held": False, "why": f"{str(closed[j]['t'])[11:16]} closed "
                        "back inside / through the band"}  # fmt: skip
            chk = self._trap_check(closed, i, j, up, lo_b, hi_b, self.vol_slots, run=True)
            if chk.get("clean"):
                return {**chk, "conf_start": int(closed[j]["start"]), "conf_t": str(closed[j]["t"]),
                        "candles_after_retest": j - i}  # fmt: skip
            last = chk
        if i + HELD_RETEST_WINDOW >= len(closed):
            return {**(last or {}), "clean": False, "waiting": True}
        return last

    def _fast_for(self, lid: str, attempt_t: Any) -> bool:
        """Whether a fast-entry signal was already taken for this level's break (one entry per break)."""
        tag = str(attempt_t or "")[11:16]
        return bool(tag) and any(
            str(x.get("family", "")).startswith(("I_", "J_", "M_", "N_", "O_", "P_")) and str(x.get("level_id")) == lid
            and str(x.get("attempt_t", ""))[11:16] == tag for x in self.signals.values()
        )  # fmt: skip

    @staticmethod
    def _fast_check(  # noqa: PLR0917
        closed: Sequence[Mapping[str, Any]], i: int, up: bool, lo_b: float, hi_b: float,
        slots: Mapping[str, float] | None,
    ) -> dict[str, Any]:  # fmt: skip
        """The breakout candle alone (owner 2026-12-18 11:40): close ≥ 0.5 ATR5 beyond the band, delta z ≥ 1.0 and
        delta ≥ 10 % of its volume the break's way, RVol ≥ the breakout limit, a close in the top (bottom) quarter of
        its range, and no CVD divergence. Each failure is a named sign."""
        x = closed[i]
        aa = range5(closed[: i + 1]) or 5.0
        sgn = 1 if up else -1
        o, h, lo, c, v = (float(x[k]) for k in ("o", "h", "l", "c", "v"))
        d = float(x["delta"]) if x.get("delta_known") else None
        disp = ((c - hi_b) if up else (lo_b - c)) / aa
        prior = [float(y["delta"]) for y in closed[max(0, i - 24) : i] if y.get("delta_known")]
        scale = 1.4826 * statistics.median([abs(y) for y in prior]) if len(prior) >= 3 else None
        dz = None if d is None or not scale else sgn * d / scale
        share = None if d is None or v <= 0 else sgn * d / v
        rvol = rvol_of((x,), slots)
        if rvol is None:
            vols = [float(y.get("v") or 0) for y in closed[max(0, i - 12) : i]]
            med = statistics.median(vols) if len(vols) >= 3 else 0.0
            rvol_txt, rv_ok = ("recent-median volume", med > 0 and v / med >= TRAP_MIN_REL_VOLUME)
        else:
            rvol_txt, rv_ok = (f"RVol {rvol:.2f}", rvol >= TRAP_MIN_RVOL)
        loc = ((c - lo) if up else (h - c)) / max(h - lo, 1e-9)
        ext = [float(y["h"] if up else y["l"]) for y in closed[max(0, i - 12) : i]]
        new_ext = bool(ext) and ((h > max(ext)) if up else (lo < min(ext)))
        d3 = [float(y["delta"]) for y in closed[max(0, i - 2) : i + 1] if y.get("delta_known")]
        div = new_ext and bool(d3) and sgn * sum(d3) <= 0
        signs = []
        if disp < FAST_MIN_DISP_ATR:
            signs.append(f"closed only {disp:.2f} ATR5 beyond the band (fast entry needs {FAST_MIN_DISP_ATR})")
        if dz is None or dz < FAST_MIN_DELTA_Z:
            signs.append("delta unknown" if dz is None else f"delta z {dz:+.2f} (needs ≥ {FAST_MIN_DELTA_Z})")
        if share is None or share < FAST_MIN_DELTA_SHARE:
            signs.append("delta share unknown" if share is None else
                         f"delta {share:+.0%} of volume (needs ≥ +{FAST_MIN_DELTA_SHARE:.0%})")  # fmt: skip
        if not rv_ok:
            signs.append(f"low participation ({rvol_txt}; needs ≥ {TRAP_MIN_RVOL})")
        if loc < FAST_MIN_CLOSE_LOC:
            signs.append(f"closed {loc:.0%} up its range (needs ≥ {FAST_MIN_CLOSE_LOC:.0%})" if up
                         else f"closed {loc:.0%} down its range (needs ≥ {FAST_MIN_CLOSE_LOC:.0%})")  # fmt: skip
        if div:
            signs.append("CVD divergence: a new extreme without the flow behind it")
        return {"clean": not signs, "signs": signs, "displacement_atr": round(disp, 2),
                "delta_z": None if dz is None else round(dz, 2), "delta_share": None if share is None else round(
                    share, 3), "rvol": None if rvol is None else round(rvol, 2), "close_loc": round(loc, 2),
                "open": o}  # fmt: skip

    def _fast(  # noqa: PLR0917
        self, lid: str, lv: Mapping[str, Any], events: Sequence[Mapping[str, Any]],
        closed: Sequence[Mapping[str, Any]], ctx: Mapping[str, Any], targets: Sequence[Mapping[str, Any]],
        rows: Sequence[Mapping[str, Any]], quality: Mapping[str, Any] | None, live_now: bool,
        bars: Sequence[Mapping[str, Any]] = (),
    ) -> dict[str, Any] | None:  # fmt: skip
        """Families I (fast breakout BUY) / J (fast breakdown SELL), owner 2026-12-18 11:40: the entry at the close of
        the breakout candle when that candle alone is clean (``_fast_check``), else at the close of the confirmation
        candle when the confirmed break passes the anti-trap test. Only on the candle that just closed (no late
        entry); stop = the band's far side ∓ 0.1 ATR5; the same quality / context / live-data / R:R ≥ 1.5 gates.
        One entry per break; the retest (C/D) and pullback (E/F) entries then stand aside for that break."""
        if not closed:
            return None
        att = next((e for e in reversed(events) if e["kind"] in ("BREAKOUT_ATTEMPT", "BREAKDOWN_ATTEMPT")), None)
        if att is None:
            return None
        up = att["kind"] == "BREAKOUT_ATTEMPT"
        fam = "I_FAST_BREAKOUT_BUY" if up else "J_FAST_BREAKDOWN_SELL"
        direction = "BUY" if up else "SELL"
        if self._fast_for(lid, att["t"]):
            return {"family": fam, "status": f"{direction} TAKEN ON THE BREAKOUT", "why": []}
        last = str(closed[-1]["t"])
        idx = {str(b["t"]): i for i, b in enumerate(closed)}
        lo_b, hi_b = float(lv["low"]), float(lv["high"])
        conf = next((e for e in events if e["kind"] == ("BREAKOUT_CONFIRMED" if up else "BREAKDOWN_CONFIRMED")
                     and str(e.get("attempt_t")) == str(att["t"])), None)  # fmt: skip
        if str(att["t"]) == last:
            chk = self._fast_check(closed, idx[last], up, lo_b, hi_b, self.vol_slots)
            trigger, clean, signs = "BREAKOUT CANDLE", bool(chk["clean"]), list(chk["signs"])
        elif conf is not None and str(conf["t"]) == last:
            chk = {k: conf.get(k) for k in ("displacement_atr", "delta_z", "rvol", "conf_delta_share")}
            trigger, clean, signs = "CONFIRMATION CANDLE", bool(conf.get("clean")), list(conf.get("trap_signs") or [])
        else:
            return None  # only the candle that just closed can be the entry: no late chasing
        cf = closed[-1]
        aa = range5(closed) or 5.0
        entry = float(cf["c"])
        stop = self._stop(lo_b if up else hi_b, up, closed[-2:-1], aa)
        opp = sorted(float(z["low"]) for z in targets if float(z["low"]) >= entry + 0.5 * aa
                      and str(z.get("id")) != lid) if up else sorted(
            (float(z["high"]) for z in targets if float(z["high"]) <= entry - 0.5 * aa
             and str(z.get("id")) != lid), reverse=True)  # fmt: skip
        target = self._target_for(entry, direction == "BUY", opp, aa)
        risk = abs(entry - stop)
        rr = None if target is None or risk <= 0 else abs(target - entry) / risk
        econ = self._economics(rows, direction, None if target is None else abs(target - entry))
        q = float((quality or {}).get("score") or 0.0)
        bias = ctx.get("bias")
        counter = (bias == "BEARISH" and up) or (bias == "BULLISH" and not up)
        cf_t = _ist(cf["t"])
        last_min = None if cf_t is None else cf_t + dt.timedelta(minutes=4)
        pgate = (
            self._entry_pressure_gate(
                direction, self._contract(rows, direction, entry, stop, target), bars, last_min.isoformat()
            )
            if bars and last_min is not None
            else {"n": 18, "gate": "1-minute pressure", "pass": True, "why": "no 1-minute bars: not judged"}
        )
        gates = [
            pgate,
            {"n": 17, "gate": f"Clean {trigger.lower()}", "pass": clean,
             "why": "; ".join(signs) or ", ".join(f"{k} {v}" for k, v in chk.items() if k != "open" and v is not None)},
            {"n": 2, "gate": "Valid level", "pass": q >= QUALITY_MIN, "why": f"level quality {q:.0f}"},
            {"n": 5, "gate": "Context", "pass": not counter and not ctx.get("jump"),
             "why": f"market bias {bias}" + ("; countertrend" if counter else "")},
            {"n": 6, "gate": "Data quality", "pass": live_now,
             "why": "live" if live_now else "decided in a catch-up after a restart"},
            {"n": 7, "gate": "Risk / reward", "pass": rr is not None and rr >= RR_MIN
             and (econ is None or bool(econ.get("edge_ok"))),
             "why": "no opposing level for a target" if rr is None else f"R:R {rr:.2f} (min {RR_MIN})"},
            {"n": 9, "gate": "Risk controls", "pass": True,
             "why": GATE9_WHY},
        ]  # fmt: skip
        self._cand(
            fam,
            lid,
            cf["t"],
            direction,
            entry,
            stop,
            target,
            gates,
            5,
            {
                "disp": chk.get("displacement_atr"),
                "dz": chk.get("delta_z"),
                "rvol": chk.get("rvol"),
                "share": chk.get("conf_delta_share"),
                "rr": rr,
                "q": q,
                "atr": aa,
            },
        )
        if not all(g["pass"] for g in gates):
            return {"family": fam, "status": f"NO FAST ENTRY ON THE {trigger}", "gates": gates,
                    "why": [g["why"] for g in gates if not g["pass"]]}  # fmt: skip
        sid = f"{fam}:{lid}:{str(att['t'])[11:16]}"
        option = self._contract(rows, direction, entry, stop, target)
        self.signals[sid] = {
            "id": sid, "family": fam, "direction": direction, "level_id": lid, "level": float(lv["price"]),
            "band": [lo_b, hi_b], "t": cf["t"], "attempt_t": att["t"], "trigger": trigger,
            "entry": round(entry, 2), "invalidation": round(stop, 2), "option": option,
            "target": None if target is None else round(target, 2), "rr": None if rr is None else round(rr, 2),
            "score": round(min(100.0, 50 + 10 * (rr or 0) + (q - 40) / 2), 1), "D": 0.0,
            "state": f"{direction}_CONFIRMED", "confidence": "MEDIUM", "gates": gates,
            "history": [{"t": cf["t"], "state": f"{direction}_CONFIRMED", "price": round(entry, 2),
                         "why": f"fast entry at the close of the {trigger.lower()}", "option": option}],
        }  # fmt: skip
        self.dirty = True
        return {"family": fam, "status": f"{direction} CONFIRMED", "signal_id": sid}

    def _early(  # noqa: PLR0917
        self, lid: str, lv: Mapping[str, Any], events: Sequence[Mapping[str, Any]],
        closed: Sequence[Mapping[str, Any]], ctx: Mapping[str, Any], targets: Sequence[Mapping[str, Any]],
        rows: Sequence[Mapping[str, Any]], quality: Mapping[str, Any] | None, live_now: bool,
        bars: Sequence[Mapping[str, Any]] = (),
    ) -> dict[str, Any] | None:  # fmt: skip
        """Families M (early breakout BUY) / N (early breakdown SELL), owner 2026-12-21 00:59: judge the fresh 5-minute
        breakout candle on its own, then enter on one of the next five 1-minute bars at a better price.

        Armed when the breakout candle that just closed passes, alone, the breakout's limits: a close ≥ 0.3 ATR5
        beyond the band, delta ≥ +5 % of its volume and delta z ≥ EARLY_MIN_DELTA_Z the break's way, RVol ≥ 1.1, a wick
        back toward the level < 50 %, no CVD divergence; plus level quality, context and live data. Then, on the
        1-minute bars until the next 5-minute close, the first of:
        * RETRACEMENT — the bar dips into the zone between the band and the middle of the breakout candle's body and
          closes back the break's way (a green bar, or a close in the top half of its range; mirrored for SELL) with
          1-minute delta ≥ 0 the break's way: entry at its close, stop the dip's extreme ∓ 0.1 ATR5;
        * DIRECTIONAL — the bar closes beyond the breakout candle's extreme with delta ≥ +5 % of its volume, no more
          than EARLY_MAX_CHASE_ATR beyond the breakout close: entry at its close, stop the band's far side ∓ 0.1 ATR5;
        each with the 1-minute pressure gate and R:R ≥ RR_MIN. A 1-minute close back inside the band cancels it.
        One entry per break across M/N, I/J (and the C/D / E/F entries stand aside for that break)."""
        att = next((e for e in reversed(events) if e["kind"] in ("BREAKOUT_ATTEMPT", "BREAKDOWN_ATTEMPT")), None)
        if att is None or not closed:
            return None
        up = att["kind"] == "BREAKOUT_ATTEMPT"
        fam = "M_EARLY_BREAKOUT_BUY" if up else "N_EARLY_BREAKDOWN_SELL"
        direction = "BUY" if up else "SELL"
        sgn = 1 if up else -1
        i = next((k for k, b in enumerate(closed) if str(b["t"]) == str(att["t"])), None)
        t_att = _ist(att["t"])
        if i is None or t_att is None:
            return None
        if self._fast_for(lid, att["t"]):
            taken = next((x for x in self.signals.values() if str(x.get("level_id")) == lid
                          and str(x.get("attempt_t", ""))[11:16] == str(att["t"])[11:16]), None)  # fmt: skip
            return None if taken is None or not str(taken["family"]).startswith(("M_", "N_")) else {
                "family": fam, "status": f"{direction} TAKEN EARLY", "signal_id": taken["id"]}  # fmt: skip
        w0 = t_att + dt.timedelta(minutes=5)
        w1 = w0 + dt.timedelta(minutes=EARLY_WINDOW_MIN)
        if i < len(closed) - 2 or (i == len(closed) - 2 and (_ist(closed[-1]["t"]) or w0) >= w0 + dt.timedelta(
                minutes=EARLY_WINDOW_MIN)):  # fmt: skip
            return None  # the window is over: the other entries carry on
        lo_b, hi_b = float(lv["low"]), float(lv["high"])
        x = closed[i]
        o5, h5, l5, c5 = (float(x[k]) for k in ("o", "h", "l", "c"))
        aa = range5(closed[: i + 1]) or 5.0
        chk = self._trap_check(
            closed, i, i, up, lo_b, hi_b, self.vol_slots, run=True, confirm=self._bu_confirm(lid, up)
        )
        signs = list(chk["trap_signs"])
        dz = chk.get("delta_z")
        if dz is not None and dz < EARLY_MIN_DELTA_Z and not any("aggressive flow" in z for z in signs):
            signs.append(f"breakout candle delta z {dz:+.2f} (min +{EARLY_MIN_DELTA_Z})")
        signs = [z.replace("confirmation candle", "breakout candle") for z in signs]
        q = float((quality or {}).get("score") or 0.0)
        bias = ctx.get("bias")
        counter = (bias == "BEARISH" and up) or (bias == "BULLISH" and not up)
        armed = [
            {"n": 21, "gate": "Sound breakout candle", "pass": not signs,
             "why": "; ".join(signs) or ", ".join(f"{k} {chk.get(k)}" for k in (
                 "displacement_atr", "delta_z", "rvol", "conf_delta_share", "wick"))},
            {"n": 2, "gate": "Valid level", "pass": q >= QUALITY_MIN, "why": f"level quality {q:.0f}"},
            {"n": 5, "gate": "Context", "pass": not counter and not ctx.get("jump"),
             "why": f"market bias {bias}" + ("; countertrend" if counter else "")},
            {"n": 6, "gate": "Data quality", "pass": live_now,
             "why": "live" if live_now else "decided in a catch-up after a restart"},
        ]  # fmt: skip
        if not all(g["pass"] for g in armed):
            return {"family": fam, "status": "NO EARLY ENTRY — BREAKOUT CANDLE NOT SOUND ENOUGH", "gates": armed,
                    "why": [g["why"] for g in armed if not g["pass"]]}  # fmt: skip
        mid = (o5 + c5) / 2
        zone = max(hi_b, mid) if up else min(lo_b, mid)  # how far back a 1-minute dip may come: band … body middle
        mins = [b for b in bars if not b.get("forming") and (t := _ist(b.get("t"))) is not None and w0 <= t < w1]
        why: list[str] = []
        prev_b: Mapping[str, Any] | None = None
        for b in mins:
            o, h, lo, c = (float(b[k]) for k in ("o", "h", "l", "c"))
            if (c < hi_b) if up else (c > lo_b):
                return {"family": fam, "status": "NO EARLY ENTRY — CLOSED BACK INSIDE THE LEVEL", "gates": armed,
                        "why": [f"{str(b['t'])[11:16]} 1-minute close {c:.1f} back in the band"]}  # fmt: skip
            d1, v1 = _f(b.get("delta")), float(b.get("v") or 0)
            share = None if d1 is None or v1 <= 0 else sgn * d1 / v1
            rng = max(h - lo, 1e-9)
            dipped = lo <= zone if up else h >= zone
            back = (c > o or (c - lo) / rng >= 0.5) if up else (c < o or (h - c) / rng >= 0.5)
            retr = dipped and back and d1 is not None and sgn * d1 >= 0
            dirn = (
                ((c > h5) if up else (c < l5))
                and share is not None
                and share >= CONF_MIN_DELTA_SHARE
                and sgn * (c - c5) <= EARLY_MAX_CHASE_ATR * aa
            )
            pb_, prev_b = prev_b, b
            if not (retr or dirn):
                continue
            trig = "RETRACEMENT" if retr else "DIRECTIONAL"
            entry = c
            stop = self._stop((lo if retr else lo_b) if up else (h if retr else hi_b), up,
                              [] if pb_ is None else [pb_], aa)  # fmt: skip
            opp = sorted(float(z["low"]) for z in targets if float(z["low"]) >= entry + 0.5 * aa
                          and str(z.get("id")) != lid) if up else sorted(
                (float(z["high"]) for z in targets if float(z["high"]) <= entry - 0.5 * aa
                 and str(z.get("id")) != lid), reverse=True)  # fmt: skip
            target = self._target_for(entry, up, opp, aa)
            risk = abs(entry - stop)
            rr = None if target is None or risk <= 0 else abs(target - entry) / risk
            econ = self._economics(rows, direction, None if target is None else abs(target - entry))
            option = self._contract(rows, direction, entry, stop, target)
            pg = self._entry_pressure_gate(direction, option, bars, str(b["t"]))
            g7 = {"n": 7, "gate": "Risk / reward", "pass": rr is not None and rr >= RR_MIN
                  and (econ is None or bool(econ.get("edge_ok"))),
                  "why": "no target" if rr is None else f"R:R {rr:.2f} (min {RR_MIN})"}  # fmt: skip
            g22 = {"n": 22, "gate": "1-minute entry", "pass": True,
                   "why": f"{trig.lower()} on {str(b['t'])[11:16]}: close {c:.1f}, delta "
                   f"{'?' if share is None else f'{share:+.0%}'}"}  # fmt: skip
            gates = [*armed, g22, pg, g7, {"n": 9, "gate": "Risk controls", "pass": True, "why": GATE9_WHY}]
            self._cand(fam, lid, b["t"], direction, entry, stop, target, gates, 1,
                       {"disp": chk.get("displacement_atr"), "dz": chk.get("delta_z"), "rvol": chk.get("rvol"),
                        "share": chk.get("conf_delta_share"), "wick": chk.get("wick"), "tier": chk.get("tier"),
                        "disp_min": chk.get("disp_min"), "rr": rr, "q": q, "atr": aa})  # fmt: skip
            if not (pg["pass"] and g7["pass"]):
                why = [f"{str(b['t'])[11:16]} {trig.lower()}: " + "; ".join(
                    str(g["why"]) for g in (pg, g7) if not g["pass"])]  # fmt: skip
                continue
            sid = f"{fam}:{lid}:{str(att['t'])[11:16]}"
            self.signals[sid] = {
                "id": sid, "family": fam, "direction": direction, "level_id": lid, "level": float(lv["price"]),
                "band": [lo_b, hi_b], "t": b["t"], "attempt_t": att["t"], "trigger": trig,
                "entry": round(entry, 2), "invalidation": round(stop, 2), "option": option,
                "target": None if target is None else round(target, 2), "rr": None if rr is None else round(rr, 2),
                "score": round(min(100.0, 50 + 10 * (rr or 0) + (q - 40) / 2), 1), "D": 0.0,
                "state": f"{direction}_CONFIRMED", "confidence": "MEDIUM", "gates": gates,
                "history": [{"t": b["t"], "state": f"{direction}_CONFIRMED", "price": round(entry, 2),
                             "why": f"early 1-minute {trig.lower()} entry after the {str(att['t'])[11:16]} breakout "
                             f"candle", "option": option}],
            }  # fmt: skip
            self.dirty = True
            return {"family": fam, "status": f"{direction} CONFIRMED", "signal_id": sid}
        if len(mins) >= EARLY_WINDOW_MIN:
            return {"family": fam, "status": "NO EARLY ENTRY IN THE 5 MINUTES", "gates": armed,
                    "why": why or ["no retracement or directional 1-minute entry"]}  # fmt: skip
        return {"family": fam, "status": "EARLY ENTRY ARMED — WATCHING THE 1-MINUTE BARS", "gates": armed,
                "why": why}  # fmt: skip

    def _rebreak(  # noqa: PLR0917
        self, lid: str, lv: Mapping[str, Any], events: Sequence[Mapping[str, Any]],
        closed: Sequence[Mapping[str, Any]], ctx: Mapping[str, Any], targets: Sequence[Mapping[str, Any]],
        rows: Sequence[Mapping[str, Any]], quality: Mapping[str, Any] | None, live_now: bool,
        bars: Sequence[Mapping[str, Any]] = (),
    ) -> dict[str, Any] | None:  # fmt: skip
        """Families O (contested breakout resolved up → BUY) / P (down → SELL), owner 2026-12-21 02:23: "just selling
        at one candle we can't ignore the future possibilities of a directional move".

        A break attempt that was refused — it failed back through the level, or it confirmed with trap signs (18 Dec
        10:05 at ~25690: +33 % delta on 0.46× volume, then −34 % at 10:10) — opens a CONTEST at that level for up to
        REBREAK_WINDOW candles. While it lasts the engine keeps reading every candle:
        * price HOLDS near the level (no close more than REBREAK_HOLD_ATR back on the other side of the band);
        * buyers keep BUILDING (for a BUY): lows not lower in the window's second half than its first, and the summed
          delta of the whole contest (z = Σ/(σ·√n)) ≥ TRAP_MIN_DELTA_Z the break's way;
        * the RESOLVING candle (the one that just closed) closes beyond the band by ≥ REBREAK_MIN_DISP_ATR and above
          every close since the first attempt, with delta ≥ +5 % of its volume, RVol ≥ 1.1 (the volume limit is kept)
          and a wick back toward the level < 50 %.
        The entry is that close (18 Dec: the 10:40 breakout). Stop: the contest's lowest low (not more than 0.5 ATR5
        beyond the band) ∓ 0.1 ATR5; the same quality / context / live / 1-minute pressure / R:R gates. One entry per
        contest, and none when another setup already entered at this level since the first attempt."""
        if len(closed) < 4:
            return None
        last = closed[-1]
        lo_b, hi_b = float(lv["low"]), float(lv["high"])
        lc = float(last["c"])
        up = lc > hi_b
        if not up and lc >= lo_b:
            return None
        sgn = 1 if up else -1
        kinds = ("BREAKOUT_ATTEMPT",) if up else ("BREAKDOWN_ATTEMPT",)
        idx = {str(b["t"]): i for i, b in enumerate(closed)}
        n = len(closed)
        first = None
        for e in events:  # the earliest refused attempt this way within the window
            i0 = idx.get(str(e["t"]))
            if e["kind"] not in kinds or i0 is None or i0 >= n - 1 or n - 1 - i0 > REBREAK_WINDOW:
                continue
            res = next((x for x in events if str(x.get("attempt_t")) == str(e["t"])), None)
            refused = res is None or res["kind"].startswith("FAILED") or res["kind"].endswith(
                ("_UNCONFIRMED", "_STALLED")) or ("clean" in res and not res.get("clean"))  # fmt: skip
            if refused:
                first = (i0, e)
                break
        if first is None:
            return None
        i0, e0 = first
        fam = "O_REBREAK_BUY" if up else "P_REBREAK_SELL"
        direction = "BUY" if up else "SELL"
        sid = f"{fam}:{lid}:{str(e0['t'])[11:16]}"
        if sid in self.signals:
            return {"family": fam, "status": f"{direction} CONFIRMED", "signal_id": sid}
        if any(str(x.get("level_id")) == lid and str(x.get("t")) >= str(e0["t"]) for x in self.signals.values()):
            return None  # another setup already entered at this level during the contest
        win = list(closed[i0 : n - 1])
        aa = range5(closed) or 5.0
        back = REBREAK_HOLD_ATR * aa
        hold = all((float(b["c"]) >= lo_b - back) if up else (float(b["c"]) <= hi_b + back) for b in win)
        half = max(1, len(win) // 2)
        ext1 = [float(b["l"]) if up else float(b["h"]) for b in win[:half]]
        ext2 = [float(b["l"]) if up else float(b["h"]) for b in win[half:]] or ext1
        building = (min(ext2) >= min(ext1)) if up else (max(ext2) <= max(ext1))
        run = [*win, last]
        prior = [float(b["delta"]) for b in closed[max(0, i0 - 24) : i0] if b.get("delta_known")]
        scale = 1.4826 * statistics.median([abs(d) for d in prior]) if len(prior) >= 3 else None
        kn = [float(b["delta"]) for b in run if b.get("delta_known")]
        dz = None if not scale or not kn else sgn * sum(kn) / (scale * math.sqrt(len(kn)))
        fresh = (lc > max(float(b["c"]) for b in win)) if up else (lc < min(float(b["c"]) for b in win))
        disp = ((lc - hi_b) if up else (lo_b - lc)) / aa
        v, d = float(last.get("v") or 0), (float(last["delta"]) if last.get("delta_known") else None)
        share = None if d is None or v <= 0 else sgn * d / v
        rv = rvol_of((last,), self.vol_slots)
        o, h, lo = float(last["o"]), float(last["h"]), float(last["l"])
        wick = ((min(o, lc) - lo) if up else (h - max(o, lc))) / max(h - lo, 1e-9)
        signs = []
        if not hold:
            signs.append(f"price fell more than {REBREAK_HOLD_ATR} ATR5 back through the level during the contest")
        if not building:
            signs.append("the contest's lows kept falling" if up else "the contest's highs kept rising")
        if dz is None:
            signs.append("delta unknown")
        elif dz < TRAP_MIN_DELTA_Z:
            signs.append(f"no flow built over the {len(run)} candles (delta z {dz:+.2f}, min +{TRAP_MIN_DELTA_Z})")
        if not fresh:
            signs.append("not a new extreme since the first attempt")
        confirm = self._bu_confirm(lid, up)
        if dz is not None and dz >= 2 * TRAP_MIN_DELTA_Z and rv is not None and rv >= 1.5 and building and confirm:
            tier = "STRONG"
        elif dz is not None and dz < 1.5 * TRAP_MIN_DELTA_Z:
            tier = "WEAK"
        else:
            tier = "MODERATE"
        min_disp = REBREAK_DISP_TIERS[tier]
        if disp < min_disp:
            signs.append(f"weak displacement ({disp:.2f} ATR5, min {min_disp} for {tier.lower()} contest evidence)")
        if share is None or share < CONF_MIN_DELTA_SHARE:
            signs.append(f"resolving candle delta {'unknown' if share is None else f'{share:+.0%}'} "
                         f"(needs ≥ +{CONF_MIN_DELTA_SHARE:.0%})")  # fmt: skip
        if rv is not None and rv < TRAP_MIN_RVOL:
            signs.append(f"low relative volume (RVol {rv:.2f}×, min {TRAP_MIN_RVOL})")
        if wick >= TRAP_MAX_WICK:
            signs.append(f"resolving candle rejected back toward the level ({wick:.0%} wick)")
        q = float((quality or {}).get("score") or 0.0)
        bias = ctx.get("bias")
        counter = (bias == "BEARISH" and up) or (bias == "BULLISH" and not up)
        entry = lc
        cext = min(float(b["l"]) for b in run) if up else max(float(b["h"]) for b in run)
        cext = max(cext, lo_b - 0.5 * aa) if up else min(cext, hi_b + 0.5 * aa)
        stop = self._stop(cext, up, closed[-2:-1], aa)
        opp = sorted(float(z["low"]) for z in targets if float(z["low"]) >= entry + 0.5 * aa
                      and str(z.get("id")) != lid) if up else sorted(
            (float(z["high"]) for z in targets if float(z["high"]) <= entry - 0.5 * aa
             and str(z.get("id")) != lid), reverse=True)  # fmt: skip
        target = self._target_for(entry, up, opp, aa)
        risk = abs(entry - stop)
        rr = None if target is None or risk <= 0 else abs(target - entry) / risk
        econ = self._economics(rows, direction, None if target is None else abs(target - entry))
        option = self._contract(rows, direction, entry, stop, target)
        lt = _ist(last["t"])
        pg = (self._entry_pressure_gate(direction, option, bars, (lt + dt.timedelta(minutes=4)).isoformat())
              if bars and lt is not None else {"n": 18, "gate": "1-minute pressure", "pass": True,
                                                "why": "no 1-minute bars: not judged"})  # fmt: skip
        gates = [
            {"n": 23, "gate": "Contest resolved", "pass": not signs,
             "why": "; ".join(signs) or f"first attempt {str(e0['t'])[11:16]}, {len(run)} candles, delta z "
             f"{dz:+.2f}, displacement {disp:.2f} ATR5 ({tier.lower()} evidence, min {min_disp}), RVol {rv}, "
             f"delta {share:+.0%}"},
            pg,
            {"n": 2, "gate": "Valid level", "pass": q >= QUALITY_MIN, "why": f"level quality {q:.0f}"},
            {"n": 5, "gate": "Context", "pass": not counter and not ctx.get("jump"),
             "why": f"market bias {bias}" + ("; countertrend" if counter else "")},
            {"n": 6, "gate": "Data quality", "pass": live_now,
             "why": "live" if live_now else "decided in a catch-up after a restart"},
            {"n": 7, "gate": "Risk / reward", "pass": rr is not None and rr >= RR_MIN
             and (econ is None or bool(econ.get("edge_ok"))),
             "why": "no target" if rr is None else f"R:R {rr:.2f} (min {RR_MIN})"},
            {"n": 9, "gate": "Risk controls", "pass": True, "why": GATE9_WHY},
        ]  # fmt: skip
        self._cand(
            fam,
            lid,
            last["t"],
            direction,
            entry,
            stop,
            target,
            gates,
            5,
            {
                "disp": disp,
                "dz": dz,
                "rvol": rv,
                "share": share,
                "wick": wick,
                "tier": tier,
                "disp_min": min_disp,
                "rr": rr,
                "q": q,
                "atr": aa,
            },
        )
        if not all(g["pass"] for g in gates):
            return {"family": fam, "status": f"CONTESTED SINCE {str(e0['t'])[11:16]} — NOT RESOLVED", "gates": gates,
                    "why": [str(g["why"]) for g in gates if not g["pass"]]}  # fmt: skip
        self.signals[sid] = {
            "id": sid, "family": fam, "direction": direction, "level_id": lid, "level": float(lv["price"]),
            "band": [lo_b, hi_b], "t": last["t"], "attempt_t": last["t"], "first_attempt_t": e0["t"],
            "trigger": "CONTEST RESOLVED", "entry": round(entry, 2), "invalidation": round(stop, 2), "option": option,
            "target": None if target is None else round(target, 2), "rr": None if rr is None else round(rr, 2),
            "score": round(min(100.0, 50 + 10 * (rr or 0) + (q - 40) / 2), 1), "D": 0.0,
            "state": f"{direction}_CONFIRMED", "confidence": "MEDIUM", "gates": gates,
            "history": [{"t": last["t"], "state": f"{direction}_CONFIRMED", "price": round(entry, 2),
                         "why": f"contest since {str(e0['t'])[11:16]} resolved the break's way", "option": option}],
        }  # fmt: skip
        self.dirty = True
        return {"family": fam, "status": f"{direction} CONFIRMED", "signal_id": sid}

    def _trapped(  # noqa: PLR0917
        self, lid: str, lv: Mapping[str, Any], closed: Sequence[Mapping[str, Any]], ctx: Mapping[str, Any],
        targets: Sequence[Mapping[str, Any]], rows: Sequence[Mapping[str, Any]], quality: Mapping[str, Any] | None,
        live_now: bool, bars: Sequence[Mapping[str, Any]] = (),
    ) -> dict[str, Any] | None:  # fmt: skip
        """Families K (trapped sellers / absorbed selling → BUY) and L (trapped buyers / absorbed buying → SELL),
        owner 2026-12-19 20:03. A 5-minute candle pierces the band (low below it for K) and leaves a wick ≥ 40 % of
        its range back toward the level, with delta ≥ 20 % of its volume EITHER against the push (buyers hitting the
        ask while price was pushed down: the sellers who pushed are trapped) OR with it (sellers hitting the bid
        and price still rejected: their selling was absorbed), on RVol ≥ the breakout limit. A close beyond the
        band's far side within 2 candles, with delta ≥ +5 % the trade's way, is the entry — only on the candle that
        just closed. Stop: the trap candle's extreme ∓ 0.1 ATR5; the same quality / context / live data / R:R ≥ 1.5 /
        1-minute pressure gates. 18 Dec 13:25 at 25765: pierced to 25732 with +36 % buying delta (trapped sellers),
        RVol 1.32; 13:35 closed 25774 above the band with +66 % — the BUY."""
        if len(closed) < 3:
            return None
        lo_b, hi_b = float(lv["low"]), float(lv["high"])
        last = closed[-1]
        for buy in (True, False):
            for back in range(TRAP_CONFIRM_WINDOW + 1):
                i = len(closed) - 1 - back
                if i < 0:
                    break
                x = closed[i]
                o, h, lo, c, v = (float(x[k]) for k in ("o", "h", "l", "c", "v"))
                d = float(x["delta"]) if x.get("delta_known") else None
                rng = max(h - lo, 1e-9)
                # the candle must come INTO the band and pierce it: its body ends at / back inside the band's near
                # side (a candle wholly above or below the band is not a test of it — 18 Dec replay 15:20 bug)
                pierced = (lo < lo_b and max(o, c) >= lo_b) if buy else (h > hi_b and min(o, c) <= hi_b)
                wick = ((min(o, c) - lo) if buy else (h - max(o, c))) / rng
                share = None if d is None or v <= 0 else d / v
                if not pierced or wick < TRAP_WICK or share is None:
                    continue
                pattern = ("TRAPPED SELLERS" if share >= TRAP_DELTA_SHARE else
                           "SELLING ABSORBED" if share <= -TRAP_DELTA_SHARE else None) if buy else (
                    "TRAPPED BUYERS" if share <= -TRAP_DELTA_SHARE else
                    "BUYING ABSORBED" if share >= TRAP_DELTA_SHARE else None)  # fmt: skip
                if pattern is None:
                    continue
                fam = "K_TRAPPED_SELLERS_BUY" if buy else "L_TRAPPED_BUYERS_SELL"
                direction = "BUY" if buy else "SELL"
                sid = f"{fam}:{lid}:{str(x['t'])[11:16]}"
                if sid in self.signals:
                    return {"family": fam, "status": f"{direction} CONFIRMED", "signal_id": sid}
                rv = rvol_of((x,), self.vol_slots)
                if rv is not None and rv < TRAP_MIN_RVOL and sid not in self.signals:
                    continue  # too little participation to have trapped anyone (gate 19's volume limit)
                lc, lv_ = float(last["c"]), float(last.get("v") or 0)
                ld = float(last["delta"]) if last.get("delta_known") else None
                beyond = lc > hi_b if buy else lc < lo_b
                lshare = None if ld is None or lv_ <= 0 else (1 if buy else -1) * ld / lv_
                if back == 0 or not beyond:
                    if back < TRAP_CONFIRM_WINDOW:
                        return {"family": fam, "status": f"{pattern} AT THE LEVEL — WAITING FOR A CLOSE "
                                f"{'ABOVE' if buy else 'BELOW'} {hi_b if buy else lo_b:.1f}",
                                "why": [f"{str(x['t'])[11:16]}: wick {wick:.0%}, delta {share:+.0%} of volume, "
                                        f"RVol {rv if rv is None else round(rv, 2)}"]}  # fmt: skip
                    continue
                aa = range5(closed) or 5.0
                entry = lc
                stop = self._stop(lo if buy else h, buy, closed[-2:-1], aa)
                opp = sorted(float(z["low"]) for z in targets if float(z["low"]) >= entry + 0.5 * aa
                             and str(z.get("id")) != lid) if buy else sorted(
                    (float(z["high"]) for z in targets if float(z["high"]) <= entry - 0.5 * aa
                     and str(z.get("id")) != lid), reverse=True)  # fmt: skip
                target = self._target_for(entry, direction == "BUY", opp, aa)
                risk = abs(entry - stop)
                rr = None if target is None or risk <= 0 else abs(target - entry) / risk
                econ = self._economics(rows, direction, None if target is None else abs(target - entry))
                q = float((quality or {}).get("score") or 0.0)
                bias = ctx.get("bias")
                counter = (bias == "BEARISH" and buy) or (bias == "BULLISH" and not buy)
                ext = self.auction.get("extremes") or {}
                auct = [
                    k.replace("_", " ")
                    for k in (("excess_low", "poor_low") if buy else ("excess_high", "poor_high"))
                    if ext.get(k) and abs(float(ext.get("low" if buy else "high") or 0) - (lo if buy else h)) <= 3
                ]
                cf_t = _ist(last["t"])
                pgate = (
                    self._entry_pressure_gate(
                        direction,
                        self._contract(rows, direction, entry, stop, target),
                        bars,
                        (cf_t + dt.timedelta(minutes=4)).isoformat(),
                    )
                    if bars and cf_t is not None
                    else {"n": 18, "gate": "1-minute pressure", "pass": True, "why": "no 1-minute bars: not judged"}
                )
                gates = [
                    {"n": 19, "gate": pattern.title(), "pass": rv is not None and rv >= TRAP_MIN_RVOL,
                     "why": f"{str(x['t'])[11:16]} pierced to {lo if buy else h:.1f}, wick {wick:.0%}, delta "
                            f"{share:+.0%} of volume, RVol {'—' if rv is None else f'{rv:.2f}'} "
                            f"(min {TRAP_MIN_RVOL})" + (f"; auction: {', '.join(auct)}" if auct else "")},
                    {"n": 12, "gate": "Confirmation candle", "pass": lshare is not None
                     and lshare >= CONF_MIN_DELTA_SHARE,
                     "why": f"{str(last['t'])[11:16]} closed {lc:.1f} beyond the band, delta "
                            f"{'unknown' if lshare is None else f'{lshare:+.0%}'} of its volume"},
                    pgate,
                    {"n": 2, "gate": "Valid level", "pass": q >= QUALITY_MIN, "why": f"level quality {q:.0f}"},
                    {"n": 5, "gate": "Context", "pass": not counter and not ctx.get("jump"),
                     "why": f"market bias {bias}" + ("; countertrend" if counter else "")},
                    {"n": 6, "gate": "Data quality", "pass": live_now,
                     "why": "live" if live_now else "decided in a catch-up after a restart"},
                    {"n": 7, "gate": "Risk / reward", "pass": rr is not None and rr >= RR_MIN
                     and (econ is None or bool(econ.get("edge_ok"))),
                     "why": "no opposing level for a target" if rr is None else f"R:R {rr:.2f} (min {RR_MIN})"},
                    {"n": 9, "gate": "Risk controls", "pass": True,
                     "why": GATE9_WHY},
                ]  # fmt: skip
                self._cand(
                    fam,
                    lid,
                    last["t"],
                    direction,
                    entry,
                    stop,
                    target,
                    gates,
                    5,
                    {"wick": wick, "trap_share": share, "rvol": rv, "share": lshare, "rr": rr, "q": q, "atr": aa},
                )
                if not all(g["pass"] for g in gates):
                    return {"family": fam, "status": f"NO TRADE — {pattern} NOT CONFIRMED", "gates": gates,
                            "why": [g["why"] for g in gates if not g["pass"]]}  # fmt: skip
                option = self._contract(rows, direction, entry, stop, target)
                self.signals[sid] = {
                    "id": sid, "family": fam, "direction": direction, "level_id": lid, "level": float(lv["price"]),
                    "band": [lo_b, hi_b], "t": last["t"], "trap_t": x["t"], "pattern": pattern,
                    "entry": round(entry, 2), "invalidation": round(stop, 2), "option": option,
                    "target": None if target is None else round(target, 2), "rr": None if rr is None else round(rr, 2),
                    "score": round(min(100.0, 50 + 10 * (rr or 0) + (q - 40) / 2), 1), "D": 0.0,
                    "state": f"{direction}_CONFIRMED", "confidence": "MEDIUM", "gates": gates,
                    "history": [{"t": last["t"], "state": f"{direction}_CONFIRMED", "price": round(entry, 2),
                                 "why": f"{pattern.lower()} at {str(x['t'])[11:16]}, confirmed by the close",
                                 "option": option}],
                }  # fmt: skip
                self.dirty = True
                return {"family": fam, "status": f"{direction} CONFIRMED", "signal_id": sid}
        return None

    def _reversal(  # noqa: PLR0917
        self, lid: str, lv: Mapping[str, Any], events: Sequence[Mapping[str, Any]],
        closed: Sequence[Mapping[str, Any]], ctx: Mapping[str, Any], targets: Sequence[Mapping[str, Any]],
        rows: Sequence[Mapping[str, Any]], quality: Mapping[str, Any] | None, live_now: bool,
    ) -> dict[str, Any] | None:  # fmt: skip
        """Families G (failed breakdown → BUY) / H (failed breakout → SELL), owner 2026-12-18 10:13: after a break
        attempt fails, a 5-minute close beyond the band's OTHER side within REVERSAL_WINDOW candles of the failure is
        the reversal. It passes the same anti-trap test as a breakout (displacement, delta z, RVol ≥ 1.1, confirmation
        delta ≥ +5 %, wick, CVD — not loosened), then level quality, context, live data and R:R ≥ 1.5 with the stop
        beyond the failed attempt's extreme. One signal per failure; display only.

        Owner 2026-12-19: a CONFIRMED break that the anti-trap test flagged (``clean`` false) and that then closes back
        through the band's other side counts as a failure too (18 Dec 13:30 at 25765: breakdown confirmed but flagged,
        13:35 closed back above)."""
        fail = next(
            (
                e
                for e in reversed(events)
                if e["kind"] in ("FAILED_BREAKOUT", "FAILED_BREAKDOWN")
                or (e["kind"] in ("BREAKOUT_CONFIRMED", "BREAKDOWN_CONFIRMED") and "clean" in e and not e.get("clean"))
            ),
            None,
        )
        if fail is None or not closed:
            return None
        buy = fail["kind"] in ("FAILED_BREAKDOWN", "BREAKDOWN_CONFIRMED")
        fam = "G_FAILED_BREAKDOWN_BUY" if buy else "H_FAILED_BREAKOUT_SELL"
        direction = "BUY" if buy else "SELL"
        sid = f"{fam}:{lid}:{str(fail['t'])[11:16]}"
        if sid in self.signals:
            return None
        idx = {str(b["t"]): i for i, b in enumerate(closed)}
        ia, i_att = idx.get(str(fail["t"])), idx.get(str(fail.get("attempt_t")))
        if ia is None or i_att is None:
            return None
        lo_b, hi_b = float(lv["low"]), float(lv["high"])
        ic = next((i for i in range(ia, min(len(closed), ia + REVERSAL_WINDOW + 1))
                   if (float(closed[i]["c"]) > hi_b if buy else float(closed[i]["c"]) < lo_b)), None)  # fmt: skip
        if ic is None:
            if len(closed) - 1 >= ia + REVERSAL_WINDOW:
                return None  # the failure never closed through the other side: no reversal
            return {"family": fam, "status": f"WATCHING THE FAILED {'BREAKDOWN' if buy else 'BREAKOUT'} FOR A "
                    "REVERSAL", "why": [f"failed at {str(fail['t'])[11:16]}; needs a 5-minute close "
                                        f"{'above' if buy else 'below'} {hi_b if buy else lo_b:.1f}"]}  # fmt: skip
        trap = self._trap_check(closed, ia, ic, buy, lo_b, hi_b, self.vol_slots, run=True,
                                confirm=self._bu_confirm(lid, buy))  # fmt: skip
        cf = closed[ic]
        aa = range5(closed[: ic + 1]) or 5.0
        ext = (min(float(b["l"]) for b in closed[i_att : ic + 1]) if buy
               else max(float(b["h"]) for b in closed[i_att : ic + 1]))  # fmt: skip
        entry = float(cf["c"])
        stop = self._stop(ext, buy, closed[ic - 1 : ic], aa)
        opp = sorted(float(z["low"]) for z in targets if float(z["low"]) >= entry + 0.5 * aa
                      and str(z.get("id")) != lid) if buy else sorted(
            (float(z["high"]) for z in targets if float(z["high"]) <= entry - 0.5 * aa
             and str(z.get("id")) != lid), reverse=True)  # fmt: skip
        target = self._target_for(entry, direction == "BUY", opp, aa)
        risk = abs(entry - stop)
        rr = None if target is None or risk <= 0 else abs(target - entry) / risk
        econ = self._economics(rows, direction, None if target is None else abs(target - entry))
        q = float((quality or {}).get("score") or 0.0)
        bias = ctx.get("bias")
        counter = (bias == "BEARISH" and buy) or (bias == "BULLISH" and not buy)
        gates = [
            {"n": 16, "gate": "Failed break", "pass": True,
             "why": f"{fail['kind'].replace('_', ' ').lower()} at {str(fail['t'])[11:16]} (attempt "
                    f"{str(fail.get('attempt_t'))[11:16]})"},
            {"n": 11, "gate": "Reversal clean, no trap", "pass": bool(trap["clean"]),
             "why": "; ".join(trap["trap_signs"]) or (
                 f"displacement {trap['displacement_atr']} ATR5, delta z {trap['delta_z']}, RVol {trap.get('rvol')}, "
                 f"confirmation delta {trap.get('conf_delta_share')}")},
            {"n": 2, "gate": "Valid level", "pass": q >= QUALITY_MIN, "why": f"level quality {q:.0f}"},
            {"n": 5, "gate": "Context", "pass": not counter and not ctx.get("jump"),
             "why": f"market bias {bias}" + ("; countertrend" if counter else "")},
            {"n": 6, "gate": "Data quality", "pass": live_now,
             "why": "live" if live_now else "decided in a catch-up after a restart"},
            {"n": 7, "gate": "Risk / reward", "pass": rr is not None and rr >= RR_MIN
             and (econ is None or bool(econ.get("edge_ok"))),
             "why": "no opposing level for a target" if rr is None else f"R:R {rr:.2f} (min {RR_MIN})"},
            {"n": 9, "gate": "Risk controls", "pass": True,
             "why": GATE9_WHY},
        ]  # fmt: skip
        self._cand(
            fam,
            lid,
            cf["t"],
            direction,
            entry,
            stop,
            target,
            gates,
            5,
            {
                **{
                    "disp": trap.get("displacement_atr"),
                    "dz": trap.get("delta_z"),
                    "rvol": trap.get("rvol"),
                    "share": trap.get("conf_delta_share"),
                    "wick": trap.get("wick"),
                    "tier": trap.get("tier"),
                    "disp_min": trap.get("disp_min"),
                },
                "rr": rr,
                "q": q,
                "atr": aa,
            },
        )
        if not all(g["pass"] for g in gates):
            return {"family": fam, "status": "NO TRADE — REVERSAL NOT CONFIRMED", "gates": gates,
                    "why": [g["why"] for g in gates if not g["pass"]]}  # fmt: skip
        self.signals[sid] = {
            "id": sid, "family": fam, "direction": direction, "level_id": lid, "level": float(lv["price"]),
            "band": [lo_b, hi_b],
            "t": cf["t"], "entry": round(entry, 2), "invalidation": round(stop, 2),
            "option": self._contract(rows, direction, entry, stop, target),
            "target": None if target is None else round(target, 2), "rr": None if rr is None else round(rr, 2),
            "score": round(min(100.0, 50 + 10 * (rr or 0) + (q - 40) / 2), 1), "D": 0.0,
            "state": f"{direction}_CONFIRMED", "confidence": "MEDIUM", "gates": gates,
            "history": [{"t": cf["t"], "state": f"{direction}_CONFIRMED",
                         "why": f"failed {'breakdown' if buy else 'breakout'} reversed through the band"}],
        }  # fmt: skip
        self.dirty = True
        return {"family": fam, "status": f"{direction} CONFIRMED", "signal_id": sid}

    def _setup_score(  # noqa: PLR0917
        self, rec: Mapping[str, Any], q: float, rr: float | None, econ: Mapping[str, Any] | None, counter: bool,
        dom: Mapping[str, Any], want: str,
    ) -> float:  # fmt: skip
        g = rec["groups"]
        side = 1 if want == "BUYERS" else -1
        sep = min(1.0, abs(float(rec["D"])) / 50)
        flow = statistics.fmean([max(0.0, g[k]["e"] * side) for k in EXECUTED if k in g] or [0.0])
        vol = max(0.0, g.get("volume_profile", {}).get("e", 0.0) * side) if "volume_profile" in g else 0.3
        opt = max(0.0, g.get("options", {}).get("e", 0.0) * side) if "options" in g else 0.3
        room = 0.0 if rr is None else min(1.0, rr / 3)
        dq = float(rec["coverage"])
        dom_fit = 1.0 if dom["side"] == want else 0.5 if dom["side"] == "MIXED" else 0.2
        score = (15 * q / 100 + 20 * sep + 15 * flow + 5 * vol + 10 * dom_fit + 10 * opt
                 + 10 * (0.3 if counter else 1.0) + 10 * room + 5 * dq)  # fmt: skip
        return score / 0.90  # the components above sum to 90 points; rescaled to 0–100

    def _economics(self, rows: Sequence[Mapping[str, Any]], direction: str | None,
                   target_pts: float | None) -> dict[str, Any] | None:  # fmt: skip
        if self.costs is None or direction is None or target_pts is None:
            return None
        pick = self._pick(rows, "CE" if direction == "BUY" else "PE")
        if pick is None:
            return None
        mid = (float(pick["bid"]) + float(pick["ask"])) / 2
        e = per_lot(mid, self.lot, float(pick["ask"]) - float(pick["bid"]), float(pick["delta"]),
                    float(pick.get("gamma") or 0.0), float(pick.get("theta") or 0.0), target_pts, 30 / 1440, 0.3,
                    self.costs)  # fmt: skip
        return {"symbol": pick.get("symbol"), "gain_per_lot": round(e.modeled_gain_at_target_per_lot, 0),
                "cost_per_lot": round(e.round_trip_cost_per_lot, 0),
                "edge_ok": e.round_trip_cost_per_lot > 0
                and e.modeled_gain_at_target_per_lot >= COST_MULT * e.round_trip_cost_per_lot}  # fmt: skip

    @staticmethod
    def _pick(rows: Sequence[Mapping[str, Any]], kind: str) -> Mapping[str, Any] | None:
        """The system's own pick (agents/plans._pick_strike rule): |delta| in 0.45–0.65, tightest spread."""
        cands = []
        for r in rows:
            if r.get("type") != kind:
                continue
            d, b, a_ = _f(r.get("delta")), _f(r.get("bid")), _f(r.get("ask"))
            if d is None or b is None or a_ is None or a_ <= b or b <= 0:
                continue
            if DELTA_BAND[0] <= abs(d) <= DELTA_BAND[1]:
                cands.append((a_ - b, r))
        return min(cands, key=lambda x: x[0])[1] if cands else None

    def _contract(
        self, rows: Sequence[Mapping[str, Any]], direction: str, entry: float, stop: float, target: float | None
    ) -> dict[str, Any] | None:
        """The option to BUY for a signal, frozen when it fires: CE for BUY, PE for SELL, by the system's strike rule
        (|delta| 0.45–0.65, tightest spread). Premium at stop / target ≈ mid + Δ·ΔS + ½·Γ·ΔS² (no time decay)."""
        kind = "CE" if direction == "BUY" else "PE"
        p = self._pick(rows, kind)
        if p is None:
            return None
        b, a_ = float(p["bid"]), float(p["ask"])
        mid = (b + a_) / 2
        d, g = float(p["delta"]), _f(p.get("gamma")) or 0.0

        def at(px: float | None) -> float | None:
            if px is None:
                return None
            ds = px - entry
            return round(max(0.05, mid + d * ds + 0.5 * g * ds * ds), 2)

        return {"type": kind, "symbol": p.get("symbol"), "strike": p.get("strike"), "expiry": p.get("expiry"),
                "bid": b, "ask": a_, "buy_at": a_, "delta": round(d, 3), "gamma": g, "iv": p.get("iv"),
                "spread_pct": round(100 * (a_ - b) / mid, 2) if mid else None, "lot": self.lot,
                "cost_per_lot": round(a_ * self.lot, 2) if self.lot else None,
                "est_at_stop": at(stop), "est_at_target": at(target),
                "reason": "|delta| 0.45–0.65, tightest spread (the system's strike rule)"}  # fmt: skip

    # -- dominance, lifecycle, table --------------------------------------------------------------------------------
    @staticmethod
    def _dominance(recs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        if not recs:
            return {"side": "MIXED", "buyer": None, "seller": None, "touches": 0, "shift": None}
        w = [DOM_DECAY ** (len(recs) - 1 - i) for i in range(len(recs))]
        b = sum(wi * float(r["buyer"]) for wi, r in zip(w, recs, strict=True)) / sum(w)
        s = sum(wi * float(r["seller"]) for wi, r in zip(w, recs, strict=True)) / sum(w)
        dec = [r["verdict"]["side"] for r in recs if (r.get("verdict") or {}).get("side") in ("BUYERS", "SELLERS")]
        side = "MIXED"
        if len(dec) >= 2 and b - s >= 10:
            side = "BUYERS"
        elif len(dec) >= 2 and s - b >= 10:
            side = "SELLERS"
        shift = None
        if side != "MIXED" and len(dec) >= 2 and dec[-1] == dec[-2] and dec[-1] != side:
            shift = f"control shifting to {dec[-1].lower()}"
        return {"side": side, "buyer": round(b, 1), "seller": round(s, 1), "touches": len(recs),
                "buyer_wins": dec.count("BUYERS"), "seller_wins": dec.count("SELLERS"),
                "inconclusive": len(recs) - len(dec), "shift": shift}  # fmt: skip

    def _check_verdicts(self, closed: Sequence[Mapping[str, Any]]) -> None:
        """Grade every decisive touch verdict once three more 5-minute candles have closed: RIGHT when price moved
        ≥ 0.25 ATR5 the verdict's way from the touch's close, WRONG when it moved that far the other way, else FLAT."""
        idx = {int(b["start"]): i for i, b in enumerate(closed)}
        for rec in self.records.values():
            if "check" in rec or rec["verdict"]["side"] not in ("BUYERS", "SELLERS"):
                continue
            i = idx.get(int(rec["start"]))
            if i is None or i + 3 >= len(closed):
                continue
            a = float(rec.get("atr5") or range5(closed[: i + 1]) or 5.0)
            mv = (float(closed[i + 3]["c"]) - float(rec["candle"]["c"])) / a
            sgn = 1 if rec["verdict"]["side"] == "BUYERS" else -1
            res = "RIGHT" if mv * sgn >= 0.25 else "WRONG" if mv * sgn <= -0.25 else "FLAT"
            rec["check"] = {"after_candles": 3, "move_atr": round(mv, 2), "result": res}
            self.dirty = True

    def grading(self, prior: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Today's grading, beside the earlier sessions' (``prior``, read from the database at start)."""
        chk = [r["check"]["result"] for r in self.records.values() if "check" in r]
        done = [s for s in self.signals.values() if s.get("result")]
        fam: dict[str, dict[str, Any]] = {}
        for s in done:
            f = fam.setdefault(str(s["family"]), {"n": 0, "target": 0, "stopped": 0, "time": 0, "warned": 0, "r": 0.0})
            f["n"] += 1
            f["target"] += s["result"] == "TARGET_REACHED"
            f["stopped"] += s["result"] == "CLOSED_BEYOND_INVALIDATION"
            f["time"] += s["result"] in ("TIME", "CLOSED_AT_15_15")
            f["warned"] = f.get("warned", 0) + (s["result"] == "EXIT_WARNING")
            f["r"] = round(f["r"] + float(s.get("r_multiple") or 0.0), 2)
        return {"today": {"verdicts_graded": len(chk), "right": chk.count("RIGHT"), "wrong": chk.count("WRONG"),
                          "flat": chk.count("FLAT"), "signals_done": len(done), "by_family": fam},
                "previous": dict(prior or {})}  # fmt: skip

    def _lifecycle(self, closed: Sequence[Mapping[str, Any]], bars: Sequence[Mapping[str, Any]]) -> None:
        for s in self.signals.values():
            if s["state"] not in ("BUY_CONFIRMED", "SELL_CONFIRMED"):
                continue
            after = [b for b in closed if str(b["t"]) > str(s["t"])]
            up = s["direction"] == "BUY"
            t0 = _ist(s["t"])
            mins = [b for b in bars if (tt := _ist(b.get("t"))) is not None and t0 is not None
                    and tt >= t0 + dt.timedelta(minutes=5)]  # fmt: skip
            self._warn(s, after, range5(closed) or 5.0)
            fam = str(s.get("family", ""))
            e_end = None if t0 is None else t0 + dt.timedelta(minutes=1 if fam.startswith(("E_", "F_")) else 5)
            closed_mins = [m for m in bars if not m.get("forming") and (mt := _ist(m.get("t"))) is not None
                           and e_end is not None and mt >= e_end]  # fmt: skip
            x1 = self._exit_1m(s, closed_mins, bars)
            t_tgt = next((mt for m in closed_mins if s["target"] is not None and (
                (float(m["h"]) >= s["target"]) if up else (float(m["l"]) <= s["target"]))
                and (mt := _ist(m.get("t"))) is not None), None)  # fmt: skip
            for b in after:
                end = _ist(b["t"])
                hit = s["target"] is not None and any(
                    (float(m["h"]) >= s["target"]) if up else (float(m["l"]) <= s["target"])
                    for m in mins if end is not None and (mt := _ist(m.get("t"))) is not None
                    and mt < end + dt.timedelta(minutes=5))  # fmt: skip
                risk = abs(float(s["entry"]) - float(s["invalidation"])) or 1.0
                sgn = 1 if up else -1
                x1_here = x1 is not None and end is not None and x1["at"] < end + dt.timedelta(minutes=5)
                if x1_here and x1 is not None and not (hit and t_tgt is not None and t_tgt <= x1["at"]):
                    s["state"], s["result"] = "SIGNAL_CLOSED", "EXIT_1MIN"
                    s["r_multiple"] = round(sgn * (float(x1["price"]) - float(s["entry"])) / risk, 2)
                    s["exit"] = {"t": x1["t"], "price": round(float(x1["price"]), 2), "result": "EXIT_1MIN"}
                    s["history"].append({"t": x1["t"], "state": "SIGNAL_CLOSED", "why": "; ".join(x1["why"]),
                                         "price": round(float(x1["price"]), 2)})  # fmt: skip
                    if x1.get("pressure"):
                        s["result"] = "EXIT_PRESSURE"
                        s["exit"]["result"] = "EXIT_PRESSURE"
                    self.dirty = True
                    break
                if hit:
                    s["state"], s["result"] = "SETUP_EXPIRED", "TARGET_REACHED"
                    s["r_multiple"] = s.get("rr")
                elif (float(b["c"]) < s["invalidation"]) if up else (float(b["c"]) > s["invalidation"]):
                    s["state"], s["result"] = "SIGNAL_INVALIDATED", "CLOSED_BEYOND_INVALIDATION"
                    s["r_multiple"] = round(sgn * (float(b["c"]) - float(s["entry"])) / risk, 2)
                elif (w := s.get("warning")) and str(w.get("t")) == str(b["t"]):
                    s["state"], s["result"] = "SIGNAL_CLOSED", "EXIT_WARNING"
                    s["r_multiple"] = round(sgn * (float(b["c"]) - float(s["entry"])) / risk, 2)
                elif end is not None and (end + dt.timedelta(minutes=5)).time() >= TRACK_UNTIL:
                    s["state"], s["result"] = "SIGNAL_CLOSED", "CLOSED_AT_15_15"
                    s["r_multiple"] = round(sgn * (float(b["c"]) - float(s["entry"])) / risk, 2)
                else:
                    continue
                px = float(s["target"]) if s["result"] == "TARGET_REACHED" else float(b["c"])
                s["exit"] = {"t": b["t"], "price": round(px, 2), "result": s["result"]}
                s["history"].append({"t": b["t"], "state": s["state"], "why": s["result"], "price": round(px, 2)})
                self.dirty = True
                break

    def _sample_minute(
        self, key: str, ob: Mapping[str, Any] | None, rows: Sequence[Mapping[str, Any]], fut: float | None
    ) -> None:
        """First and last readings of the forming minute: book imbalance, bid-side pulls / ask-side icebergs and the
        reverse, and the open signals' option premium and OI (owner 2026-12-18 12:52)."""
        rd: dict[str, Any] = {"fut": fut}
        if ob:
            rd["I5"] = _f((ob.get("imbalance") or {}).get("I5"))
            cnt = {"pull_bid": 0, "pull_ask": 0, "ice_bid": 0.0, "ice_ask": 0.0}
            for r in ob.get("per_row") or []:
                side = str(r.get("side") or "")
                if side in ("BID", "ASK"):
                    cnt["pull_" + side.lower()] += 1 if r.get("pulled_est") else 0
                    cnt["ice_" + side.lower()] = max(cnt["ice_" + side.lower()], _f(r.get("iceberg_score")) or 0.0)
            rd.update(cnt)
        syms = {str((x.get("option") or {}).get("symbol")) for x in self.signals.values()
                if x.get("state") in ("BUY_CONFIRMED", "SELL_CONFIRMED") and x.get("option")}  # fmt: skip
        rd["opt"] = {str(r.get("symbol")): [_f(r.get("ltp")), _f(r.get("oi"))] for r in rows
                     if str(r.get("symbol")) in syms}  # fmt: skip
        d = self.min_samples.setdefault(key, {})
        d.setdefault("first", rd)
        d["last"] = rd
        if len(self.min_samples) > 400:
            for k in sorted(self.min_samples)[:-400]:
                self.min_samples.pop(k, None)

    def _pressure(
        self, s: Mapping[str, Any], m: Mapping[str, Any], allm: Sequence[Mapping[str, Any]], i: int
    ) -> dict[str, Any]:
        """Exit pressure of one closed 1-minute candle against an open signal (owner 2026-12-18 12:49): delta share,
        CVD acceleration, footprint (stacked imbalances against vs absorption at the extreme), large prints against,
        the book (imbalance and pulls / icebergs), the option's premium against what its delta implies and its OI,
        and the 1-minute structure. Each part in [−1, 1] (+ = against the trade); missing data is left out."""
        up = s["direction"] == "BUY"
        sgn = 1 if up else -1
        parts: dict[str, float] = {}
        c, h, lo, v = float(m["c"]), float(m["h"]), float(m["l"]), float(m.get("v") or 0)
        d = _f(m.get("delta"))
        if d is not None and v > 0:
            parts["flow"] = _clip(-sgn * d / v / 0.3)
        ds = [_f(x.get("delta")) for x in allm[max(0, i - 30) : i + 1]]
        dk = [x for x in ds if x is not None]
        if len(dk) >= 8 and d is not None:
            scale = 1.4826 * statistics.median([abs(x) for x in dk]) or 1.0
            d3 = sum(x for x in dk[-3:])
            parts["cvd"] = math.tanh(-sgn * d3 / (3 * scale))
        cells = [x for x in (m.get("cells") or []) if isinstance(x, list | tuple) and len(x) >= 3]
        if cells:
            cells = sorted(cells, key=lambda x: float(x[0]))
            against = [float(x[1] if up else x[2]) for x in cells]  # sold at the bid (BUY) / bought at the ask (SELL)
            withv = [float(x[2] if up else x[1]) for x in cells]
            run = best = 0
            for a_, w_ in zip(against, withv, strict=True):
                run = run + 1 if a_ >= 3 * max(w_, 1.0) else 0
                best = max(best, run)
            ext = against[:2] if up else against[-2:]
            med = statistics.median(against) or 1.0
            rng = max(h - lo, 1e-9)
            held = ((c - lo) if up else (h - c)) / rng >= 0.5
            absorbed = max(ext) >= 2 * med and held
            parts["footprint"] = 1.0 if best >= 3 else (-1.0 if absorbed else 0.0)
            day_cells = [float(x[1] if up else x[2]) for y in allm[: i + 1] for x in (y.get("cells") or [])
                         if isinstance(x, list | tuple) and len(x) >= 3]  # fmt: skip
            if len(day_cells) >= 50:
                p90 = sorted(day_cells)[int(0.9 * (len(day_cells) - 1))]
                parts["big_prints"] = 1.0 if max(against) >= p90 > 0 else 0.0
        smp = self.min_samples.get(str(m.get("t"))[11:16]) or {}
        f0, f1 = smp.get("first") or {}, smp.get("last") or {}
        if f1.get("I5") is not None:
            i5 = float(f1["I5"])
            di = i5 - float(f0.get("I5") or i5)
            pulls = (f1.get("pull_bid", 0) - f1.get("pull_ask", 0)) * (1 if up else -1)
            ice = (float(f1.get("ice_ask", 0.0)) - float(f1.get("ice_bid", 0.0))) * (1 if up else -1)
            parts["book"] = _clip(-sgn * i5 / 0.5 * 0.5 - sgn * di / 0.5 * 0.3 + math.tanh(pulls / 3) * 0.1
                                  + _clip(ice) * 0.1)  # fmt: skip
        opt = s.get("option") or {}
        sym = str(opt.get("symbol"))
        o0, o1 = (f0.get("opt") or {}).get(sym), (f1.get("opt") or {}).get(sym)
        if o0 and o1 and None not in (o0[0], o1[0], f0.get("fut"), f1.get("fut")) and opt.get("delta") is not None:
            dprem = float(o1[0]) - float(o0[0])
            implied = float(opt["delta"]) * (float(f1["fut"]) - float(f0["fut"]))
            e_opt = math.tanh(-(dprem - implied) / 2.0)  # premium below what delta implies = sellers of the option
            if o0[1] is not None and o1[1] is not None and float(o1[1]) > float(o0[1]) and dprem < 0:
                e_opt = min(1.0, e_opt + 0.3)  # writers adding as the premium falls
            parts["options"] = e_opt
        prev = allm[max(0, i - 5) : i]
        if prev:
            swing = min(float(x["l"]) for x in prev) if up else max(float(x["h"]) for x in prev)
            parts["structure"] = 1.0 if ((c < swing) if up else (c > swing)) else 0.0
        if len(parts) < PRESSURE_MIN_PARTS:
            return {"score": None, "parts": parts}
        wsum = sum(PRESSURE_W[k] for k in parts)
        return {"score": round(sum(PRESSURE_W[k] * x for k, x in parts.items()) / wsum, 3),
                "parts": {k: round(x, 2) for k, x in parts.items()}}  # fmt: skip

    def _entry_pressure_gate(
        self, direction: str, option: Mapping[str, Any] | None, bars: Sequence[Mapping[str, Any]], t: str
    ) -> dict[str, Any]:
        """Gate 18 (owner 2026-12-18 13:04): the exit pressure of the entry minute, read for the trade's side, must be
        ≤ 0 — buyers absorbing, bids building, the option firm. Too few readings → passes, flagged."""
        allm = [m for m in bars if not m.get("forming")]
        i = next((k for k, m in enumerate(allm) if str(m.get("t")) == t), None)
        if i is None:
            return {"n": 18, "gate": "1-minute pressure", "pass": True, "why": "entry minute not found: not judged"}
        pr = self._pressure({"direction": direction, "option": option or {}}, allm[i], allm, i)
        sc = pr["score"]
        if sc is None:
            return {"n": 18, "gate": "1-minute pressure", "pass": True,
                    "why": f"too few readings ({', '.join(pr['parts']) or 'none'}): not judged"}  # fmt: skip
        ok = sc <= PRESSURE_ENTRY_MAX
        return {"n": 18, "gate": "1-minute pressure", "pass": ok,
                "why": f"pressure {sc:+.2f} on {t[11:16]} ("
                + ", ".join(f"{k} {x:+.1f}" for k, x in pr["parts"].items()) + ")"
                + ("" if ok else f" — against the trade (needs ≤ {PRESSURE_ENTRY_MAX:+.1f})")}  # fmt: skip

    def _exit_1m(
        self, s: dict[str, Any], mins: Sequence[Mapping[str, Any]], bars: Sequence[Mapping[str, Any]]
    ) -> dict[str, Any] | None:
        """The 1-minute exit check (owner 2026-12-18 12:27). A STRIKE: a closed 1-minute candle closes through the
        broken level's price against the trade with delta ≥ 20 % of its volume against it and volume ≥ the median of
        the 10 minutes before. The next 1-minute candle decides: a close still through the level closes the trade at
        that close (EXIT_1MIN); a close back on the trade's side withdraws the strike as a retracement and the trade
        stays open. Recomputed in full on every update (no state carried), so a replay gives the same answer."""
        lvl = _f(s.get("level"))
        if lvl is None:
            return None
        up = s["direction"] == "BUY"
        sgn = 1 if up else -1
        allm = [m for m in bars if not m.get("forming")]
        pos = {str(m.get("t")): i for i, m in enumerate(allm)}
        strike: Mapping[str, Any] | None = None
        withdrawn: list[str] = []
        entry = float(s["entry"])
        absorbed: list[str] = []
        prev_sc: float | None = None
        s["warning_pressure"] = None
        for m in mins:
            c, v = float(m["c"]), float(m.get("v") or 0)
            d = float(m["delta"]) if m.get("delta") is not None else None
            through = (c < lvl) if up else (c > lvl)
            pr = self._pressure(s, m, allm, pos.get(str(m.get("t")), 0))
            score = pr["score"]
            in_profit = (c > entry) if up else (c < entry)
            if (s["warning_pressure"] is None and score is not None and prev_sc is not None and in_profit
                    and score >= PRESSURE_WARN and prev_sc >= PRESSURE_WARN):  # fmt: skip
                pw_why = (f"pressure building against the trade ({prev_sc:+.2f}, {score:+.2f} on two minutes) while "
                          f"{abs(c - entry):.1f} pts in profit — consider taking profit")  # fmt: skip
                s["warning_pressure"] = {"t": m["t"], "price": c, "score": score, "why": pw_why}
                if not any(h.get("state") == "PRESSURE_WARNING" for h in s.get("history") or []):
                    s.setdefault("history", []).append({"t": m["t"], "state": "PRESSURE_WARNING", "price": c,
                                                        "why": pw_why})  # fmt: skip
                    self.dirty = True
            prev_sc = score
            if score is not None and score >= PRESSURE_EXIT and ((c < entry) if up else (c > entry)):
                s["warning_1m"] = None
                s["withdrawn_1m"] = withdrawn
                s["absorbed_1m"] = absorbed
                return {"t": m["t"], "at": _ist(m["t"]), "price": c, "pressure": pr,
                        "why": [f"1-minute exit on heavy {'selling' if up else 'buying'}: {str(m['t'])[11:16]} closed "
                                f"{c:.1f} beyond the entry {entry:.1f}, pressure {score:.2f} "
                                f"({', '.join(f'{k} {x:+.1f}' for k, x in pr['parts'].items())})"]}  # fmt: skip
            if strike is not None:
                if through:
                    s["warning_1m"] = None
                    s["withdrawn_1m"] = withdrawn
                    return {"t": m["t"], "at": _ist(m["t"]), "price": c,
                            "why": [f"1-minute exit: {str(strike['t'])[11:16]} closed {float(strike['c']):.1f} through "
                                    f"the level {lvl:.1f} with selling" if up else
                                    f"1-minute exit: {str(strike['t'])[11:16]} closed {float(strike['c']):.1f} through "
                                    f"the level {lvl:.1f} with buying",
                                    f"{str(m['t'])[11:16]} confirmed it, closing {c:.1f}"]}  # fmt: skip
                withdrawn.append(str(strike["t"]))
                strike = None
                continue
            i = pos.get(str(m.get("t")))
            prev = [float(x.get("v") or 0) for x in allm[max(0, (i or 0) - 10) : i or 0]]
            med = statistics.median(prev) if len(prev) >= 3 else 0.0
            strong = d is not None and v > 0 and -sgn * d / v >= EXIT1_DELTA_SHARE
            heavy = med > 0 and v / med >= EXIT1_REL_VOLUME
            if through and strong and heavy:
                if score is not None and score <= PRESSURE_HOLD:
                    absorbed.append(str(m["t"]))  # flow says the dip is being absorbed: no strike
                else:
                    strike = m
        s["warning_1m"] = None if strike is None else {
            "t": strike["t"], "price": float(strike["c"]),
            "why": f"1-minute close through the level {lvl:.1f} with strong opposite flow — closing if the next "
                   "1-minute candle also closes through it"}  # fmt: skip
        s["withdrawn_1m"] = withdrawn
        s["absorbed_1m"] = absorbed
        return None

    def _warn(self, s: dict[str, Any], after: Sequence[Mapping[str, Any]], aa: float) -> None:
        """Exit warnings on an open signal (owner 2026-12-18 08:43), judged on each closed 5-minute candle after the
        entry: rejection at the target zone, a momentum flip giving back half the best gain, a close back inside the
        broken level, or a stall under the target. Display only — the signal's state and grading are unchanged."""
        if s.get("warning"):
            return
        up = s["direction"] == "BUY"
        sgn = 1 if up else -1
        entry = float(s["entry"])
        tgt = s.get("target")
        band = s.get("band")
        best = 0.0
        near = 0
        for b in after:
            h, lo, c, o = (float(b[k]) for k in ("h", "l", "c", "o"))
            v = float(b.get("v") or 0)
            d = float(b["delta"]) if b.get("delta_known") else None
            against = d is not None and v > 0 and -sgn * d / v >= WARN_STRONG_DELTA_SHARE
            best = max(best, sgn * ((h if up else lo) - entry))
            gain = sgn * (c - entry)
            why: list[str] = []
            if band is not None and ((c < float(band[1])) if up else (c > float(band[0]))):
                why.append(f"closed {c:.1f} back inside the broken level — the breakout is failing")
            reached = tgt is not None and ((h >= float(tgt) - WARN_NEAR_TARGET_ATR * aa) if up
                                           else (lo <= float(tgt) + WARN_NEAR_TARGET_ATR * aa))  # fmt: skip
            rng = max(h - lo, 1e-9)
            if reached:
                near += 1
                if ((h - c) if up else (c - lo)) / rng >= 0.5 and d is not None and -sgn * d > 0:
                    why.append(
                        f"rejected at the target zone ({h if up else lo:.1f}), closed {c:.1f} with delta "
                        f"{d:+.0f} against the trade"
                    )
                elif tgt is not None and near >= 2 and ((c < float(tgt)) if up else (c > float(tgt))):
                    why.append(f"{near} attempts at the target zone without a close beyond it — stalling")
            if against and ((c < o) if up else (c > o)) and best > 0 and (best - gain) / best >= WARN_GIVEBACK:
                why.append(
                    f"momentum flipped: delta {d:+.0f} ({abs(d or 0) / v:.0%} of volume) against the trade, "
                    f"{(best - gain) / best:.0%} of the best gain given back"
                )
            if why:
                s["warning"] = {"t": b["t"], "action": "CLOSE / TAKE PROFIT", "why": why,
                                "price": c, "open_gain_pts": round(gain, 1)}  # fmt: skip
                s["history"].append({"t": b["t"], "state": "EXIT_WARNING", "why": "; ".join(why), "price": c})
                self.dirty = True
                return

    def _level_row(  # noqa: PLR0917
        self, lv: Mapping[str, Any], recs: Sequence[Mapping[str, Any]], events: Sequence[Mapping[str, Any]],
        quality: Mapping[str, Any] | None, live: Sequence[Mapping[str, Any]], price: float | None, a: float | None,
    ) -> dict[str, Any]:  # fmt: skip
        lid = str(lv["id"])
        dom = self._dominance(recs)
        last = recs[-1] if recs else None
        lv_live = next((x for x in live if str(x["level_id"]) == lid), None)
        sig = next((s for s in sorted(self.signals.values(), key=lambda s: str(s["t"]), reverse=True)
                    if str(s["level_id"]) == lid), None)  # fmt: skip
        fake = [e for e in events if e["kind"] in ("FAILED_BREAKOUT", "FAILED_BREAKDOWN", "SWEEP_BELOW",
                                                   "SWEEP_ABOVE")]  # fmt: skip
        brk = [e for e in events if e["kind"].endswith(("_CONFIRMED", "_UNCONFIRMED", "_STALLED"))]
        role = self._role_at(lv, events, "9999", None) if any(e["kind"] == "FLIP" for e in events) else (
            "SUPPORT" if price is not None and price >= float(lv["price"]) else "RESISTANCE")  # fmt: skip
        flipped = any(e["kind"] == "FLIP" for e in events)
        open_brk = brk[-1] if brk and brk[-1]["kind"].endswith("_UNCONFIRMED") else None
        if (
            lv_live is not None
            and open_brk is not None
            and str(lv_live["decision"]["status"]).startswith("NO TRADE — REJECTION SETUPS ARE OFF")
        ):
            # a break in progress is the story, not the switched-off rejection setup (owner 2026-12-18 10:49)
            signal = (
                open_brk["kind"].replace("_UNCONFIRMED", "").replace("_", " ") + " PENDING — judged at the candle close"
            )
        elif lv_live is not None:
            signal = str(lv_live["decision"]["status"])
        elif sig is not None and sig["state"] in ("BUY_CONFIRMED", "SELL_CONFIRMED"):
            signal = sig["direction"]
        elif (tr := self.trapped.get(lid)) and "WAITING" in str(tr.get("status", "")):
            signal = str(tr["status"])
        elif (rv := self.reversals.get(lid)) and str(rv.get("status", "")).startswith("WATCHING"):
            signal = str(rv["status"])
        elif (pb := self.pullbacks.get(lid)) and str(pb.get("status", "")).startswith(("WATCHING", "PULLBACK")):
            signal = str(pb["status"])
        elif brk and brk[-1]["kind"].endswith("_UNCONFIRMED"):
            signal = brk[-1]["kind"].replace("_", " ")
        else:
            signal = "NONE"
        first = recs[0]["t"] if recs else None
        return {
            "id": lid, "price": lv["price"], "low": lv["low"], "high": lv["high"], "role": role, "flipped": flipped,
            "map_state": lv.get("state"), "quality": quality, "dominance": dom,
            "last_touch": None if last is None else {"t": last["t"], "verdict": last["verdict"]["side"],
                                                      "D": last["D"], "outcome": last.get("outcome"),
                                                      "near_gap": last.get("near_gap")},
            "rejection": None if last is None else (last["groups"].get("price_action") or {}).get("detail", {}).get(
                "rejection_buy" if role == "SUPPORT" else "rejection_sell"),
            "fakeouts": len(fake), "fakeout_last": fake[-1]["kind"] if fake else None,
            "break_state": brk[-1]["kind"] if brk else None, "events": events[-8:], "first_touch": first,
            "live": None if lv_live is None else {"verdict": lv_live["verdict"]["side"], "D": lv_live["D"],
                                                   "status": lv_live["decision"]["status"]},
            "pullback": self.pullbacks.get(lid),
            "reversal": self.reversals.get(lid),
            "trapped": self.trapped.get(lid),
            "early": self.early.get(lid),
            "rebreak": self.rebreak.get(lid),
            "buildup": self.buildup.get(lid),
            "signal": signal, "last_decision": None if last is None else (last.get("decision") or {}).get("status"),
            "signal_id": None if sig is None else sig["id"],
            "current": price is not None and float(lv["low"]) - 3 <= price <= float(lv["high"]) + 3,
            "dist": None if price is None else round(float(lv["price"]) - price, 1),
            "atr5": a,
        }  # fmt: skip

    def _favourable(
        self, rows: Sequence[Mapping[str, Any]], price: float | None, active: Sequence[Mapping[str, Any]],
        live: Sequence[Mapping[str, Any]],
    ) -> dict[str, Any]:  # fmt: skip
        """The CE and PE the system's strike rule would use now, with greeks, liquidity and the setup they fit."""
        want = None
        why = "no active setup: both sides shown for reference"
        waiting = next((x for x in live if x["decision"].get("direction") and str(x["decision"].get("status", ""))
                        .startswith(("SETUP DETECTED", "WAITING"))), None)  # fmt: skip
        pb = next(((lid, x) for lid, x in self.pullbacks.items()
                   if str(x.get("status", "")).startswith(("WATCHING", "PULLBACK"))), None)  # fmt: skip
        held = None
        if active:
            sig = active[-1]
            want = "CE" if sig["direction"] == "BUY" else "PE"
            why = f"active {sig['direction']} signal at {float(sig['level']):.0f}: BUY {want}"
            opt = sig.get("option")
            if opt:
                now = next((r for r in rows if r.get("symbol") == opt.get("symbol")), None)
                bid = _f((now or {}).get("bid"))
                held = {**opt, "signal_id": sig["id"], "bid_now": bid,
                        "premium_change": None if bid is None else round(bid - float(opt["buy_at"]), 2)}  # fmt: skip
        elif pb is not None:
            want = "CE" if str(pb[1].get("family", "")).startswith("E") else "PE"
            why = f"breakout pullback being watched at {pb[0]}: BUY {want} if it triggers"
        elif waiting is not None:
            want = "CE" if waiting["decision"]["direction"] == "BUY" else "PE"
            why = (
                f"{waiting['decision']['direction']} setup waiting for the candle close at {waiting['level']:.0f}: "
                f"BUY {want} if it confirms"
            )
        # owner 2026-12-25: the favourable contracts are chosen from the chain and its greeks together — the fast
        # rank of engine/opt/option_score.py (12:52: liquid contracts that follow the move, not cheap ones:
        # effective delta over a one-day 1σ move, volume, half a day's theta, spread) — the signal's own
        # contract (``held``) keeps the strike rule
        from engine.opt.option_score import atm_iv, score_options  # noqa: PLC0415

        out = []
        spot = _f(price)
        atm = atm_iv(rows, spot) if spot else None
        move = spot * atm / 100 * math.sqrt(1 / 252) if spot and atm else None
        for kind in ("CE", "PE"):
            ranked = score_options(rows, kind, spot, move, 0.5, atm=atm, rank="fast") if spot and move else []
            if ranked:
                best = ranked[0]
                out.append({**best, "suits": want == kind, "alternatives": [
                    {k: x[k] for k in ("strike", "ask", "delta", "volume", "score")}
                    for x in ranked[1:3]]})  # fmt: skip
                continue
            p = self._pick(rows, kind)  # no contract passes the scorer's filters: the strike rule, as before
            if p is None:
                continue
            b, a_ = float(p["bid"]), float(p["ask"])
            mid = (b + a_) / 2
            dp, doi = _f(p.get("ltp_ch")), _f(p.get("oi_change"))
            pos = None
            if dp is not None and doi is not None:
                pos = ("LONG BUILDUP" if dp > 0 and doi > 0 else "SHORT BUILDUP" if dp < 0 and doi > 0
                       else "SHORT COVERING" if dp > 0 > doi else "LONG UNWINDING" if dp < 0 and doi < 0
                       else None)  # fmt: skip
            out.append({"type": kind, "symbol": p.get("symbol"), "strike": p.get("strike"), "ltp": p.get("ltp"),
                        "bid": b, "ask": a_, "spread": round(a_ - b, 2),
                        "spread_pct": round(100 * (a_ - b) / mid, 2) if mid else None,
                        "delta": p.get("delta"), "gamma": p.get("gamma"), "theta": p.get("theta"),
                        "vega": p.get("vega"), "iv": p.get("iv"), "oi": p.get("oi"), "oi_change": p.get("oi_change"),
                        "volume": p.get("volume"), "positioning_today": pos,
                        "liquidity": "GOOD" if mid and (a_ - b) / mid <= 0.01 else "FAIR" if mid and (a_ - b) / mid
                        <= 0.02 else "THIN",
                        "suits": want == kind,
                        "reason": "no contract passed the greeks scorer: |Δ| 0.45–0.65, tightest spread"})  # fmt: skip
        return {"rows": out, "for": want, "why": why, "price": price, "held": held}


VWAP_SEED: tuple[list[Mapping[str, Any]], int] | None = None  # (previous session's 1-minute bars, window)


def set_vwap_seed(bars: Sequence[Mapping[str, Any]] | None, size: int = 375) -> None:
    """The previous session's 1-minute candles for the continuous VWAP (owner 2026-12-21 03:52); None: today only."""
    global VWAP_SEED  # noqa: PLW0603 — one engine per process and session
    VWAP_SEED = (list(bars), int(size)) if bars else None


def _vwap_until(bars: Sequence[Mapping[str, Any]], end: dt.datetime) -> float | None:
    """The fund's VWAP after the 1-minute bars that ended by ``end``: continuous from the previous session (a rolling
    window of one session's traded minutes, engine/ind/vwap.WindowVwap), typical price × volume."""
    from engine.ind.vwap import continuous_vwap_series  # noqa: PLC0415

    seed, size = VWAP_SEED if VWAP_SEED else ([], 375)
    upto = []
    for b in bars:
        t = _ist(b.get("t"))
        if t is None or t + dt.timedelta(minutes=1) > end:
            continue
        upto.append(b)
    vals = continuous_vwap_series([*seed, *upto], size if seed else 10**9)
    return vals[-1] if vals else None


def vol_slots(hist: Sequence[Mapping[str, Any]]) -> dict[str, float]:
    """Mean 5-minute volume per "HH:MM" slot over the stored sessions' 1-minute bars (each tagged with its session)."""
    per: dict[str, dict[str, float]] = {}
    for b in hist:
        t, v, sess = str(b.get("t") or ""), b.get("v"), b.get("session")
        if len(t) < 16 or v is None or not sess:
            continue
        m = int(t[11:13]) * 60 + int(t[14:16])
        m -= m % 5
        key = f"{m // 60:02d}:{m % 60:02d}"
        per.setdefault(key, {})
        per[key][str(sess)] = per[key].get(str(sess), 0.0) + float(v)
    return {k: statistics.fmean(d.values()) for k, d in per.items() if d}


def rvol_of(cands: Sequence[Mapping[str, Any]], slots: Mapping[str, float] | None) -> float | None:
    """Time-of-day relative volume of 5-minute candles: their volume over the usual volume of the same slots."""
    if not slots:
        return None
    num = den = 0.0
    for x in cands:
        u = slots.get(str(x.get("t") or "")[11:16])
        if not u:
            return None
        num += float(x.get("v") or 0)
        den += u
    return num / den if den > 0 else None


def battle_path(live_view_path: Path, day: dt.date) -> Path:
    return live_view_path.with_name(f"sr_battle_{day.isoformat()}.json")


_ = IST
