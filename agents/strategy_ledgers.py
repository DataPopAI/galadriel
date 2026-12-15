"""Per-strategy paper ledgers (owner 2026-12-15 07:46, approved 07:37): "give each strategy its own paper ledger. Each
one would trade, on live data with real bid/ask prices, every signal it would have taken, independently of the others.
It's still paper trading, not simulation, and no real orders are placed. The main book keeps trading as it does now."

Why: the main book holds one position at a time, so while one strategy is in a trade every other strategy's signal is
blocked and its results are confounded. Here each strategy has its own ledger with one position at a time, so every
strategy gets a fair, separate measurement for the keep / eliminate review (agents/strategy_rating.py, 2027-04-15).

Rules (no look-ahead; the same mechanics as the counterfactual ledger, agents/counterfactual.py):
* a strategy's signal = a code plan with a new ``signal_ts``. A plan blocked by the STRATEGY'S OWN conditions (its
  fakeout checks, stop too wide, level too far, …) is not a signal. A plan blocked only by a SYSTEM gate shared by all
  strategies (router, regime, two-sided market, independent confirmation, key level, desk check, reward/risk) IS
  traded here, with the gate recorded on the trade — so the gate's own value is measured (gate on vs off). A plan that
  cannot be filled (no liquid strike, spread too wide, no quote) is skipped;
* entry at the live ASK + 1 tick, exit at the live BID − 1 tick, the Options cost schedule on both sides, 1 lot;
* exits: the plan's management — index stop, breakeven, T1 / T2, trail and the premium backstop by the shared position
  rules (engine/strat/position_rules.step); a HOLD_TO_CLOSE plan (the ORB) only on its index stop, the premium backstop
  or the hard flat, as tested; a straddle on its combined premium stop / target or the hard flat. No time stop (owner
  2026-12-14 14:23). The hard flat closes everything;
* at entry the Options view is recorded with the trade: the Options agent's direction and confidence, and the MRTIE
  fused OPTIONS family (chain buildup, net writer bias, PCR change, futures OI) — ``options_agreed`` is True when the
  options read points the trade's way, False when against, None when neutral. After enough trades the win rate with
  vs against options shows whether options confirmation should be required for that strategy.

Never touches the main book, the broker or any order path. Rows: local state file + galadriel.strategy_ledger_trades.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import threading
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from engine.opt.economics import CostSchedule, round_trip_cost
from engine.strat.position_rules import breakeven_pts, new_position_state, step

__all__ = ["SYSTEM_GATES", "UNFILLABLE", "StrategyLedgers", "options_view"]

log = logging.getLogger("galadriel.agents.strategy_ledgers")
TICK = 0.05
# blocks every strategy shares (the system's filters): traded here, recorded as the trade's gate
SYSTEM_GATES = ("ROUTER", "SHADOW_MODE", "REGIME_", "TWO_SIDED_MARKET", "NO_INDEPENDENT_CONFIRMATION",
                "AGAINST_CONFIRMED_BREAKOUT", "NOT_AT_KEY_LEVEL", "KEY_LEVEL_BEFORE_MIN_TARGET", "ORB_DESK_CHECK",
                "REWARD_RISK_BELOW_MIN_RR")  # fmt: skip
UNFILLABLE = ("NO_LIQUID_STRIKE", "SPREAD_TOO_WIDE", "NO_PRICE")
OPTIONS_FAMILY_MIN = 0.15  # |fused OPTIONS family| needed to call it a lean (MRTIE's own agreement threshold)


def _sign_dir(d: Any) -> int:
    s = str(d or "").upper()
    return 1 if s in ("LONG", "BULLISH", "CE", "UP") else -1 if s in ("SHORT", "BEARISH", "PE", "DOWN") else 0


def options_view(report: Mapping[str, Any] | None, family: float | None) -> dict[str, Any]:
    """The options read of this moment: the Options agent's call and the fused chain family; ``lean`` −1 / 0 / +1."""
    r = report or {}
    conf = float(r.get("confidence") or 0)
    agent = _sign_dir(r.get("direction")) if conf > 0 and r.get("status", "SUCCESS") == "SUCCESS" else 0
    fam = 0 if family is None or abs(float(family)) < OPTIONS_FAMILY_MIN else (1 if float(family) > 0 else -1)
    lean = fam if fam else agent  # the chain reading first (code, every cycle), the agent when the chain is neutral
    return {"agent_direction": r.get("direction"), "agent_confidence": r.get("confidence"),
            "family": None if family is None else round(float(family), 3), "lean": lean}  # fmt: skip


def gate_of(blocked: Any) -> tuple[str, str | None]:
    """('SIGNAL', gate or None) when the plan is a strategy signal; ('SKIP', why) when it is not / cannot fill."""
    if not blocked:
        return "SIGNAL", None
    b = str(blocked)
    if b.startswith(UNFILLABLE):
        return "SKIP", b
    if b.startswith(SYSTEM_GATES):
        return "SIGNAL", b
    return "SKIP", b


class StrategyLedgers:
    def __init__(self, cfg: Any, path: Path | None, lot: int = 65,
                 sink: Callable[[str, Mapping[str, Any], dt.datetime], None] | None = None) -> None:  # fmt: skip
        self.cfg, self.path, self.lot, self.sink = cfg, path, lot, sink
        o = cfg.opt
        self.costs = CostSchedule(*(float(getattr(o, k)) for k in (
            "COST_BROKERAGE_PER_ORDER", "COST_STT_SELL_FRAC", "COST_EXCH_TXN_FRAC", "COST_CLEARING_FRAC",
            "COST_SEBI_FRAC", "COST_IPFT_FRAC", "COST_GST_FRAC", "COST_STAMP_BUY_FRAC")))  # fmt: skip
        hf = cfg.exe.HARD_FLAT_TIME
        self.hard_flat = hf if isinstance(hf, dt.time) else dt.time.fromisoformat(str(hf))
        self.lock = threading.Lock()
        self.open: dict[str, dict[str, Any]] = {}  # strategy -> its open position
        self.seen: dict[str, str] = {}  # strategy -> last signal_ts taken (one trade per signal)
        self.closed: list[dict[str, Any]] = []  # recent closed trades (the full history is in the database)
        self.day = ""
        if path is not None:
            try:
                st = json.loads(path.read_text())
                self.open, self.seen = dict(st.get("open") or {}), dict(st.get("seen") or {})
                self.closed, self.day = list(st.get("closed") or []), str(st.get("day") or "")
            except (OSError, ValueError, AttributeError):
                pass

    # -- entries (agent thread, every analysis cycle, armed or not) -------------------------------------------------
    def consider(  # noqa: PLR0917
        self, now: dt.datetime, plans: Sequence[Mapping[str, Any]], quote_of: Callable[..., Any],
                 opt_report: Mapping[str, Any] | None, opt_family: float | None, context: Mapping[str, Any],
                 ) -> list[dict[str, Any]]:  # fmt: skip
        """Open a position for every strategy with a new signal and no open position. Returns the opened rows."""
        if now.time() >= self.hard_flat:
            return []
        opened: list[dict[str, Any]] = []
        with self.lock:
            if self.day != now.date().isoformat():
                self.day, self.seen = now.date().isoformat(), {}
            for p in plans:
                sid = str(p.get("strategy") or "")
                sig = str(p.get("signal_ts") or "")
                if not sid or not sig or sid in self.open or self.seen.get(sid) == sig:
                    continue
                verdict, gate = gate_of(p.get("blocked"))
                if verdict != "SIGNAL":
                    continue
                r = self._open(now, p, quote_of, gate, options_view(opt_report, opt_family), context)
                self.seen[sid] = sig
                if r is not None:
                    opened.append(r)
            if opened:
                self._save()
        return opened

    def _open(  # noqa: PLR0917
        self, now: dt.datetime, p: Mapping[str, Any], quote_of: Callable[..., Any], gate: str | None,
              ov: Mapping[str, Any], context: Mapping[str, Any]) -> dict[str, Any] | None:  # fmt: skip
        side = str(p.get("side"))
        mg = p.get("management") or {}
        legs: list[dict[str, Any]] = []
        if side == "BOTH":
            for i, lg in enumerate((p.get("legs") or [])[:2]):  # straddle legs: [CE, PE]
                ls = str(lg.get("type") or lg.get("side") or ("CE" if i == 0 else "PE"))
                k = float(lg.get("strike") or p.get("strike") or 0)
                q = quote_of(ls, k)
                if q is None or getattr(q, "ask", None) is None:
                    return None
                legs.append({"side": ls, "strike": k, "symbol": getattr(q, "symbol", None) or lg.get("symbol"),
                             "entry": round(float(q.ask) + TICK, 2)})  # fmt: skip
            if len(legs) != 2:
                return None
        else:
            q = quote_of(side, float(p.get("strike") or 0))
            if q is None or getattr(q, "ask", None) is None or not mg.get("stop_fut"):
                return None
            legs.append({"side": side, "strike": float(p.get("strike") or 0), "symbol": p.get("symbol"),
                         "entry": round(float(q.ask) + TICK, 2), "bid": getattr(q, "bid", None)})  # fmt: skip
        entry = round(sum(lg["entry"] for lg in legs), 2)
        fut = float(p.get("nifty_fut") or context.get("fut") or 0)
        up = 1 if side == "CE" else -1 if side == "PE" else 0
        agreed = None if not ov.get("lean") or not up else ov["lean"] == up
        tid = f"{p.get('strategy')}:{now.strftime('%Y%m%dT%H%M%S')}"
        r: dict[str, Any] = {
            "trade_id": tid, "day": now.date().isoformat(), "ts": now.isoformat(timespec="seconds"),
            "strategy": p.get("strategy"), "side": side, "strike": p.get("strike"), "symbol": legs[0].get("symbol"),
            "legs": legs, "signal_ts": p.get("signal_ts"), "archetype": p.get("archetype"), "gate": gate,
            "entry_premium": entry, "entry_fut": fut, "style": mg.get("style") or mg.get("structure"),
            "stop_premium": p.get("stop_premium"), "target_premium": p.get("target_premium"),
            "options": dict(ov), "options_agreed": agreed, "mfe": 0.0, "mae": 0.0, "status": "OPEN",
            "context": dict(context),
        }  # fmt: skip
        if side in ("CE", "PE"):
            spread = max(0.0, float(legs[0]["entry"]) - float(legs[0].get("bid") or legs[0]["entry"]))
            cost_unit = round_trip_cost(entry, entry, self.lot, 0.0, self.costs) / self.lot
            r["mgmt"] = new_position_state(
                side, fut, float(mg["stop_fut"]), float(mg.get("t1_pts") or 20.0), mg.get("t2_pts"), 1,
                str(p.get("strategy")), breakeven_pts(cost_unit, spread, float(p.get("delta") or 0.5)),
                mg.get("backstop_premium"),
            )  # fmt: skip
        self.open[str(p.get("strategy"))] = r
        self._emit("OPEN", r, now)
        return r

    # -- exits (code loop, every tick) -----------------------------------------------------------------------------
    def update(self, now: dt.datetime, fut: float | None, bid_of: Callable[[str, float], float | None],
               atr: float | None) -> None:  # fmt: skip
        with self.lock:
            changed = False
            for sid, r in list(self.open.items()):
                if r["day"] != now.date().isoformat():  # a session ended without an exit (data gap)
                    self._close(sid, r, now, float(r.get("mark") or r["entry_premium"]), "SESSION_END_NO_DATA")
                    changed = True
                    continue
                bids = [bid_of(lg["side"], float(lg["strike"])) for lg in r["legs"]]
                if any(b is None for b in bids):
                    if now.time() >= self.hard_flat and r.get("mark") is not None:
                        self._close(sid, r, now, float(r["mark"]), "HARD_FLAT")
                        changed = True
                    continue
                bid = round(sum(max(0.0, float(b) - TICK) for b in bids if b is not None), 2)
                e = float(r["entry_premium"])
                r["mark"] = bid
                r["mfe"], r["mae"] = round(max(r["mfe"], bid - e), 2), round(min(r["mae"], bid - e), 2)
                why = self._exit(r, fut, bid, atr, now)
                if why:
                    self._close(sid, r, now, bid, why)
                    changed = True
            if changed:
                self._save()

    def _exit(self, r: dict[str, Any], fut: float | None, bid: float, atr: float | None, now: dt.datetime,
              ) -> str | None:  # fmt: skip
        if now.time() >= self.hard_flat:
            return "HARD_FLAT"
        if r["side"] == "BOTH":  # straddle: combined premium stop / target
            if r.get("stop_premium") is not None and bid <= float(r["stop_premium"]):
                return "PREMIUM_STOP"
            if r.get("target_premium") is not None and bid >= float(r["target_premium"]):
                return "PREMIUM_TARGET"
            return None
        m = r["mgmt"]
        if r.get("style") == "HOLD_TO_CLOSE":  # the ORB as tested: index stop, premium backstop, hard flat only
            up = 1 if r["side"] == "CE" else -1
            if fut is not None and (float(fut) - float(m["stop_fut"])) * up <= 0:
                return "STOP"
            if m.get("backstop_premium") is not None and bid <= float(m["backstop_premium"]):
                return "PREMIUM_BACKSTOP"
            return None
        act = step(m, fut, bid, atr, now, self.hard_flat, 1, dt.datetime.fromisoformat(r["ts"]), None, None,
                   r.get("target_premium"))  # fmt: skip
        if act.kind in ("CLOSE", "PARTIAL_EXIT"):  # one lot: T1 sells everything
            return str(act.reason or act.kind)
        return None

    def _close(self, sid: str, r: dict[str, Any], now: dt.datetime, bid: float, why: str) -> None:
        e = float(r["entry_premium"])
        gross = (bid - e) * self.lot
        cost = sum(round_trip_cost(float(lg["entry"]), bid * float(lg["entry"]) / e if e else bid, self.lot, 0.0,
                                   self.costs) for lg in r["legs"])  # fmt: skip
        net = gross - cost
        r.update(status="CLOSED", exit_reason=why, exit_ts=now.isoformat(timespec="seconds"),
                 exit_premium=round(bid, 2),
                 pnl_gross=round(gross, 2), costs=round(cost, 2), pnl=round(net, 2), win=net > 0,
                 held_min=round((now - dt.datetime.fromisoformat(r["ts"])).total_seconds() / 60, 1))  # fmt: skip
        self.open.pop(sid, None)
        self.closed = [*self.closed, {k: v for k, v in r.items() if k != "mgmt"}][-500:]
        self._emit("CLOSE", r, now)

    # -- outputs ---------------------------------------------------------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {"open": {k: {x: v.get(x) for x in ("ts", "side", "strike", "entry_premium", "mark", "gate",
                                                       "options_agreed")} for k, v in self.open.items()},
                    "closed_recent": len(self.closed)}  # fmt: skip

    def _emit(self, kind: str, r: Mapping[str, Any], now: dt.datetime) -> None:
        if self.sink is None:
            return
        detail = {k: v for k, v in r.items() if k != "mgmt"}
        try:
            self.sink("strategy_ledger_trades", {
                "event_key": f"{kind}:{r['trade_id']}", "ts": now.isoformat(), "session_date": r["day"], "kind": kind,
                "trade_id": r["trade_id"], "strategy": r.get("strategy"), "side": r.get("side"),
                "symbol": r.get("symbol"), "entry_premium": r.get("entry_premium"),
                "exit_premium": r.get("exit_premium"), "net_pnl": r.get("pnl"), "exit_reason": r.get("exit_reason"),
                "options_agreed": r.get("options_agreed"), "gates": [r["gate"]] if r.get("gate") else [],
                "detail": json.loads(json.dumps(detail, default=str)),
            }, now)  # fmt: skip
        except Exception:  # the ledger must never disturb the trading loop
            log.exception("strategy ledger row")

    def _save(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"day": self.day, "open": self.open, "seen": self.seen,
                                       "closed": self.closed[-500:]}, default=str))  # fmt: skip
            tmp.replace(self.path)
        except OSError:
            log.exception("strategy ledger write failed")
