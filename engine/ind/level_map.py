"""The session's support / resistance MAP (owner 2026-12-15 13:26; plan: docs claude/SR_LEVELS_REVIEW.md).

Why: the old zones (engine/ind/sr_zones.py over engine/ind/key_levels.py) were recomputed from scratch on every
refresh from inputs that move by construction (today's high / low, the developing profile, anchored VWAPs, the
single highest-OI strike above / below the CURRENT spot), re-clustered, re-ranked by live order flow and re-labelled
by the last price — so the lines on the chart wandered and flipped all day. A professional desk does the opposite:
a map prepared before the bell and FROZEN, a few event levels added during the day and frozen at creation, and
every level carrying its own history (tested, held, broken, flipped).

Tiers (a level's price and band never change after creation):

* ``PRE`` — built once at the first bar of the session from fixed references only: previous day / week / month /
  quarter / 6-month / 52-week references, previous-day and weekly-composite value areas, POCs and HVNs, untouched
  multi-day swing extremes, respected prior swing zones, existing order blocks (engine/ind/key_levels.candidates
  with every TODAY-developing source removed), the previous day's floor pivots and round numbers (Osler, FRBNY
  2000 / J. Finance 2003: orders cluster at round numbers). Clustered once; a cluster's price is frozen.
* ``OPEN`` — the opening options positioning: the dominant call / put OI strike of the front expiry at the first
  chain (adjacent strikes with comparable OI merged into one band), in futures terms at the basis of that moment.
* ``EVENT`` — created during the day and frozen at creation: opening range (09:15–09:29, at 09:30), initial
  balance (09:15–10:14, at 10:15), proven rejection swings (a 1-minute swing extreme followed by a move of at least
  ``REJ_ATR`` × ATR away from it), and an OI wall that MIGRATED (a new dominant strike that has led for
  ``WALL_PERSIST_MIN`` minutes). An event level inside an existing level's band joins it (score and sources, never
  its price).

State machine per level (closed 1-minute bars; ``tol`` = ``TOL_ATR`` × ATR):

``UNTESTED`` → a bar reaches the band → ``TESTED`` (n tests) → price leaves on the level's side by ``HOLD_ATR`` ×
ATR → ``HELD`` (+``HOLD_BONUS`` score) · a close beyond the band → ``BREAKING`` → back on the level's side before
acceptance → ``HELD`` (a failed break) · ``ACCEPT_BARS`` consecutive closes beyond → ACCEPTED: the role flips
(support ↔ resistance, polarity) → ``FLIPPED`` · a third flip → ``RETIRED`` (price chops through it; it is not a
level). The ROLE therefore changes only on acceptance, never on a tick across.

Live order flow no longer ranks levels: at each test, engine/ind/sr_zones._orderflow's events (absorption with
executed volume, replenishing rows, failed break, exhaustion) are recorded as that test's confirmation.

The score is on engine/ind/key_levels' scale (Σ candidate weights), so every existing reader (trade plans'
``WALL_MIN_SCORE``, the agents' facts) keeps its meaning; ``structural`` (0..1) is the family confluence of
engine/ind/sr_zones. Weights are research priors, NOT measured: refit them from measured reactions (touch → reversal
vs break, against random levels) — plan step 6.
"""

from __future__ import annotations

import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from engine.ind.key_levels import W_IB, W_WALL, _day_range, _f, candidates
from engine.ind.sr_zones import (
    CAP,
    CLUSTER_FRAC,
    CLUSTER_MAX,
    CLUSTER_MIN,
    FAMILY_WEIGHTS,
    _cluster,
    _orderflow,
    classify,
    pivots,
)

__all__ = ["Level", "LevelMap", "WallTracker", "replay_map"]

PER_SIDE = 3
MIN_HALF = 2.5  # a band is at least ±2.5 pts
ATR_BARS = 14
ATR_MIN = 3.0
TOL_ATR = 0.1
HOLD_ATR = 0.5
HOLD_BONUS = 0.5
HOLD_BONUS_MAX = 2.0
ACCEPT_BARS = 10  # ten consecutive 1-minute closes beyond the band = acceptance (role flips)
FLIP_PENALTY = 0.5
RETIRE_FLIPS = 3
REJ_K = 5  # a swing extreme: the highest high / lowest low of the 5 bars either side
REJ_ATR = 1.5
W_REJ = 2.0
W_OR = 2.0
W_ROUND_100 = 1.0
W_ROUND_500 = 1.5
OR_END_MIN = 9 * 60 + 30
IB_END_MIN = 10 * 60 + 15
MAP_REACH = 2.0  # pre-market levels kept within 2 × the mean daily range of the open
STRONG_SCORE = 7.0
MEDIUM_SCORE = 4.0
WALL_SPAN = 600.0  # strikes within ±600 pts of spot compete for the wall
WALL_STEP = 50.0  # Nifty strike interval
WALL_DOMINANCE = 1.3  # leader OI vs the median of its ±2 neighbouring strikes
WALL_ADJ = 0.7  # an adjacent strike with ≥ 70 % of the leader's OI widens the wall's band
WALL_PERSIST_MIN = 15
WALL_DEFEND = 1.05
WALL_ABANDON = 0.90
WALL_MIGRATE_PENALTY = 1.0
TODAY_SOURCES = ("today ", "IB ")


def _minute(t: Any) -> int | None:
    s = str(t or "")
    try:
        return int(s[11:13]) * 60 + int(s[14:16])
    except ValueError:
        return None


def _fixed(src: str) -> bool:
    """A reference fixed before the bell (not today's developing high / low / profile / IB / anchored VWAP)."""
    return not src.startswith(TODAY_SOURCES) and "vwap" not in src.lower()


def _hhmm(m: int | None) -> str:
    return "" if m is None else f"{m // 60:02d}:{m % 60:02d}"


@dataclass
class Level:
    id: str
    tier: str
    price: float
    low: float
    high: float
    role: str
    score: float
    sources: list[str]
    families: dict[str, float]
    created: str
    state: str = "UNTESTED"
    tests: int = 0
    holds: int = 0
    flips: int = 0
    role_since: str = ""
    touching: bool = False
    beyond: int = 0
    held_test: int = -1  # the test that already counted as a hold (one hold per test)
    events: list[str] = field(default_factory=list)
    confirmation: dict[str, Any] = field(default_factory=dict)
    wall: dict[str, Any] | None = None

    @property
    def structural(self) -> float:
        st = {f: min(1.0, v / CAP[f]) for f, v in self.families.items() if f in CAP}
        return round(sum(FAMILY_WEIGHTS[f] * s for f, s in st.items()), 3)

    def hold(self, at: str, why: str) -> None:
        """This test held: one hold (and at most ``HOLD_BONUS_MAX`` of score in all) per test."""
        self.state = "HELD"
        self.events.append(f"{at} {why}")
        if self.held_test == self.tests:
            return
        self.held_test = self.tests
        self.holds += 1
        if self.holds * HOLD_BONUS <= HOLD_BONUS_MAX:
            self.score = round(self.score + HOLD_BONUS, 2)

    def join(self, w: float, src: str, at: str) -> None:
        """Another reference at this level: more confluence; the price and band stay as created."""
        self.score = round(self.score + w, 2)
        self.sources.append(src)
        fam = classify(src)
        self.families[fam] = round(self.families.get(fam, 0.0) + w, 2)
        self.events.append(f"{at} + {src}")

    def out(self, last: float | None) -> dict[str, Any]:
        return {
            "id": self.id,
            "tier": self.tier,
            "price": round(self.price, 2),
            "low": round(self.low, 2),
            "high": round(self.high, 2),
            "area_low": round(self.low, 2),
            "area_high": round(self.high, 2),
            "role": self.role,
            "score": round(self.score, 2),
            "structural": self.structural,
            "families": dict(self.families),
            "strength": "Strong" if self.score >= STRONG_SCORE else "Medium" if self.score >= MEDIUM_SCORE else "Weak",
            "sources": list(self.sources),
            "state": self.state,
            "tests": self.tests,
            "holds": self.holds,
            "flips": self.flips,
            "created": self.created,
            "role_since": self.role_since,
            "events": self.events[-6:],
            "wall": None if self.wall is None else dict(self.wall),
            "confirmation": {
                "state": self.state,
                "orderflow": float(self.confirmation.get("orderflow") or 0.0),
                "events": [*list(self.confirmation.get("events") or []), *self.events[-3:]],
            },
            "dist": None if last is None else round(self.price - last, 1),
        }


class WallTracker:
    """The dominant call / put OI strike of the front expiry, with persistence, migration and defence.

    A wall is not "the highest OI above spot right now" (that jumps whenever price crosses a strike): the leader is
    taken over all strikes within ``WALL_SPAN`` of spot, a challenger must lead for ``WALL_PERSIST_MIN`` minutes
    before the wall is declared MIGRATED, and while futures trade within one strike step of it the OI change since
    the test began marks it DEFENDED (writers adding) or ABANDONED (writers covering)."""

    def __init__(self) -> None:
        self.walls: dict[str, dict[str, Any]] = {}  # "CE" / "PE" → current wall
        self.challenger: dict[str, tuple[float, int]] = {}  # kind → (strike, first minute it led)
        self.events: list[dict[str, Any]] = []

    @staticmethod
    def _leader(oi: Mapping[float, float]) -> tuple[float, float, float, float] | None:
        """(strike, oi, band low strike, band high strike) of the dominant strike."""
        if not oi:
            return None
        ks = sorted(oi)
        k = max(ks, key=lambda s: oi[s])
        i = ks.index(k)
        nb = [oi[ks[j]] for j in range(max(0, i - 2), min(len(ks), i + 3)) if j != i]
        med = statistics.median(nb) if nb else 0.0
        if med > 0 and oi[k] < WALL_DOMINANCE * med:
            return None  # no strike stands out: no wall
        lo = hi = k
        if i > 0 and oi[ks[i - 1]] >= WALL_ADJ * oi[k]:
            lo = ks[i - 1]
        if i + 1 < len(ks) and oi[ks[i + 1]] >= WALL_ADJ * oi[k]:
            hi = ks[i + 1]
        return k, oi[k], lo, hi

    def update(self, options: Mapping[str, Any], fut: float | None, minute: int | None) -> list[dict[str, Any]]:
        """Fold one chain snapshot in; returns the events it produced (OPEN / MIGRATED / DEFENDED / ABANDONED)."""
        basis = _f(((options or {}).get("desk") or {}).get("basis"))
        rows = [r for r in (options or {}).get("rows") or [] if _f(r.get("oi")) and _f(r.get("strike"))]
        if basis is None or not rows or fut is None or minute is None:
            return []
        exps = sorted({str(r.get("expiry")) for r in rows if r.get("expiry")})
        if exps:
            rows = [r for r in rows if str(r.get("expiry")) == exps[0]]
        spot = fut - basis
        new: list[dict[str, Any]] = []
        for kind in ("CE", "PE"):
            # a call wall is overhead supply, a put wall support below: calls at strikes from one step under spot up,
            # puts from one step over spot down (an at- or in-the-money put is not a floor under price)
            oi = {float(r["strike"]): float(r["oi"]) for r in rows
                  if r.get("type") == kind and abs(float(r["strike"]) - spot) <= WALL_SPAN
                  and (float(r["strike"]) >= spot - WALL_STEP if kind == "CE"
                       else float(r["strike"]) <= spot + WALL_STEP)}  # fmt: skip
            lead = self._leader(oi)
            cur = self.walls.get(kind)
            if cur is None:
                if lead is not None:
                    k, o, lo, hi = lead
                    self.walls[kind] = {"kind": kind, "strike": k, "oi": o, "band": (lo, hi), "basis": basis,
                                        "since": minute, "state": "HOLDING", "test_oi": None}  # fmt: skip
                    new.append({"event": "OPEN", **self._pub(kind, minute)})
                continue
            cur["oi"] = oi.get(cur["strike"], cur["oi"])
            # defence while price tests the wall (within one strike step of it, in futures terms)
            step = WALL_STEP
            wall_fut = cur["strike"] + cur["basis"]
            if abs(fut - wall_fut) <= step:
                if cur["test_oi"] is None:
                    cur["test_oi"] = cur["oi"]
                elif cur["state"] != "DEFENDED" and cur["oi"] >= WALL_DEFEND * cur["test_oi"]:
                    cur["state"] = "DEFENDED"
                    new.append({"event": "DEFENDED", **self._pub(kind, minute)})
                elif cur["state"] != "ABANDONED" and cur["oi"] <= WALL_ABANDON * cur["test_oi"]:
                    cur["state"] = "ABANDONED"
                    new.append({"event": "ABANDONED", **self._pub(kind, minute)})
            else:
                cur["test_oi"] = None
            # migration: a different leader that has led for WALL_PERSIST_MIN minutes
            if lead is None or lead[0] == cur["strike"]:
                self.challenger.pop(kind, None)
                continue
            ch = self.challenger.get(kind)
            if ch is None or ch[0] != lead[0]:
                self.challenger[kind] = (lead[0], minute)
                continue
            if minute - ch[1] >= WALL_PERSIST_MIN:
                old = cur["strike"]
                k, o, lo, hi = lead
                self.walls[kind] = {"kind": kind, "strike": k, "oi": o, "band": (lo, hi), "basis": basis,
                                    "since": minute, "state": "HOLDING", "test_oi": None, "from": old}  # fmt: skip
                self.challenger.pop(kind, None)
                new.append({"event": "MIGRATED", "from": old, **self._pub(kind, minute)})
        self.events.extend(new)
        return new

    def _pub(self, kind: str, minute: int) -> dict[str, Any]:
        w = self.walls[kind]
        return {"kind": kind, "strike": w["strike"], "band": list(w["band"]), "basis": round(w["basis"], 2),
                "oi": w["oi"], "state": w["state"], "at": _hhmm(minute)}  # fmt: skip

    def snapshot(self) -> list[dict[str, Any]]:
        return [{"kind": k, "strike": w["strike"], "band": list(w["band"]), "state": w["state"],
                 "since": _hhmm(w["since"]), "from": w.get("from"),
                 "futures_price": round(w["strike"] + w["basis"], 1)} for k, w in self.walls.items()]  # fmt: skip


class LevelMap:
    """One session's map. ``update`` is incremental and deterministic (a replay of the same bars and chains builds
    the same map), so a restarted live view that replays the day rebuilds it exactly."""

    def __init__(self) -> None:
        self.levels: list[Level] = []
        self.built = False
        self.n_closed = 0
        self.dist = CLUSTER_MIN
        self.reach = 0.0
        self.or_done = False
        self.ib_done = False
        self.walls = WallTracker()
        self.wall_level: dict[str, str] = {}  # kind → level id of the current wall
        self.swings_done: set[str] = set()  # bar times of the swing extremes already judged
        self.last_t: str | None = None
        self.last: float | None = None

    # -- construction -------------------------------------------------------------------------------
    def _new_id(self, tier: str, price: float) -> str:
        base = f"{tier[0]}{round(price):d}"
        ids = {lv.id for lv in self.levels}
        i, out = 1, base
        while out in ids:
            i += 1
            out = f"{base}-{i}"
        return out

    def _near(self, price: float) -> Level | None:
        """An active level whose band (± the cluster distance / 2) holds ``price``."""
        best = None
        for lv in self.levels:
            if lv.state == "RETIRED":
                continue
            d = abs(lv.price - price)
            if lv.low - self.dist / 2 <= price <= lv.high + self.dist / 2 and (
                best is None or d < abs(best.price - price)
            ):
                best = lv
        return best

    def _add(self, tier: str, price: float, lo: float, hi: float, w: float, src: str, at: str, last: float) -> Level:  # noqa: PLR0917
        host = self._near(price)
        if host is not None:
            if src.startswith("rejection") and any(x.startswith("rejection") for x in host.sources):
                # another rejection at a level that already rejected price: a hold, not new confluence
                host.hold(at, src)
                return host
            host.join(w, src, at)
            return host
        lo, hi = min(lo, price - MIN_HALF), max(hi, price + MIN_HALF)
        role = "SUPPORT" if price < last else "RESISTANCE"
        lv = Level(id=self._new_id(tier, price), tier=tier, price=price, low=lo, high=hi, role=role, score=round(w, 2),
                   sources=[src], families={classify(src): round(w, 2)}, created=at, role_since=at)  # fmt: skip
        self.levels.append(lv)
        return lv

    def _build(self, body: Mapping[str, Any], first: Mapping[str, Any]) -> None:
        """The pre-market map, from fixed references only (frozen for the session)."""
        open_px = float(first["o"])
        rng = _day_range(body)
        self.dist = min(CLUSTER_MAX, max(CLUSTER_MIN, CLUSTER_FRAC * rng))
        self.reach = rng
        at = _hhmm(_minute(first.get("t")))
        pre = {**body, "bars": [first], "indicators": {}, "profile": [], "options": {}}
        cands = [dict(c) for c in candidates(pre) if _fixed(str(c["source"]))]
        cands += pivots((list(body.get("previous") or []) or [None])[0])
        lo_r, hi_r = open_px - MAP_REACH * rng, open_px + MAP_REACH * rng
        k = 100.0 * int(lo_r // 100 + 1)
        while k <= hi_r:
            w = W_ROUND_500 if k % 500 == 0 else W_ROUND_100
            cands.append({"price": k, "low": k, "high": k, "weight": w, "source": f"round {k:.0f}"})
            k += 100.0
        cands = [c for c in cands if lo_r <= float(c["price"]) <= hi_r]
        for g in _cluster(cands, self.dist):
            fams: dict[str, float] = {}
            for c in g:
                f = classify(str(c["source"]))
                fams[f] = round(fams.get(f, 0.0) + float(c["weight"]), 2)
            srcs = [str(c["source"]) for c in sorted(g, key=lambda c: -float(c["weight"]))]
            if not set(fams) - {"pivots"}:
                continue  # a pivot alone is not a level
            if all(s.startswith("round ") or s.startswith("pivot ") for s in srcs) and not any(
                s.startswith("round ") and float(s.split()[1]) % 500 == 0 for s in srcs
            ):
                continue  # a bare 100-point round number (± a pivot) is not a level on its own
            wsum = sum(float(c["weight"]) for c in g)
            p = sum(float(c["price"]) * float(c["weight"]) for c in g) / wsum
            lo = min(min(float(c["low"]), float(c["price"])) for c in g)
            hi = max(max(float(c["high"]), float(c["price"])) for c in g)
            lo, hi = max(min(lo, p - MIN_HALF), p - self.dist / 2), min(max(hi, p + MIN_HALF), p + self.dist / 2)
            lv = Level(id=self._new_id("PRE", p), tier="PRE", price=round(p, 2), low=round(lo, 2), high=round(hi, 2),
                       role="SUPPORT" if p < open_px else "RESISTANCE", score=round(wsum, 2), sources=srcs,
                       families=fams, created=at, role_since=at)  # fmt: skip
            self.levels.append(lv)
        self.built = True

    # -- updates --------------------------------------------------------------------------------------
    def update(
        self,
        body: Mapping[str, Any],
        closed: Sequence[Mapping[str, Any]],
        ob: Mapping[str, Any] | None = None,
        now_ns: int | None = None,
        fut: float | None = None,
    ) -> None:
        """Fold in every newly closed 1-minute bar (and the chain in ``body["options"]``)."""
        if not closed:
            return
        if not self.built:
            self._build(body, closed[0])
        # by bar time, never by position: a caller's bar list can be shorter on a later call (a view rebuilt while
        # catching up), and re-reading bars by index then replayed them as new tests (2026-12-15 replay: 283 "tests")
        for i in range(len(closed)):
            t = str(closed[i].get("t"))
            if self.last_t is None or t > self.last_t:
                self._on_bar(closed, i, ob or {}, now_ns)
                self.last_t = t
        self.n_closed = len(closed)
        px = fut if fut is not None else float(closed[-1]["c"])
        self.last = px
        self._on_chain(body.get("options") or {}, px, _minute(closed[-1].get("t")))

    @staticmethod
    def _atr(bars: Sequence[Mapping[str, Any]]) -> float:
        rs = [float(b["h"]) - float(b["l"]) for b in bars[-ATR_BARS:]]
        return max(ATR_MIN, sum(rs) / len(rs)) if rs else ATR_MIN

    def _on_bar(self, closed: Sequence[Mapping[str, Any]], i: int, ob: Mapping[str, Any], now_ns: int | None) -> None:
        b = closed[i]
        upto = closed[: i + 1]
        atr = self._atr(upto)
        m = _minute(b.get("t"))
        at = _hhmm(m)
        c, h, lo = float(b["c"]), float(b["h"]), float(b["l"])
        # event levels: opening range, initial balance (created once their window has closed)
        if not self.or_done and m is not None and m + 1 >= OR_END_MIN:
            orw = [x for x in upto if (_minute(x.get("t")) or 0) < OR_END_MIN]
            if orw:
                orh, orl = max(float(x["h"]) for x in orw), min(float(x["l"]) for x in orw)
                self._add("EVENT", orh, orh - 0.2 * atr, orh, W_OR, "opening-range high", at, c)
                self._add("EVENT", orl, orl, orl + 0.2 * atr, W_OR, "opening-range low", at, c)
            self.or_done = True
        if not self.ib_done and m is not None and m + 1 >= IB_END_MIN:
            ibw = [x for x in upto if (_minute(x.get("t")) or 0) < IB_END_MIN]
            if ibw:
                ibh, ibl = max(float(x["h"]) for x in ibw), min(float(x["l"]) for x in ibw)
                self._add("EVENT", ibh, ibh - 0.2 * atr, ibh, W_IB, "IB high", at, c)
                self._add("EVENT", ibl, ibl, ibl + 0.2 * atr, W_IB, "IB low", at, c)
            self.ib_done = True
        # proven rejection swings: the bar REJ_K back, once both sides of it are known
        j = i - REJ_K
        if j >= REJ_K and str(closed[j].get("t")) not in self.swings_done:
            win = closed[j - REJ_K : i + 1]
            s = closed[j]
            sh, sl = float(s["h"]), float(s["l"])
            after = closed[j + 1 : i + 1]
            if sh >= max(float(x["h"]) for x in win) and sh - min(float(x["l"]) for x in after) >= REJ_ATR * atr:
                self.swings_done.add(str(s.get("t")))
                lv = self._add("EVENT", sh, sh - 0.25 * atr, sh, W_REJ, f"rejection high {str(s.get('t'))[11:16]}",
                               at, c)  # fmt: skip
                lv.events.append(f"{at} rejected from {sh:.0f}")
            elif sl <= min(float(x["l"]) for x in win) and max(float(x["h"]) for x in after) - sl >= REJ_ATR * atr:
                self.swings_done.add(str(s.get("t")))
                lv = self._add("EVENT", sl, sl, sl + 0.25 * atr, W_REJ, f"rejection low {str(s.get('t'))[11:16]}",
                               at, c)  # fmt: skip
                lv.events.append(f"{at} rejected from {sl:.0f}")
        # state machine
        tol = max(1.0, TOL_ATR * atr)
        for lv in self.levels:
            if lv.state == "RETIRED":
                continue
            sup = lv.role == "SUPPORT"
            touched = lo <= lv.high + tol and h >= lv.low - tol
            beyond = c < lv.low - tol if sup else c > lv.high + tol
            if touched and not lv.touching:
                lv.touching = True
                lv.tests += 1
                if lv.state in {"UNTESTED", "HELD", "FLIPPED", "TESTED"}:
                    lv.state = "TESTED"
                zd = {"price": lv.price, "low": lv.low, "high": lv.high}
                try:
                    of, ev, _ = _orderflow(zd, lv.role, ob, upto, now_ns, atr)
                except Exception:  # live confirmation is advisory; a malformed snapshot never breaks the map
                    of, ev = 0.0, []
                lv.confirmation = {"orderflow": round(of, 2), "events": ev, "at": at}
                lv.events.append(f"{at} test {lv.tests}")
            if beyond:
                lv.beyond += 1
                if lv.state != "BREAKING":
                    lv.state = "BREAKING"
                if lv.beyond >= ACCEPT_BARS:
                    lv.flips += 1
                    lv.role = "RESISTANCE" if sup else "SUPPORT"
                    lv.role_since = at
                    lv.beyond = 0
                    lv.touching = False
                    lv.score = round(max(0.5, lv.score - FLIP_PENALTY), 2)
                    if lv.flips >= RETIRE_FLIPS:
                        lv.state = "RETIRED"
                        lv.events.append(f"{at} retired (price chopped through it {lv.flips}×)")
                    else:
                        lv.state = "FLIPPED"
                        lv.events.append(f"{at} accepted beyond → now {lv.role.lower()}")
                continue
            if lv.state == "BREAKING":
                # back on the level's side before acceptance: a failed break, the strongest reaction there is
                if lv.beyond >= 2:
                    lv.hold(at, "failed break → held")
                else:
                    lv.state = "TESTED"
                lv.beyond = 0
                continue
            lv.beyond = 0
            away = c - lv.high if sup else lv.low - c
            if lv.touching and away >= HOLD_ATR * atr:
                lv.touching = False
                lv.hold(at, f"held ({away:.0f} pts away)")
            # a test ends only when price has LEFT the level (held: ≥ HOLD_ATR × ATR on its side; or accepted beyond),
            # not when one bar misses the band — otherwise a level price sits on counts a "test" every other minute

    def _on_chain(self, options: Mapping[str, Any], fut: float, minute: int | None) -> None:
        for e in self.walls.update(options, fut, minute):
            kind, at = str(e["kind"]), str(e["at"])
            w = self.walls.walls[kind]
            k_lo, k_hi = w["band"]
            p = w["strike"] + w["basis"]
            name = f"{'call' if kind == 'CE' else 'put'} OI wall {w['strike']:.0f}"
            if e["event"] in {"OPEN", "MIGRATED"}:
                if e["event"] == "MIGRATED":
                    old = self._by_id(self.wall_level.get(kind))
                    if old is not None:
                        old.score = round(max(0.5, old.score - WALL_MIGRATE_PENALTY), 2)
                        old.events.append(f"{at} {kind} wall migrated {e['from']:.0f} → {w['strike']:.0f}")
                        if old.wall is not None:
                            old.wall = {**old.wall, "state": "MIGRATED"}
                tier = "OPEN" if e["event"] == "OPEN" else "EVENT"
                nl = self._add(tier, round(p, 2), k_lo + w["basis"], k_hi + w["basis"], W_WALL,
                               name + (" (open)" if tier == "OPEN" else " (migrated)"), at, fut)  # fmt: skip
                nl.wall = {"kind": kind, "strike": w["strike"], "state": w["state"], "since": at}
                self.wall_level[kind] = nl.id
            else:
                lv = self._by_id(self.wall_level.get(kind))
                if lv is not None:
                    lv.wall = {**(lv.wall or {}), "state": e["event"]}
                    how = "added" if e["event"] == "DEFENDED" else "unwound"
                    lv.events.append(f"{at} {name} {e['event'].lower()} (OI {how} on the test)")
                    if e["event"] == "DEFENDED" and lv.holds * HOLD_BONUS < HOLD_BONUS_MAX:
                        lv.score = round(lv.score + HOLD_BONUS, 2)  # writers added on the test

    def _by_id(self, lid: str | None) -> Level | None:
        return next((lv for lv in self.levels if lv.id == lid), None) if lid else None

    # -- views ------------------------------------------------------------------------------------------
    def active(self, last: float | None = None) -> list[dict[str, Any]]:
        """Every live level within one mean daily range of price (what trade plans test location against)."""
        px = self.last if last is None else last
        if px is None:
            return []
        reach = self.reach or 2 * 60.0
        out = [lv.out(px) for lv in self.levels if lv.state != "RETIRED" and abs(lv.price - px) <= reach]
        return sorted(out, key=lambda z: z["price"])

    def zones(self, last: float | None = None) -> list[dict[str, Any]]:
        """The ≤ 3 strongest supports and resistances near price, by their own (acceptance-based) role."""
        out: list[dict[str, Any]] = []
        near = self.active(last)
        for role in ("SUPPORT", "RESISTANCE"):
            side = sorted((z for z in near if z["role"] == role), key=lambda z: (-z["score"], abs(z["dist"] or 0)))
            for rank, z in enumerate(side[:PER_SIDE], 1):
                out.append({**z, "rank": rank, "label": f"{'S' if role == 'SUPPORT' else 'R'}{rank}"})
        return sorted(out, key=lambda z: z["price"])

    def summary(self) -> dict[str, Any]:
        return {"levels": len([lv for lv in self.levels if lv.state != "RETIRED"]),
                "retired": len([lv for lv in self.levels if lv.state == "RETIRED"]),
                "walls": self.walls.snapshot(), "wall_events": self.walls.events[-10:]}  # fmt: skip


def replay_map(body: Mapping[str, Any]) -> LevelMap:
    """An archived session's map, rebuilt bar by bar from its own bars (the chain: the archived snapshot only)."""
    lm = LevelMap()
    bars = [b for b in body.get("bars") or [] if not b.get("forming") and b.get("c") is not None]
    for i in range(1, len(bars) + 1):
        lm.update(body if i == len(bars) else {**body, "options": {}}, bars[:i])
    return lm
