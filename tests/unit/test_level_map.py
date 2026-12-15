"""The frozen support / resistance map (engine/ind/level_map.py)."""

from __future__ import annotations

import datetime as dt
from typing import Any

from engine.ind.level_map import ACCEPT_BARS, WALL_PERSIST_MIN, LevelMap, WallTracker, replay_map


def _bar(  # noqa: PLR0917
    m: int, o: float, h: float, lo: float, c: float, v: float = 100.0
) -> dict[str, Any]:
    t = dt.datetime(2026, 12, 15, 9, 15) + dt.timedelta(minutes=m)
    return {"t": t.strftime("%Y-%m-%dT%H:%M:00+05:30"), "o": o, "h": h, "l": lo, "c": c, "v": v}


def _body(bars: list[dict[str, Any]], options: dict[str, Any] | None = None) -> dict[str, Any]:
    prev = {"session_date": "2026-12-14", "high": 26100.0, "low": 25900.0, "close": 26010.0, "poc": 25980.0,
            "vah": 26050.0, "val": 25940.0}  # fmt: skip
    return {"session": {"date": "2026-12-15"}, "bars": bars, "previous": [prev], "indicators": {},
            "profile": [], "profile_prev": [], "sr": [], "history": [], "options": options or {},
            "level_context": {}}  # fmt: skip


def _walk(path: list[float]) -> list[dict[str, Any]]:
    out, p = [], path[0]
    for m, c in enumerate(path):
        out.append(_bar(m, p, max(p, c) + 2, min(p, c) - 2, c))
        p = c
    return out


def test_premarket_map_is_frozen_and_today_sources_excluded() -> None:
    bars = _walk([26000.0 + (i % 7) for i in range(10)] + [26000.0 + 4 * i for i in range(60)])
    lm = LevelMap()
    lm.update(_body(bars[:1]), bars[:1])
    first = {lv.id: (lv.price, lv.low, lv.high) for lv in lm.levels}
    assert any("prev-day high" in " ".join(lv.sources) for lv in lm.levels)
    assert not any(s.startswith(("today ", "IB ")) for lv in lm.levels for s in lv.sources)
    for i in range(2, len(bars) + 1):
        lm.update(_body(bars[:i]), bars[:i])
    for lv in lm.levels:
        if lv.id in first:
            assert (lv.price, lv.low, lv.high) == first[lv.id]  # nothing created before the bell ever moves


def test_role_flips_only_on_acceptance_and_a_poke_is_a_failed_break() -> None:
    # support at the previous day's low 25,900: poke 3 bars below, then back above
    path = [25930.0] * 5 + [25915, 25905, 25880, 25878, 25879, 25910, 25925, 25935] + [25935.0] * 5
    bars = _walk(path)
    lm = LevelMap()
    for i in range(1, len(bars) + 1):
        lm.update(_body(bars[:i]), bars[:i])
    pdl = next(lv for lv in lm.levels if any("prev-day low" in s for s in lv.sources))
    assert pdl.role == "SUPPORT"
    assert pdl.state == "HELD"
    assert pdl.holds >= 1
    # now accept below for ACCEPT_BARS closes: the role flips once
    path2 = path + [25880.0] * (ACCEPT_BARS + 2)
    bars2 = _walk(path2)
    lm2 = LevelMap()
    for i in range(1, len(bars2) + 1):
        lm2.update(_body(bars2[:i]), bars2[:i])
    pdl2 = next(lv for lv in lm2.levels if any("prev-day low" in s for s in lv.sources))
    assert pdl2.role == "RESISTANCE"
    assert pdl2.state == "FLIPPED"
    assert pdl2.flips == 1


def test_opening_range_and_ib_levels_are_created_once_their_window_closes() -> None:
    path = [26000.0 + (5 if i % 2 else -5) + (30 if i == 7 else 0) for i in range(70)]
    bars = _walk(path)
    lm = LevelMap()
    for i in range(1, 15):
        lm.update(_body(bars[:i]), bars[:i])
    assert not any("opening-range" in s for lv in lm.levels for s in lv.sources)
    lm.update(_body(bars[:15]), bars[:15])  # the 09:29 bar closed
    assert any("opening-range high" in s for lv in lm.levels for s in lv.sources)
    assert not any(s == "IB high" for lv in lm.levels for s in lv.sources)
    lm.update(_body(bars[:60]), bars[:60])
    assert any(s == "IB high" for lv in lm.levels for s in lv.sources)


def test_zones_shape_ids_and_three_a_side() -> None:
    bars = _walk([26000.0 + (i % 5) for i in range(30)])
    lm = LevelMap()
    lm.update(_body(bars), bars)
    zs = lm.zones()
    for role in ("SUPPORT", "RESISTANCE"):
        assert len([z for z in zs if z["role"] == role]) <= 3
    for z in zs:
        for k in ("id", "price", "low", "high", "role", "rank", "label", "score", "sources", "state", "strength"):
            assert k in z
        assert z["low"] <= z["price"] <= z["high"]
    assert len({z["id"] for z in zs}) == len(zs)


def _chain(oi_ce: dict[float, float], oi_pe: dict[float, float]) -> dict[str, Any]:
    rows = [{"type": "CE", "strike": k, "oi": v, "expiry": "2026-12-16"} for k, v in oi_ce.items()]
    rows += [{"type": "PE", "strike": k, "oi": v, "expiry": "2026-12-16"} for k, v in oi_pe.items()]
    return {"desk": {"basis": 100.0}, "rows": rows}


def test_wall_needs_persistence_to_migrate_and_defence_is_measured() -> None:
    ks = [25700.0 + 50 * i for i in range(13)]
    base = dict.fromkeys(ks, 100.0)
    ce = {**base, 26100.0: 500.0}
    pe = {**base, 25700.0: 500.0}
    wt = WallTracker()
    ev = wt.update(_chain(ce, pe), 26050.0, 600)
    assert {e["event"] for e in ev} == {"OPEN"}
    assert wt.walls["CE"]["strike"] == 26100.0
    # a challenger leads briefly: no migration
    ce2 = {**ce, 26200.0: 700.0}
    for m in range(601, 601 + WALL_PERSIST_MIN - 2):
        assert not [e for e in wt.update(_chain(ce2, pe), 26050.0, m) if e["event"] == "MIGRATED"]
    wt.update(_chain(ce, pe), 26050.0, 620)  # the old leader is back: the challenge resets
    assert wt.walls["CE"]["strike"] == 26100.0
    got = []
    for m in range(621, 621 + WALL_PERSIST_MIN + 2):
        got += wt.update(_chain(ce2, pe), 26050.0, m)
    assert any(e["event"] == "MIGRATED" and e["from"] == 26100.0 for e in got)
    # defence: futures test the put wall (25,700 + basis 100 = 25,800) and put OI is added
    wt.update(_chain(ce2, pe), 25810.0, 700)
    ev = wt.update(_chain(ce2, {**pe, 25700.0: 560.0}), 25805.0, 701)
    assert any(e["event"] == "DEFENDED" and e["kind"] == "PE" for e in ev)


def test_wall_enters_the_map_and_replay_matches_incremental() -> None:
    ks = [25700.0 + 50 * i for i in range(13)]
    ch = _chain({**dict.fromkeys(ks, 100.0), 26300.0: 900.0}, {**dict.fromkeys(ks, 100.0), 25700.0: 900.0})
    bars = _walk([26000.0 + (i % 9) for i in range(40)])
    lm = LevelMap()
    for i in range(1, len(bars) + 1):
        lm.update(_body(bars[:i], ch if i == len(bars) else None), bars[:i])
    assert any(lv.wall is not None and lv.wall["kind"] == "CE" for lv in lm.levels)
    rp = replay_map(_body(bars, ch))
    assert [(lv.id, lv.price, lv.state) for lv in rp.levels] == [(lv.id, lv.price, lv.state) for lv in lm.levels]


def test_price_sitting_on_a_level_is_one_test_not_one_per_bar() -> None:
    # price oscillates a few points around the previous-day low (25,900) for 60 minutes, never leaving it
    path = [25940.0] * 3 + [25900.0 + (4 if i % 2 else -4) for i in range(60)]
    bars = _walk(path)
    lm = LevelMap()
    for i in range(1, len(bars) + 1):
        lm.update(_body(bars[:i]), bars[:i])
    pdl = next(lv for lv in lm.levels if any("prev-day low" in s for s in lv.sources))
    assert pdl.tests <= 2


def test_put_wall_is_never_above_spot() -> None:
    ks = [25700.0 + 50 * i for i in range(13)]
    pe = {**dict.fromkeys(ks, 100.0), 26200.0: 900.0, 25750.0: 400.0}  # the biggest put OI is in the money
    ce = {**dict.fromkeys(ks, 100.0), 26200.0: 500.0}
    wt = WallTracker()
    wt.update(_chain(ce, pe), 26050.0, 600)  # spot 25,950
    assert wt.walls["PE"]["strike"] <= 25950.0 + 50
    assert wt.walls["CE"]["strike"] >= 25950.0 - 50


def test_a_shorter_bar_list_never_replays_bars() -> None:
    path = [25930.0] * 5 + [25915, 25905, 25880, 25878, 25879, 25910, 25925, 25935] + [25935.0] * 5
    bars = _walk(path)
    a, b = LevelMap(), LevelMap()
    for i in range(1, len(bars) + 1):
        a.update(_body(bars[:i]), bars[:i])
        b.update(_body(bars[:i]), bars[:i])
        b.update(_body(bars[: max(1, i - 6)]), bars[: max(1, i - 6)])  # a rebuilt, shorter view in between
    assert [(lv.id, lv.tests, lv.holds, lv.state) for lv in a.levels] == [
        (lv.id, lv.tests, lv.holds, lv.state) for lv in b.levels
    ]
