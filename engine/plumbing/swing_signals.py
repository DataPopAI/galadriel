"""The VWAP Confluence signal, live, for the TBT watchlist (owner 2027-01-01 01:14; engine/strat/vwap_signal.py).

A gateway background thread: every few seconds in the session it feeds each Tier A stock's newly closed minutes to its
engine — the chart line's live minute bars from the recorder (state/swing/bars_live.json), the future's classified
flow per minute (state/swing/flow_live.json) and footprint (state/swing/flow_cells_<day>.jsonl), and the slower
context (the minute refresh's levels with their GEX, the CE / PE premium bias). The events are saved to
state/swing/signals_<day>.json, so they survive a restart and the chart can show them whether or not anyone is
watching (the chart's Signal button only shows or hides them). Display only: nothing reaches the Risk desk or
Execution.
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
from engine.strat.vwap_signal import Ctx, VwapSignal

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
    cutoff = now.timestamp() - 60 - CLOSE_GRACE_SEC
    for n in names:
        try:
            eng = _engines.get(n)
            rows = (bars.get("stocks") or {}).get(n) or []
            fl = {int(m[0]): m for m in (((flows.get("stocks") or {}).get(n) or {}).get("m") or [])
                  if flows.get("day") == day.isoformat()}  # fmt: skip
            ctx = ctx_for(n, levels_of(n), bias_all.get(n))
            if eng is None or eng._day != day:
                eng = _engines[n] = VwapSignal(n)
                prev = saved.get(n) or {}
                done_to = prev.get("fed_to")
                if prev.get("events"):  # a restart: rebuild the state silently up to where it stopped
                    for r in rows:
                        if done_to is not None and int(r[0]) <= int(done_to):
                            _feed(eng, r, fl, cells.get(n, {}), ctx, emit=False)
                    eng.events = list(prev["events"])
            for r in rows:
                if int(r[0]) <= cutoff and (not eng.bars or int(r[0]) > int(eng.bars[-1]["t"].timestamp())):
                    _feed(eng, r, fl, cells.get(n, {}), ctx, emit=True)
            forming = [r for r in rows if int(r[0]) > cutoff]
            early = None
            if forming:
                r = forming[-1]
                f = fl.get(int(r[0]))
                early = eng.peek(_bar(r), f[2] if f else None, f[3] if f else None, ctx)
            out[n] = {"events": eng.events, "state": eng.state(), "early": early,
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


def _bar(r: Sequence[Any]) -> dict[str, Any]:
    return {"t": dt.datetime.fromtimestamp(int(r[0]), tz=IST), "o": r[1], "h": r[2], "l": r[3], "c": r[4],
            "v": r[5], "atp": (r[6] or None) if len(r) > 6 else None}  # fmt: skip


def _feed(eng: VwapSignal, r: Sequence[Any], fl: Mapping[int, Sequence[Any]], cells: Mapping[int, Any], ctx: Ctx,
          *, emit: bool) -> None:  # fmt: skip
    f = fl.get(int(r[0]))
    eng.feed(_bar(r), f[2] if f else None, f[3] if f else None, cells.get(int(r[0])), ctx, emit=emit)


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
