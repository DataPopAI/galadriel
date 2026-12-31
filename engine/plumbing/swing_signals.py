"""The VWAP Confluence signal, live, for the TBT watchlist (owner 2027-01-01; engine/strat/vwap_signal.py).

A gateway background thread: every few seconds in the session it feeds each Tier A stock's newly closed 15-minute
candles (owner 2027-01-01 01:38) to its engine. The candles are built from the chart line's live minute bars
(state/swing/bars_live.json, written by the recorder), the future's classified flow per minute
(state/swing/flow_live.json) and footprint (state/swing/flow_cells_<day>.jsonl); the slower context is the minute
refresh's levels with their GEX and the CE / PE premium bias. The events are saved to state/swing/signals_<day>.json,
so they survive a restart and show whether or not anyone is watching (the chart's Signal button only shows or hides
them). Display only: nothing reaches the Risk desk or Execution.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from engine.plumbing.clock import IST
from engine.strat.vwap_signal import TF_MIN, Ctx, VwapSignal, candles

log = logging.getLogger("galadriel.swing")
CLOSE_GRACE_SEC = 8.0  # a minute is fed this long after it ends, so its flow and footprint have arrived
EVERY_SEC = 5.0
_engines: dict[str, VwapSignal] = {}
_cells: dict[str, Any] = {"day": None, "pos": 0, "by": {}}  # name → minute epoch → cells (incremental read)


def signals_path(state: Path, day: dt.date) -> Path:
    return state / "swing" / f"signals_{day.isoformat()}.json"


def read_signals(state: Path, day: dt.date) -> dict[str, Any]:
    try:
        return dict(json.loads(signals_path(state, day).read_text()).get("stocks") or {})
    except (OSError, ValueError):
        return {}


def _json(path: Path) -> dict[str, Any]:
    try:
        return dict(json.loads(path.read_text()))
    except (OSError, ValueError):
        return {}


def _read_cells(state: Path, day: dt.date) -> dict[str, dict[int, list[Any]]]:
    if _cells["day"] != day:
        _cells.update(day=day, pos=0, by={})
    p = state / "swing" / f"flow_cells_{day.isoformat()}.jsonl"
    try:
        with p.open() as fh:
            fh.seek(_cells["pos"])
            for line in fh:
                if not line.endswith("\n"):
                    break  # a line still being written: read it next time
                _cells["pos"] += len(line.encode())
                try:
                    rec = json.loads(line)
                    _cells["by"].setdefault(str(rec["n"]), {}).setdefault(int(rec["m"]), []).extend(rec.get("c") or [])
                except (ValueError, KeyError, TypeError):
                    continue
    except OSError:
        pass
    by: dict[str, dict[int, list[Any]]] = _cells["by"]
    return by


def ctx_for(name: str, levels_body: Mapping[str, Any] | None, bias: Mapping[str, Any] | None) -> Ctx:
    lv = levels_body or {}
    return Ctx(atr=lv.get("atr"), levels=list(lv.get("levels") or []), gex=lv.get("gex"),
               bias=(bias or {}).get("strong"))  # fmt: skip


def step(state: Path, names: Sequence[str], now: dt.datetime, levels_of: Callable[[str], Mapping[str, Any] | None],
         ) -> dict[str, Any]:  # fmt: skip
    """One pass: feed every stock's newly closed minutes, save the day's events. Returns the saved body."""
    from engine.plumbing.swing_view import read_bias  # noqa: PLC0415

    day = now.date()
    bars = _json(state / "swing" / "bars_live.json")
    flows = _json(state / "swing" / "flow_live.json")
    if bars.get("day") != day.isoformat():
        return {}
    cells = _read_cells(state, day)
    bias_all = read_bias(state)
    saved = read_signals(state, day)
    out: dict[str, Any] = {}
    for n in names:
        try:
            eng = _engines.get(n)
            rows = (bars.get("stocks") or {}).get(n) or []
            fl = {int(m[0]): m for m in (((flows.get("stocks") or {}).get(n) or {}).get("m") or [])
                  if flows.get("day") == day.isoformat()}  # fmt: skip
            cl = cells.get(n, {})
            mins = [_minute(r, fl.get(int(r[0])), cl.get(int(r[0]))) for r in rows]
            cands = candles(mins, TF_MIN)  # the signal's 15-minute candles (owner 2027-01-01 01:38)
            closed = [c for c in cands if c["t"].timestamp() + TF_MIN * 60 + CLOSE_GRACE_SEC <= now.timestamp()]
            ctx = ctx_for(n, levels_of(n), bias_all.get(n))
            if eng is None or eng._day != day:
                eng = _engines[n] = VwapSignal(n, TF_MIN)
                prev = saved.get(n) or {}
                done_to = prev.get("fed_to")
                if prev.get("events") and done_to is not None:  # a restart: rebuild the state silently
                    for c in closed:
                        if c["t"].timestamp() <= float(done_to):
                            _feed(eng, c, ctx, emit=False)
                    eng.events = list(prev["events"])
            for c in closed:
                if not eng.bars or c["t"] > eng.bars[-1]["t"]:
                    _feed(eng, c, ctx, emit=True)
            forming = [c for c in cands if c not in closed]
            early = eng.peek(forming[-1], forming[-1]["buy"], forming[-1]["sell"], ctx) if forming else None
            out[n] = {"events": eng.events, "state": eng.state(), "early": early, "tf": TF_MIN,
                      "fed_to": int(eng.bars[-1]["t"].timestamp()) if eng.bars else None}  # fmt: skip
        except Exception:  # one stock's failure never stops the others
            log.warning("vwap signal %s failed", n, exc_info=True)
            if n in saved:
                out[n] = saved[n]
    body = {"day": day.isoformat(), "ts": time.time(), "stocks": out}
    try:
        p = signals_path(state, day)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(body, separators=(",", ":"), default=str))
        os.replace(tmp, p)
    except OSError:
        log.warning("signals not written", exc_info=True)
    return body


def _minute(r: Sequence[Any], f: Sequence[Any] | None, cells: Any) -> dict[str, Any]:
    """A bars_live row [m, o, h, l, c, v, atp] with the future's flow [m, vol, buy, sell, uncl] and footprint."""
    return {"t": dt.datetime.fromtimestamp(int(r[0]), tz=IST), "o": r[1], "h": r[2], "l": r[3], "c": r[4],
            "v": r[5], "atp": (r[6] or None) if len(r) > 6 else None, "buy": f[2] if f else None,
            "sell": f[3] if f else None, "cells": cells or []}  # fmt: skip


def _feed(eng: VwapSignal, c: Mapping[str, Any], ctx: Ctx, *, emit: bool) -> None:
    eng.feed(c, c.get("buy"), c.get("sell"), c.get("cells") or None, ctx, emit=emit)


def signal_loop(state: Path, names: Sequence[str], stop: Any,
                levels_of: Callable[[str], Mapping[str, Any] | None], every: float = EVERY_SEC) -> None:  # fmt: skip
    """The live VWAP signal for ``names`` (the TBT list), 09:15–15:35 IST on weekdays (gateway background thread)."""
    while not stop.is_set():
        now = dt.datetime.now(IST)
        if now.weekday() < 5 and dt.time(9, 15) <= now.time() <= dt.time(15, 35):
            try:
                step(state, names, now, levels_of)
            except Exception:
                log.warning("vwap signal pass failed", exc_info=True)
        stop.wait(every)
