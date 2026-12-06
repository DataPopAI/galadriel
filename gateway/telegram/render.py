"""Telegram message templates (TELEGRAM_SPEC §4) — text from logged values only, never model-written.

Every trading message starts with the mode tag. Parse mode is HTML for bold only, and every value is
escaped. The event alert (owner rule 2026-12-02) explains, from the configured rules, how a scheduled
event changes the system's decisions that day; it computes nothing a desk owns.
"""

from __future__ import annotations

import datetime as dt
import html
import os
from collections.abc import Mapping, Sequence
from typing import Any

__all__ = [
    "HELP",
    "approval",
    "approvals_text",
    "event_alert",
    "mode_tag",
    "opportunity",
    "split_message",
    "status_text",
    "stop_confirm_text",
    "update_text",
]

MAX_LEN = 4096


def approval(r: Mapping[str, Any]) -> str:
    """A new rule proposal from the weekend review: what would change, the evidence, where to decide."""
    ev = r.get("evidence") or {}
    base = os.environ.get("APP_BASE_URL", "https://trade.blemai.app")
    return (
        f"🧪 <b>Rule proposal #{r['id']}</b> — {html.escape(str(r['change']))}\n"
        f"Evidence (weekend replays): {ev.get('n')} refused setups, {ev.get('blocked_wins')} would have won, "
        f"{ev.get('saved_losses')} would have lost (win rate {ev.get('win_rate')}, 95% CI {ev.get('ci95')}; "
        f"break-even 0.40).\n"
        f"Approve or reject on the dashboard: {base} → Risk &amp; Settings → Rule proposals.\n"
        f"Reply <code>reject {r['id']}</code> here to reject (Telegram cannot approve: no command here may "
        "increase risk)."
    )


def approvals_text(rows: Sequence[Mapping[str, Any]]) -> str:
    live = [r for r in rows if r.get("status") in ("PENDING", "APPROVED")]
    if not live:
        return "No rule proposals pending or in force."
    return "\n".join(f"#{r['id']} {r['status']}: {html.escape(str(r['change']))}" for r in live)


HELP = (
    "<b>Galadriel</b> — owner commands (type the word or use /command)\n"
    "Start — prepare today's session (entries still need the dashboard open)\n"
    "Stop — no new entries, flatten everything, cancel orders (asks to confirm)\n"
    "Update — state, positions, today's P&amp;L, opportunities and today's events\n"
    "Status · Position · PnL · Help\n"
    "Approvals — weekend-review rule proposals · Reject N — reject proposal N · Revoke N — undo an approved one\n"
    "No command here can increase risk: PAPER/LIVE, kill switch and halts stay on the dashboard."
)

EVENT_NAMES = {
    "RBI_MPC": "RBI Monetary Policy decision",
    "UNION_BUDGET": "Union Budget speech",
}


def e(x: object) -> str:
    return html.escape(str(x), quote=False)


def mode_tag(mode: str | None) -> str:
    if mode == "LIVE":
        return "🟢 LIVE"
    if mode == "PAPER":
        return "📝 PAPER — no order placed"
    return "⚪ —"


def _event_name(key: str) -> str:
    for k, v in EVENT_NAMES.items():
        if key.startswith(k):
            return v
    return key.replace("_", " ").title()


def todays_events(calendar: Mapping[str, Mapping[str, Any]] | None, day: dt.date) -> list[tuple[str, str, str, bool]]:
    """(name, start, end, tentative) for every calendar event on ``day``."""
    out = []
    for key, ev in (calendar or {}).items():
        if str(ev.get("date")) == day.isoformat():
            out.append(
                (_event_name(key), str(ev["start"]), str(ev.get("end") or ev["start"]), bool(ev.get("tentative")))
            )
    return sorted(out, key=lambda x: x[1])


def _hhmm_minus(t: str, minutes: float) -> str:
    h, m = (int(x) for x in t.split(":")[:2])
    tot = max(0, h * 60 + m - int(minutes))
    return f"{tot // 60:02d}:{tot % 60:02d}"


def event_alert(  # noqa: PLR0917
    day: dt.date,
    events: Sequence[tuple[str, str, str, bool]],
    ivp: float | None,
    max_time_stop_min: float,
    ivp_crush: float,
    open_blackout_end: str,
) -> str | None:
    """The morning alert for today's scheduled events, or None when there are none (Options §5.6)."""
    if not events:
        return None
    lines = [f"📅 <b>EVENTS TODAY</b> · {day:%a %d-%b}"]
    for name, a, b, tent in events:
        lines.append(f"• {e(name)} — {a}–{b} IST" + (" (date not yet officially notified)" if tent else ""))
    first, last = events[0][1], max(x[2] for x in events)
    stop_from = max(_hhmm_minus(first, max_time_stop_min), open_blackout_end)
    ivp_txt = "unknown (IV history not loaded)" if ivp is None else f"{ivp:.0f}"
    blocked = ivp is None or ivp > ivp_crush
    lines += [
        "",
        "<b>How it changes our decisions</b>",
        f"• Any new entry whose holding window (its strategy's time stop, up to {max_time_stop_min:.0f} min) "
        f"would overlap {first}–{last} is flagged IV_CRUSH_RISK: premium bought before a scheduled release "
        "usually loses value when implied volatility falls back after it.",
        f"• That flag blocks the entry while the ATM IV percentile is above {ivp_crush:.0f}. "
        f"Current IV percentile: {e(ivp_txt)}" + (" — so entries are blocked in this window." if blocked else "."),
        "• flow_jump_followthrough (the jump strategy) is blocked within 15 min of the release: the jump is "
        "real, but the IV expansion is already priced.",
        "• Open positions are not closed because of the event; their normal stops, targets and time stops apply.",
        "",
        "<b>What the system will do</b>",
        (
            f"• No new long-premium entries from about {stop_from} until {last}; normal trading resumes after "
            f"{last}. Expect fewer trades this morning."
            if blocked
            else f"• Entries before {first} stay possible only if their hold ends before {first}; after {last} "
            "normal trading resumes."
        ),
        "• Every refusal is logged with the reason (IV_CRUSH_RISK) in the terminal and journal.",
    ]
    return "\n".join(lines)


def stop_confirm_text(now: dt.datetime, valid_sec: int) -> str:
    return (
        f"⚠️ <b>STOP</b> requested {now:%H:%M:%S}. This stops new entries, flattens every position and cancels "
        f"every order. Press the button within {valid_sec} s to confirm."
    )


def _pnl_line(mode: str, p: Mapping[str, Any] | None) -> str:
    if not p:
        return f"{mode}: no trades"
    return f"{mode}: {p.get('trades', 0)} trades · {p.get('won', 0)} won · net ₹{float(p.get('net', 0.0)):,.2f}" + (
        f" · {float(p['r']):+.1f}R" if p.get("r") is not None else ""
    )


def status_text(latest: Mapping[str, Any] | None, recorder: Mapping[str, Any], now: dt.datetime) -> str:
    lines = [f"<b>STATUS</b> · {now:%H:%M:%S}"]
    if latest is None:
        lines.append("Engine: not running (decision engine arrives in build Phase 10) — no trades are taken.")
    else:
        lines.append(
            f"Engine: {e(latest.get('rung', '?'))} · mode {e(latest.get('mode', '?'))}"
            f" (effective {e(latest.get('effective_mode', '?'))}) · arm {e(latest.get('arm_state', '?'))}"
        )
        if latest.get("blocking"):
            lines.append(f"Blocked by: {e(latest['blocking'])}")
    lines.append(
        f"Recorder: {'recording' if recorder.get('active') else 'idle'}"
        + (f" · last data {recorder['last_write']}" if recorder.get("last_write") else "")
    )
    lines.append(f"Fyers token today: {'yes' if recorder.get('token_today') else 'NO — sign in at /fyers/login'}")
    return "\n".join(lines)


def _positions(latest: Mapping[str, Any]) -> list[str]:
    out = []
    for p in latest.get("positions") or []:
        out.append(
            f"{mode_tag(p.get('mode'))} · {e(p.get('symbol'))} × {p.get('lots')} lots @ ₹{float(p.get('entry', 0)):.2f}"
            f" → ₹{float(p.get('mark', 0)):.2f} ({float(p.get('open_r', 0)):+.2f}R) · stop Nifty "
            f"{e(p.get('stop_underlying'))} · {e(p.get('strategy_id'))}"
        )
    return out or ["No open positions."]


def update_text(
    latest: Mapping[str, Any] | None,
    recorder: Mapping[str, Any],
    events: Sequence[tuple[str, str, str, bool]],
    now: dt.datetime,
    max_opps: int = 5,
) -> str:
    """The UPDATE message: state, positions, P&L per mode (never summed), opportunities, today's events."""
    lines = [status_text(latest, recorder, now).replace("<b>STATUS</b>", "<b>UPDATE</b>", 1)]
    if latest is not None:
        lines += ["", "<b>Market</b>"]
        mk = []
        if latest.get("price") is not None:
            mk.append(f"Nifty fut {float(latest['price']):,.2f}")
        if latest.get("auction_state"):
            mk.append(f"auction {e(latest['auction_state'])}")
        if latest.get("iv_atm") is not None:
            mk.append(f"ATM IV {100 * float(latest['iv_atm']):.1f}%")
        lines.append(" · ".join(mk) or "—")
        lines += ["", "<b>Positions</b>", *_positions(latest)]
        pnl = latest.get("pnl_today") or {}
        lines += [
            "",
            "<b>Today</b> (modes never summed)",
            _pnl_line("LIVE", pnl.get("LIVE")),
            _pnl_line("PAPER", pnl.get("PAPER")),
        ]
        opps = list(latest.get("opportunities") or [])[-max_opps:]
        lines += ["", "<b>Opportunities identified</b>"]
        lines += [_opp_line(o) for o in opps] or ["None right now."]
        ready = latest.get("ready") or {}
        if ready.get("eligible") is not None:
            ids = ", ".join(x["id"] for x in ready["eligible"][:6]) or "none"
            lines.append(f"Eligible strategies: {e(ids)}")
    lines += ["", "<b>Scheduled events today</b>"]
    lines += [f"• {e(n)} {a}–{b}" for n, a, b, _ in events] or ["None."]
    return "\n".join(lines)


def _opp_line(o: Mapping[str, Any]) -> str:
    lvl = f" at {e(o['level_id'])} {float(o['level_price']):,.0f}" if o.get("level_price") is not None else ""
    return (
        f"• {e(str(o.get('ts', ''))[11:19])} {e(o.get('strategy_id'))}: BUY {e(o.get('direction'))}"
        f" ({e(o.get('relation', ''))}){lvl} · Nifty {float(o.get('signal_price', 0)):,.2f} · {e(o.get('status', ''))}"
    )


def opportunity(o: Mapping[str, Any], mode: str | None) -> str:
    """One newly identified opportunity (owner rule 2026-12-02). ``status`` says whether it became a trade."""
    why = "; ".join(str(r) for r in o.get("reasons") or [])
    return "\n".join(
        [
            f"{mode_tag(mode)} · <b>OPPORTUNITY</b> · {e(str(o.get('ts', ''))[11:19])}",
            _opp_line(o).lstrip("• "),
            *([f"Why: {e(why)}"] if why else []),
            "Not every opportunity becomes a trade: the Context Gate, conviction (ECS), the cost test and the "
            "Risk Desk still decide.",
        ]
    )


def split_message(text: str, limit: int = MAX_LEN) -> list[str]:
    """Split at line boundaries under Telegram's 4,096-character limit (§5)."""
    if len(text) <= limit:
        return [text]
    parts, cur = [], ""
    for raw in text.split("\n"):
        line = raw
        while len(line) > limit:
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(line[:limit])
            line = line[limit:]
        if len(cur) + len(line) + 1 > limit:
            parts.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        parts.append(cur)
    return parts
