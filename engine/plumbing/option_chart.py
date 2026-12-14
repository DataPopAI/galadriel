"""The options the trading system used on a day, and each one's 1-minute chart (owner 2026-12-14 02:28: "below the
futures chart display options chart of only the options … used … with a small index section with list … upon
selecting … load the chart of that specific option with real and accurate price values … same as on fyers").

* ``contracts(day)`` — every option contract the system touched that day, most important first: PAPER / LIVE trades
  (agents journal), whole-system replay trades and the code simulation (signals file), and the candidates every entry
  cycle evaluated (counterfactual ledger). Each with its trades' markers: entry time / fill premium, every exit leg,
  stop and target premiums, strategy, status, P&L. Fills are at the ask (buy) / bid (sell) — the price actually paid
  — while a Fyers candle plots the last traded price; the chart shows both, labelled.
* ``candles(symbol, day)`` — the contract's 1-minute OHLCV from the **Fyers history API** (the same candles Fyers'
  own chart draws), cached under `<state>/option_candles/<day>/` (the current session re-fetched at most every
  ``LIVE_TTL_SEC``; a closed session fetched once). When Fyers has no candles (e.g. an expired weekly contract) the
  minutes are rebuilt from the recorded data-socket quotes of that session (LTP per minute) and labelled
  ``RECORDED_TICKS`` — never invented. Read-only; the SDK stays in engine/plumbing (GAL003).
"""

from __future__ import annotations

import datetime as dt
import json
import re
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from engine.plumbing.clock import IST
from engine.plumbing.paths import state_dir

__all__ = ["LIVE_TTL_SEC", "candles", "contracts", "parse_history"]

LIVE_TTL_SEC = 30.0
_SAFE = re.compile(r"[^A-Za-z0-9]+")
_SYM = re.compile(r"^NSE:NIFTY[0-9A-Z]+(CE|PE)$")


def _f(x: Any) -> float | None:
    try:
        return None if x is None else float(x)
    except (TypeError, ValueError):
        return None


def _add(out: dict[str, dict[str, Any]], sym: str | None, role: str, item: Mapping[str, Any]) -> None:
    if not sym or not _SYM.match(str(sym)):
        return
    c = out.setdefault(str(sym), {"symbol": sym, "strike": item.get("strike"), "side": item.get("side"),
                                  "expiry": item.get("expiry"), "roles": [], "trades": []})  # fmt: skip
    if role not in c["roles"]:
        c["roles"].append(role)
    for k in ("strike", "side", "expiry"):
        if c.get(k) is None and item.get(k) is not None:
            c[k] = item.get(k)
    if role == "CANDIDATE":
        c.setdefault("candidates", []).append({"ts": item.get("ts"), "strategy": item.get("strategy"),
                                               "verdict": item.get("pipeline_verdict"),
                                               "entry": item.get("entry_premium"), "pnl": item.get("pnl")})  # fmt: skip
        return
    c["trades"].append({
        "source": role, "strategy": item.get("strategy"), "entry_ts": item.get("entry_ts") or item.get("ts"),
        "entry": _f(item.get("entry_premium")), "stop": _f(item.get("stop_premium")),
        "target": _f(item.get("target_premium")), "exit_ts": item.get("exit_ts"), "exit": _f(item.get("exit_premium")),
        "legs": [{"ts": lg.get("ts"), "lots": lg.get("lots"), "exit": _f(lg.get("exit_premium")), "why": lg.get("why")}
                 for lg in item.get("legs") or []],
        "status": item.get("status"), "pnl": item.get("pnl_net", item.get("pnl")), "lots": item.get("lots"),
    })  # fmt: skip


ORDER = {"PAPER": 0, "LIVE": 0, "REPLAY": 1, "SIM": 2, "CANDIDATE": 3}


def _live_sim(day: str) -> list[Mapping[str, Any]]:
    """The live view's simulated trades (LIVE_SIM) when the live view is on ``day``."""
    from engine.plumbing.live_view import live_view_path  # noqa: PLC0415

    try:
        v = json.loads(live_view_path().read_text())
    except (OSError, ValueError):
        return []
    if str((v.get("session") or {}).get("date")) != day:
        return []
    return [o for o in v.get("signals") or [] if isinstance(o, Mapping)]


def contracts(
    day: str, ledger_rows: list[Mapping[str, Any]] | None = None, live_sim: list[Mapping[str, Any]] | None = None
) -> list[dict[str, Any]]:
    from engine.plumbing.opportunities import read_signals  # noqa: PLC0415

    out: dict[str, dict[str, Any]] = {}
    for o in read_signals(day):
        if o.get("kind") == "TAKEN":
            _add(out, o.get("symbol"), str(o.get("mode") or "PAPER"), o)
        elif o.get("kind") == "SIGNAL" and o.get("entry_premium") is not None:
            _add(out, o.get("symbol"), "REPLAY" if o.get("source") == "REPLAY" else "SIM", o)
    rows = ledger_rows
    if rows is None:
        try:
            rows = json.loads((state_dir() / "agents" / "counterfactual_ledger.json").read_text()).get("rows") or []
        except (OSError, ValueError):
            rows = []
    # owner 2026-12-14 10:13: the list shows what was traded and what was SELECTED — on a live day the chart's bubbles
    # are the live view's simulation (the signals file is only written at the 16:00 archive), so those contracts are
    # listed too; a candidate the decision never chose (NOT_SELECTED) is not listed
    have_sim = any("SIM" in c["roles"] or "REPLAY" in c["roles"] for c in out.values())
    if not have_sim:
        for sim in live_sim if live_sim is not None else _live_sim(day):
            if sim.get("kind") == "SIGNAL":
                _add(out, sim.get("symbol"), "SIM", sim)
    for r in rows:
        if r.get("day") == day and r.get("pipeline_verdict") != "NOT_SELECTED":
            _add(out, r.get("symbol"), "CANDIDATE", r)
    res = sorted(out.values(), key=lambda c: (min(ORDER.get(r, 9) for r in c["roles"]), str(c["symbol"])))
    for c in res:
        c["label"] = _label(c)
    return res


def _label(c: Mapping[str, Any]) -> str:
    try:
        e = dt.date.fromisoformat(str(c.get("expiry")))
        exp = f"{e.day} {e:%b %y}"
    except ValueError:
        exp = "?"
    k = c.get("strike")
    ks = f"{float(k):g}" if k is not None else "?"
    return f"Nifty {exp} {ks} {c.get('side')}"


def parse_history(resp: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Fyers history response → [{t, o, h, l, c, v}] (t ISO in IST)."""
    out = []
    for row in resp.get("candles") or []:
        if not isinstance(row, (list, tuple)) or len(row) < 5:
            continue
        t = dt.datetime.fromtimestamp(float(row[0]), tz=IST)
        v = float(row[5]) if len(row) > 5 and row[5] is not None else None
        out.append({"t": t.isoformat(), "o": float(row[1]), "h": float(row[2]), "l": float(row[3]),
                    "c": float(row[4]), "v": v})  # fmt: skip
    return out


def _from_ticks(symbol: str, day: str) -> list[dict[str, Any]]:
    """1-minute OHLC of the recorded data-socket LTP of ``symbol`` on ``day`` (fallback only)."""
    from engine.plumbing.recorder import Kind, read_stream  # noqa: PLC0415

    mins: dict[int, list[float]] = {}
    for p in sorted((state_dir() / "recordings" / day).glob("data*.galrec")):
        for r in read_stream(p):
            if r.kind != Kind.JSON:
                continue
            try:
                msgs = r.json()
            except ValueError:
                continue
            for m in msgs if isinstance(msgs, list) else [msgs]:
                if not isinstance(m, dict) or m.get("symbol") != symbol or m.get("ltp") is None:
                    continue
                sec = int((r.exch_ns or r.local_ns) / 1e9)
                mins.setdefault(sec - sec % 60, []).append(float(m["ltp"]))
    out = []
    for k in sorted(mins):
        px = mins[k]
        tm = dt.datetime.fromtimestamp(k, tz=IST)
        if dt.time(9, 15) <= tm.time() <= dt.time(15, 30):
            out.append({"t": tm.isoformat(), "o": px[0], "h": max(px), "l": min(px), "c": px[-1], "v": None})
    return out


def candles(symbol: str, day: str, fetch: Callable[[str, dt.date], Mapping[str, Any]] | None,
            now: dt.datetime | None = None) -> dict[str, Any]:  # fmt: skip
    if not _SYM.match(symbol):
        return {"symbol": symbol, "error": "not a Nifty option symbol", "candles": []}
    now = now or dt.datetime.now(IST)
    d = dt.date.fromisoformat(day)
    path = state_dir() / "option_candles" / day / (_SAFE.sub("_", symbol) + ".json")
    live = d == now.date() and now.time() < dt.time(15, 35)
    cached: dict[str, Any] | None = None
    if path.exists():
        try:
            cached = json.loads(path.read_text())
        except (OSError, ValueError):
            cached = None
    if cached and cached.get("candles") and (not live or time.time() - float(cached.get("fetched", 0)) < LIVE_TTL_SEC):
        return cached
    body: dict[str, Any] = {"symbol": symbol, "day": day, "candles": [], "source": None, "fetched": time.time()}
    err = None
    if fetch is not None:
        try:
            resp = fetch(symbol, d)
            if isinstance(resp, Mapping) and resp.get("s") == "ok":
                body.update(candles=parse_history(resp), source="FYERS_HISTORY")
            else:
                err = str((resp or {}).get("message") or resp)[:200] if isinstance(resp, Mapping) else str(resp)[:200]
        except Exception as e:  # network / auth: fall back, never fail the dashboard
            err = repr(e)[:200]
    if not body["candles"]:
        body.update(candles=_from_ticks(symbol, day), source="RECORDED_TICKS", fyers_error=err)
    if not body["candles"] and cached and cached.get("candles"):
        return {**cached, "stale": True, "fyers_error": err}
    _write(path, body)
    return body


def _write(path: Path, body: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(body, default=str))
    tmp.replace(path)
