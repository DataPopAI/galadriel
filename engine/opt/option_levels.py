"""Options-based support / resistance map (owner 2026-12-19 20:03): the levels drawn on the chart and analysed by the
S/R battle engine come from where option writers and dealers are positioned, not from the price-only level map.

From the nearest-expiry chain (strike, type, OI, gamma):

* **Put walls** PW1, PW2 — the two strikes below the spot with the highest put-OI score (writers defend them: support).
* **Call walls** CW1, CW2 — the two strikes above the spot with the highest call-OI score (resistance).
* **Score** (owner 2026-12-19 21:25: rank by closeness as well as by OI) = OI × exp(−distance / L),
  L = ``PROX_SCALE`` × spot (0.8 %, ≈ 205 pts at 25,600). On 18 Dec at the open the plain-OI ranking put both put
  walls on far 25000 (the most OI, 650 pts away) and the 25600 wall that held the low only reached the map at 10:04.
* **Fixed map** (owner 2026-12-19 22:37): distance is measured from the ANCHOR — the spot at the session's first
  chain — not the live price, and only strikes within the day's expected range (``band_pts``: the larger p90 move from
  the open, engine/ind/expected_range.py; ``BAND_DEFAULT`` × spot until it is known) are walls. Put walls are below
  the anchor, call walls above it; a wall the price crosses stays drawn and flips role. Following the live price made
  18 Dec's walls change ~18 times. The anchor moves only if the spot leaves the band (all slots are then chosen
  again).
* **Gamma flip** FLIP — where the per-strike net gamma exposure, smoothed over three strikes,
  ``(call OI·Γ − put OI·Γ)·S²·1 %``, changes sign nearest the spot (dealers short gamma below it: moves extend;
  long gamma above it: moves damp). An approximation from the strike profile.

Strikes are on the index; each level is drawn on the futures chart at ``strike + basis`` (futures − spot at that
snapshot). 18 Dec 2026: the 25600 put strike (6.86 M put OI at the open, the gamma flip between 25600 and 25650)
was the day's low at 25585 on futures.

**Stability** (the old map kept changing): a slot keeps its strike until another strike's OI is at least
``REPLACE_RATIO`` × the held strike's OI at a check at least ``HOLD_MIN`` minutes after the slot last changed; the flip
moves only by ≥ ``FLIP_MOVE`` index points, on the same hold. Checks run at most once a minute.
"""

from __future__ import annotations

import datetime as dt
import itertools
import math
from collections.abc import Mapping, Sequence
from typing import Any

__all__ = ["FLIP_MOVE", "HOLD_MIN", "PROX_SCALE", "REPLACE_RATIO", "WALL_RANGE", "OptionLevels", "strike_table"]

REPLACE_RATIO = 1.2
PROX_SCALE = 0.008  # distance decay of a wall's score, as a fraction of the spot
WALL_RANGE = 0.03  # strikes farther than this fraction of the spot are never walls
BAND_DEFAULT = 0.01  # the expected-range band (fraction of the spot) until today's p90 band is known
FLIP_MERGE = 15.0  # a gamma flip this close (index points) to a wall is drawn as part of that wall, not a level
HOLD_MIN = 15
FLIP_MOVE = 50.0
SLOTS = ("PW1", "PW2", "FLIP", "CW1", "CW2")


def _f(x: Any) -> float | None:
    try:
        return None if x is None else float(x)
    except (TypeError, ValueError):
        return None


def strike_table(rows: Sequence[Mapping[str, Any]], expiry: str | None = None) -> dict[float, dict[str, float]]:
    """strike → {ce_oi, pe_oi, ce_g, pe_g} for one expiry (the nearest in the rows when not given)."""
    exps = sorted({str(r.get("expiry")) for r in rows if r.get("expiry")})
    want = expiry or (exps[0] if exps else None)
    out: dict[float, dict[str, float]] = {}
    for r in rows:
        if want is not None and r.get("expiry") is not None and str(r.get("expiry")) != want:
            continue
        k = _f(r.get("strike"))
        kind = str(r.get("type") or r.get("option_type") or "").upper()
        if k is None or kind not in ("CE", "PE"):
            continue
        d = out.setdefault(k, {"ce_oi": 0.0, "pe_oi": 0.0, "ce_g": 0.0, "pe_g": 0.0})
        d[f"{kind.lower()}_oi"] = _f(r.get("oi")) or 0.0
        d[f"{kind.lower()}_g"] = _f(r.get("gamma")) or 0.0
    return out


def _flip(tab: Mapping[float, Mapping[str, float]], spot: float) -> float | None:
    ks = sorted(tab)
    if len(ks) < 4 or not any(tab[k]["ce_g"] or tab[k]["pe_g"] for k in ks):
        return None
    raw = [(tab[k]["ce_oi"] * tab[k]["ce_g"] - tab[k]["pe_oi"] * tab[k]["pe_g"]) * spot * spot * 0.01 for k in ks]
    sm = [sum(raw[max(0, i - 1) : i + 2]) for i in range(len(raw))]
    best: tuple[float, float] | None = None
    for i in range(len(ks) - 1):
        a, b = sm[i], sm[i + 1]
        if (a < 0 <= b) or (a > 0 >= b):
            x = ks[i] + (ks[i + 1] - ks[i]) * (abs(a) / (abs(a) + abs(b))) if a != b else ks[i]
            if best is None or abs(x - spot) < abs(best[0] - spot):
                best = (x, abs(x - spot))
    return None if best is None else round(best[0], 1)


class OptionLevels:
    """The options map, updated from chain snapshots and drawn as zones (the level-map zone format)."""

    def __init__(
        self, wall_range: float = WALL_RANGE, prox_scale: float = PROX_SCALE, flip_move: float = FLIP_MOVE
    ) -> None:
        # the cap on the wall band and the closeness decay (fractions of the spot) and the gamma flip's minimum move
        # (price units): the intraday defaults; the swing levels pass their own (engine/ind/swing_levels.py)
        self.wall_range, self.prox_scale, self.flip_move = float(wall_range), float(prox_scale), float(flip_move)
        self.slots: dict[str, dict[str, Any]] = {}  # slot → {strike, oi, since}
        self.basis: float | None = None
        self.last_check: dt.datetime | None = None
        self.max_oi = 0.0
        self.changes: list[dict[str, Any]] = []
        self.anchor: float | None = None  # spot at the session's first chain (owner 2026-12-19 22:37)
        self.band_pts: float | None = None  # today's expected-range p90 move, index points

    @property
    def built(self) -> bool:
        return bool(self.slots)

    def update(self, now: dt.datetime, options: Mapping[str, Any], fut: float | None) -> None:
        rows = list(options.get("rows") or [])
        spot = _f(options.get("spot"))
        if not rows or spot is None:
            return
        if self.last_check is not None and now - self.last_check < dt.timedelta(minutes=1):
            return
        self.last_check = now
        basis = None if fut is None else fut - spot
        if basis is None:
            basis = _f((options.get("desk") or {}).get("basis"))
        if basis is not None:
            self.basis = basis
        tab = strike_table(rows)
        if not tab:
            return
        self.max_oi = max([max(d["ce_oi"], d["pe_oi"]) for d in tab.values()] or [0.0])
        band = min(self.band_pts or BAND_DEFAULT * spot, self.wall_range * spot)
        if self.anchor is None:
            self.anchor = spot
        elif abs(spot - self.anchor) > band:  # the price left the day's expected range: choose the walls again
            self.changes.append({"t": now.isoformat(), "slot": "ANCHOR", "from": self.anchor, "to": spot})
            self.anchor = spot
            for sl in ("PW1", "PW2", "CW1", "CW2"):
                self.slots.pop(sl, None)
        anc = self.anchor
        scale = self.prox_scale * anc

        def score(k: float, oi: float) -> float:
            return oi * math.exp(-abs(k - anc) / scale)

        near = {k: d for k, d in tab.items() if abs(k - anc) <= band}
        # owner 2026-12-20 00:44: a strike within one strike step of the anchor may be either wall — it goes to the
        # side where its score (OI × closeness) is bigger, and one strike is never both a put and a call wall
        ks = sorted(tab)
        step = min((b - a for a, b in itertools.pairwise(ks) if b > a), default=50.0)
        pside: dict[float, float] = {}
        cside: dict[float, float] = {}
        for k, d in near.items():
            ps = score(k, d["pe_oi"]) if k < anc + step and d["pe_oi"] > 0 else None
            cs = score(k, d["ce_oi"]) if k > anc - step and d["ce_oi"] > 0 else None
            if ps is not None and (cs is None or ps >= cs):
                pside[k] = d["pe_oi"]
            elif cs is not None:
                cside[k] = d["ce_oi"]
        puts = sorted(pside.items(), key=lambda x: -score(*x))
        calls = sorted(cside.items(), key=lambda x: -score(*x))
        want = {"PW1": puts[0] if puts else None, "PW2": puts[1] if len(puts) > 1 else None,
                "CW1": calls[0] if calls else None, "CW2": calls[1] if len(calls) > 1 else None}  # fmt: skip
        for slot, cand in want.items():
            if cand is None:
                continue
            k, oi = cand
            held = self.slots.get(slot)
            side = "pe_oi" if slot.startswith("PW") else "ce_oi"
            sib = next((s for s, v in self.slots.items() if s != slot and v["strike"] == k), None)
            if sib is not None and sib[:2] != slot[:2]:  # held by a wall of the other side: never two walls
                continue
            if held is None:
                if sib is None:  # the other wall of the same side may already hold this strike
                    self.slots[slot] = {"strike": k, "oi": oi, "since": now}
                continue
            held_oi = tab.get(held["strike"], {}).get(side, 0.0)
            held["oi"] = held_oi
            if (
                k != held["strike"]
                and now - held["since"] >= dt.timedelta(minutes=HOLD_MIN)
                and score(k, oi) >= REPLACE_RATIO * max(score(held["strike"], held_oi), 1.0)
            ):
                self.changes.append({"t": now.isoformat(), "slot": slot, "from": held["strike"], "to": k})
                if sib is not None:  # the two walls of one side swap ranks
                    self.slots[sib] = {"strike": held["strike"], "oi": held_oi, "since": now}
                self.slots[slot] = {"strike": k, "oi": oi, "since": now}
        fl = _flip(tab, spot)
        if fl is not None:
            held = self.slots.get("FLIP")
            if held is None:
                self.slots["FLIP"] = {"strike": fl, "oi": 0.0, "since": now}
            elif abs(fl - held["strike"]) >= self.flip_move and now - held["since"] >= dt.timedelta(minutes=HOLD_MIN):
                self.changes.append({"t": now.isoformat(), "slot": "FLIP", "from": held["strike"], "to": fl})
                self.slots["FLIP"] = {"strike": fl, "oi": 0.0, "since": now}

    def zones(self, last: float | None, atr5: float | None = None) -> list[dict[str, Any]]:
        """The map as chart / battle zones: one id per strike; role by side of the price; a gamma flip within
        ``FLIP_MERGE`` of a wall is folded into that wall."""
        if not self.slots:
            return []
        b = self.basis or 0.0
        half = max(3.0, 0.1 * (atr5 or 0.0))
        out: list[dict[str, Any]] = []
        fl = self.slots.get("FLIP")
        walls = [float(v["strike"]) for k, v in self.slots.items() if k != "FLIP"]
        merged = fl is not None and any(abs(float(fl["strike"]) - w) <= FLIP_MERGE for w in walls)
        for slot in SLOTS:
            s = self.slots.get(slot)
            if s is None or (slot == "FLIP" and merged):
                continue
            k = float(s["strike"])
            px = round(k + b, 1)
            role = "SUPPORT" if last is None or px < last else "RESISTANCE"
            oi = float(s.get("oi") or 0.0)
            score = 2.0 + 4.0 * (oi / self.max_oi if self.max_oi else 0.0) if slot != "FLIP" else 4.0
            kind = {"PW": "put wall", "CW": "call wall"}.get(slot[:2], "gamma flip (approx.)")
            # the chart is futures: the index strike is drawn at strike + basis (owner asked 2026-12-19 21:25 why
            # the 25600 put wall printed 25634 — say so on the label)
            src = [f"{kind} {k:g} strike ({b:+.0f} basis → futures {px:.0f})"]
            if slot != "FLIP":
                src.append(f"{'put' if slot.startswith('PW') else 'call'} OI {oi / 1e6:.2f} M")
                if fl is not None and merged and abs(float(fl["strike"]) - k) <= FLIP_MERGE:
                    src.append(f"gamma flip ≈ {float(fl['strike']):.0f}")
            else:
                src.append("net GEX changes sign")
            out.append({
                # one id per strike (owner 2026-12-20 00:44): a wall that changes rank or side stays the same level
                # for the battle engine, so one move is never read at two "levels"
                "id": f"OW_{k:g}" if slot != "FLIP" else f"OFLIP_{k:.0f}",
                "price": px, "low": round(px - half, 1), "high": round(px + half, 1),
                "role": role, "state": "ACTIVE", "score": round(score, 2), "sources": src, "kind": kind,
                "slot": slot, "strike": k, "basis": round(b, 1), "oi": oi, "structural": True,
                "wall": {"state": "PRESENT"} if slot != "FLIP" else None,
                "since": s["since"].isoformat() if isinstance(s["since"], dt.datetime) else s["since"],
                "dist": None if last is None else round(px - last, 1),
            })  # fmt: skip
        sup = sorted((z for z in out if z["role"] == "SUPPORT"), key=lambda z: -z["price"])
        res = sorted((z for z in out if z["role"] == "RESISTANCE"), key=lambda z: z["price"])
        for rank, z in enumerate(sup, 1):
            z["rank"], z["label"] = rank, f"S{rank} {z['slot']}"
        for rank, z in enumerate(res, 1):
            z["rank"], z["label"] = rank, f"R{rank} {z['slot']}"
        return sorted(out, key=lambda z: z["price"])

    def summary(self) -> dict[str, Any]:
        return {"slots": {k: {"strike": v["strike"], "oi": v["oi"]} for k, v in self.slots.items()},
                "basis": self.basis, "anchor": self.anchor,
                "band_pts": self.band_pts, "changes": self.changes[-20:]}  # fmt: skip
