"""Why does the print-derived VWAP drift from the feed's ATP? (Indicators §4.6, Phase 7 gate)

    uv run python tools/vwap_diag.py /var/lib/galadriel/recordings/2026-12-02

Replays the futures quotes of the data stream only and compares, every minute, the feed ``atp`` with:
  * derived   — Σ Δvol·ltp / Σ Δvol from the first quote (what the desk does);
  * seeded    — the same, but the session's first volume increment priced at the feed ``atp`` (the
                quote carrying it can hold a stale ``ltp``);
  * mid_px    — Δvol priced at the mean of the previous and current ``ltp`` (conflation check).
Also reports the first quote (time, cumulative volume) and volume regressions or jumps.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.plumbing.recorder import Kind, read_stream
from tools.ob_replay import _meta


def main() -> int:
    session = Path(sys.argv[1])
    tk = _meta(session)["future"]["ticker"]
    first = None
    pv = v = pv_mid = 0.0
    seed_pv = seed_v = 0.0
    first_dv_pv: float | None = None
    first_moves: list[dict[str, object]] = []
    dvs: list[float] = []
    prev_vol = prev_ltp = None
    rows: list[dict[str, object]] = []
    jumps: list[tuple[int, float]] = []
    regress = 0
    next_min = None
    # "desk": exactly what the Orderbook Desk now does (52f993f) — in-session prints only (last_traded_time
    # at or after the open), with the pre-open block priced at the feed ATP on the first in-session quote
    import datetime as _dt0  # noqa: PLC0415

    ist0 = _dt0.timezone(_dt0.timedelta(hours=5, minutes=30))
    open_s = int(_dt0.datetime.combine(_dt0.date.fromisoformat(session.name), _dt0.time(9, 15), ist0).timestamp())
    base_vol: float | None = None
    desk_started = False
    dpv = dvol = dpv_mid = 0.0
    for rec in read_stream(session / "data.galrec"):
        if rec.kind is not Kind.JSON:
            continue
        m = rec.json()
        if not isinstance(m, dict) or m.get("symbol") != tk:
            continue
        vol, ltp, atp = m.get("vol_traded_today"), m.get("ltp"), m.get("avg_trade_price")
        if vol is None or ltp is None:
            continue
        vol, ltp = float(vol), float(ltp)
        if first is None:
            base_vol = vol
            first = {"local_ns": rec.local_ns, "vol": vol, "ltp": ltp, "atp": atp}
            prev_vol, prev_ltp = vol, ltp
            next_min = rec.local_ns - rec.local_ns % 60_000_000_000 + 60_000_000_000
            continue
        dv = vol - (prev_vol or 0.0)
        if dv and len(first_moves) < 12:
            keep = ("ltp", "avg_trade_price", "vol_traded_today", "last_traded_time", "exch_feed_time", "open_price")
            first_moves.append({"local_ns": rec.local_ns, "exch_ns": rec.exch_ns, **{k: m.get(k) for k in keep}})
        if dv > 0 and not seed_v and atp:
            seed_pv, seed_v = dv * float(atp), dv  # first volume of the session, priced at the feed ATP
        if dv > 0 and seed_v:
            dvs.append(dv)
        ltt = m.get("last_traded_time")
        if dv > 0 and ltt is not None and int(ltt) >= open_s:
            if not desk_started:
                desk_started = True
                block = (vol - dv) - (base_vol or 0.0)
                if block > 0 and atp:
                    dpv += block * float(atp)
                    dpv_mid += block * float(atp)
                    dvol += block
            dpv += dv * ltp
            dpv_mid += dv * (ltp + (prev_ltp or ltp)) / 2
            dvol += dv
        if dv < 0:
            regress += 1
        elif dv > 0:
            pv += dv * ltp
            v += dv
            pv_mid += dv * (ltp + (prev_ltp or ltp)) / 2
            if first_dv_pv is None:
                first_dv_pv = dv * ltp
            if dv > 200_000:
                jumps.append((rec.local_ns, dv))
        prev_vol, prev_ltp = max(vol, prev_vol or 0.0), ltp
        if next_min is not None and rec.local_ns >= next_min and atp and v:
            a = float(atp)
            rows.append(
                {
                    "t": rec.local_ns,
                    "atp": a,
                    "derived": round(pv / v - a, 3),
                    "seeded": round((pv - (first_dv_pv or 0.0) + seed_pv) / v - a, 3) if seed_v else None,
                    "mid_px": round(pv_mid / v - a, 3),
                    "desk": round(dpv / dvol - a, 3) if dvol else None,
                    "desk_mid": round(dpv_mid / dvol - a, 3) if dvol else None,
                    "vol_seen": v,
                    "vol_feed": vol,
                }
            )
            next_min += 60_000_000_000

    # where in the day the drift sits, and how large each feed push (one conflated "print") is
    by_half_hour: dict[str, list[float]] = {}
    import datetime as _dt  # noqa: PLC0415

    ist = _dt.timezone(_dt.timedelta(hours=5, minutes=30))
    for r in rows:
        t = _dt.datetime.fromtimestamp(int(r["t"]) / 1e9, ist)  # type: ignore[call-overload]
        key = f"{t.hour:02d}:{30 * (t.minute // 30):02d}"
        if r["desk"] is not None:
            by_half_hour.setdefault(key, []).append(abs(float(r["desk"])))  # type: ignore[arg-type]
    drift_by_half_hour = {
        k: [round(max(v), 3), round(sorted(v)[len(v) // 2], 3), len(v)] for k, v in sorted(by_half_hour.items())
    }
    ds = sorted(dvs)
    bundle = [ds[int(f * (len(ds) - 1))] for f in (0.5, 0.9, 0.99)] if ds else None

    def within(key: str) -> float | None:
        xs = [abs(float(r[key])) for r in rows if r[key] is not None]  # type: ignore[arg-type]
        return round(sum(1 for x in xs if x <= 0.5) / len(xs), 3) if xs else None

    def q(key: str) -> list[float]:
        s = sorted(abs(float(r[key])) for r in rows if r[key] is not None)  # type: ignore[arg-type]
        return [s[int(f * (len(s) - 1))] for f in (0.5, 0.9, 1.0)] if s else []

    print(
        json.dumps(
            {
                "first_quote": first,
                "minutes": len(rows),
                "abs_drift_p50_p90_max": {k: q(k) for k in ("derived", "mid_px", "desk", "desk_mid")},
                "within_0_5": {k: within(k) for k in ("desk", "desk_mid")},
                "volume_regressions": regress,
                "drift_by_half_hour_max_median_n": drift_by_half_hour,
                "pushes_with_volume": len(dvs),
                "contracts_per_push_p50_p90_p99": bundle,
                "volume_jumps_over_200k": jumps[:10],
                "first_moves": first_moves,
                "first_rows": rows[:5],
                "last_rows": rows[-3:],
            },
            indent=1,
            default=str,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
