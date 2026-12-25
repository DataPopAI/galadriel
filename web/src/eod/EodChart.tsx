import { srHoverText } from "../components/SrCommentary";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { BattleSignalCard, fx, type BattleSignal } from "../components/Battle";
import type { CandleWinner, Eod, EodBar, Signal } from "./useEod";

/** IST wall-clock of an ISO timestamp, whatever offset the string carries. */
const IST_MS = 330 * 60_000;
function istParts(t: string): { day: string; min: number } {
  const d = new Date(new Date(t).getTime() + IST_MS);
  return {
    day: d.toISOString().slice(0, 10),
    min: d.getUTCHours() * 60 + d.getUTCMinutes(),
  };
}
function hm(min: number): string {
  return `${String(Math.floor(min / 60)).padStart(2, "0")}:${String(min % 60).padStart(2, "0")}`;
}
export function istHM(t: string): string {
  return hm(istParts(t).min);
}
type TF = 1 | 5;
/** Bucket start in IST minutes, aligned to the 09:15 open (as Fyers draws 30 / 60 min bars). */
const OPEN_MIN = 9 * 60 + 15;
const bucketMin = (min: number, tf: number): number =>
  OPEN_MIN + Math.floor((min - OPEN_MIN) / tf) * tf;
interface CBar extends EodBar {
  readonly day: string;
  readonly min: number; // bucket start, IST minutes
  readonly today: boolean;
  readonly last1m: number; // index of the bucket's last 1-minute bar in today's eod.bars (−1 for history)
}
/** 1-minute bars → tf bars by aggregation only (Orderbook §10), aligned to 09:15 (on every 1/5/15 grid). */
function aggregate(
  hist: readonly EodBar[],
  today: readonly EodBar[],
  tf: TF,
): CBar[] {
  const out: CBar[] = [];
  const push = (b: EodBar, isToday: boolean, k: number): void => {
    const { day, min } = istParts(b.t);
    const m = bucketMin(min, tf);
    const p = out.at(-1);
    if (p?.day === day && p.min === m) {
      out[out.length - 1] = {
        ...p,
        h: Math.max(p.h, b.h),
        l: Math.min(p.l, b.l),
        c: b.c,
        v: p.v === null && b.v === null ? null : (p.v ?? 0) + (b.v ?? 0),
        delta:
          p.delta === null && b.delta === null
            ? null
            : (p.delta ?? 0) + (b.delta ?? 0),
        uncl: b.uncl,
        vwap: b.vwap ?? null,
        forming: b.forming ?? false,
        last1m: isToday ? k : -1,
      };
    } else {
      out.push({ ...b, day, min: m, today: isToday, last1m: isToday ? k : -1 });
    }
  };
  hist.forEach((b) => {
    push(b, false, -1);
  });
  today.forEach((b, k) => {
    push(b, true, k);
  });
  return out;
}

/**
 * The archived session chart, TradingView-style (owner requests 2026-12-02).
 *
 * Navigation      drag in the plot pans (time and price) · wheel zooms time around the cursor
 *                 drag the price axis / wheel over it scales price · drag the time axis scales time
 *                 double-click an axis resets it · double-click empty plot resets both · "A" = auto price
 * Drawing tools   cursor · trend line · ray · horizontal line · vertical line · box · price range ·
 *                 marker ▲ / ▼ · text · magnet (snaps to O/H/L/C) · delete selected · clear all
 *                 Lines and boxes: click the first point, click the second (Esc or right-click cancels).
 *                 Click a drawing to select it, drag it to move, drag a handle to reshape, Delete removes it.
 *                 Drawings are kept per session date in this browser (localStorage).
 * Layers          candles, session VWAP curve (CANDLE-tier, labelled), POC/VAH/VAL, merged S/R zones
 *                 (Options §4.10), trade bubbles (Orderbook §6.6.3), volume profile, footprint delta pane.
 *
 * The SVG is absolutely positioned inside a measured host of fixed size, so it can never resize its own
 * container (the cause of the earlier runaway vertical growth), and the wheel never scrolls the page.
 */

const AXIS_W = 60;
const TIME_H = 20;
const VOL_H = 44;
const IMB_H = 8;
const CVD_H = 56;
const PROF_W = 70;
const GAP = 6;
const HIT_PX = 6;

type Tool =
  | "cursor"
  | "trend"
  | "ray"
  | "hline"
  | "vline"
  | "box"
  | "range"
  | "up"
  | "down"
  | "text";
type DType = Exclude<Tool, "cursor">;
interface Pt {
  i: number; // bar index (fractional)
  p: number; // price
}
interface Drawing {
  id: string;
  type: DType;
  a: Pt;
  b?: Pt;
  text?: string;
}
interface View {
  i0: number;
  i1: number;
  ylo: number | null; // null = auto-scale
  yhi: number | null;
}
type DragKind =
  | { k: "pan"; x: number; y: number; v: View; lo: number; hi: number }
  | { k: "yscale"; y: number; lo: number; hi: number }
  | { k: "xscale"; x: number; v: View }
  | { k: "move"; id: string; start: Pt; orig: Drawing }
  | { k: "handle"; id: string; which: "a" | "b" };

const TOOLS: readonly { t: Tool; icon: string; title: string }[] = [
  { t: "cursor", icon: "⌖", title: "Cursor (select / move)" },
  { t: "trend", icon: "╱", title: "Trend line" },
  { t: "ray", icon: "↗", title: "Ray" },
  { t: "hline", icon: "─", title: "Horizontal line" },
  { t: "vline", icon: "│", title: "Vertical line" },
  { t: "box", icon: "▭", title: "Box" },
  { t: "range", icon: "⇕", title: "Price range (Δ pts, %, bars)" },
  { t: "up", icon: "▲", title: "Marker up" },
  { t: "down", icon: "▼", title: "Marker down" },
  { t: "text", icon: "T", title: "Text note" },
];
const TWO_CLICK: ReadonlySet<Tool> = new Set<Tool>([
  "trend",
  "ray",
  "box",
  "range",
]);

function niceStep(span: number, target: number): number {
  const raw = span / Math.max(1, target);
  const p = Math.pow(10, Math.floor(Math.log10(raw)));
  const m = raw / p;
  return (m < 1.5 ? 1 : m < 3.5 ? 2 : m < 7.5 ? 5 : 10) * p;
}

function loadDrawings(key: string): Drawing[] {
  try {
    const s = localStorage.getItem(key);
    return s ? (JSON.parse(s) as Drawing[]) : [];
  } catch {
    return [];
  }
}

function distToSeg(
  px: number,
  py: number,
  x1: number,
  y1: number,
  x2: number,
  y2: number,
): number {
  const dx = x2 - x1;
  const dy = y2 - y1;
  const L = dx * dx + dy * dy;
  const t =
    L === 0
      ? 0
      : Math.max(0, Math.min(1, ((px - x1) * dx + (py - y1) * dy) / L));
  return Math.hypot(px - (x1 + t * dx), py - (y1 + t * dy));
}

const FP_MAX_BARS = 60;

const STATUS_TEXT: Readonly<Record<string, string>> = {
  OPEN: "open",
  TARGET: "target hit",
  STOP: "stopped out",
  INVALIDATED: "thesis invalidated (futures through the level)",
  TIME_STOP: "time stop (minimum target not reached)",
  HARD_FLAT: "closed at the 15:15 hard flat",
  TRAIL: "runner closed on its trail (half sold at the first target)",
};

const MONTHS = [
  "Jan",
  "Feb",
  "Mar",
  "Apr",
  "May",
  "Jun",
  "Jul",
  "Aug",
  "Sep",
  "Oct",
  "Nov",
  "Dec",
];
const ordinal = (d: number): string =>
  `${String(d)}${d % 10 === 1 && d !== 11 ? "st" : d % 10 === 2 && d !== 12 ? "nd" : d % 10 === 3 && d !== 13 ? "rd" : "th"}`;

/** The full option contract, e.g. "Nifty 15th Dec 26 26200 CE" (owner 2026-12-12 23:59): the expiry from the trade
 * (YYYY-MM-DD) or, failing that, from the Fyers symbol — weekly NSE:NIFTY{YY}{M}{DD}{strike}{CE|PE} (M = 1–9, O, N, D)
 * or monthly NSE:NIFTY{YY}{MMM}{strike}{CE|PE} (shown as "Dec 26 monthly" when the date is not carried). */
export function contractLabel(
  symbol: string | null | undefined,
  expiry: string | null | undefined,
  strike: number | null | undefined,
  side: string | null | undefined,
): string {
  const k = strike === null || strike === undefined ? "—" : String(strike);
  const sd = side ?? "";
  const ex = /^(\d{4})-(\d{2})-(\d{2})/.exec(expiry ?? "");
  if (ex) {
    const [, y = "", m = "1", d = "1"] = ex;
    return `Nifty ${ordinal(Number(d))} ${MONTHS[Number(m) - 1] ?? ""} ${y.slice(2)} ${k} ${sd}`;
  }
  const sym = (symbol ?? "").replace(/^NSE:/, "");
  const wk = /^NIFTY(\d{2})([1-9OND])(\d{2})(\d+)(CE|PE)$/.exec(sym);
  if (wk) {
    const [, yy = "", mc = "", dd = "1", st = k, cp = sd] = wk;
    return `Nifty ${ordinal(Number(dd))} ${MONTHS["123456789OND".indexOf(mc)] ?? ""} ${yy} ${st} ${cp}`;
  }
  const mo = /^NIFTY(\d{2})([A-Z]{3})(\d+)(CE|PE)$/.exec(sym);
  if (mo) {
    const [, yy = "", mmm = "", st = k, cp = sd] = mo;
    return `Nifty ${mmm.charAt(0)}${mmm.slice(1).toLowerCase()} ${yy} monthly ${st} ${cp}`;
  }
  return `Nifty ${k} ${sd}`;
}

/** What the system would buy and why (owner 2026-12-06). */
function SignalCard({
  s,
  n,
  onClose,
}: {
  s: Signal;
  n: number;
  onClose: () => void;
}): React.JSX.Element {
  const buy = s.side === "CE";
  const rupees = (v: number | null | undefined): string =>
    v === null || v === undefined ? "—" : `₹${v.toFixed(2)}`;
  const pnl = s.pnl_per_lot ?? s.pnl ?? null;
  return (
    <div className={`sig-card ${buy ? "ce" : "pe"}`}>
      <button
        type="button"
        className="close"
        onClick={onClose}
        aria-label="Close"
      >
        ×
      </button>
      <b>
        {n > 0 ? `Trade ${String(n)} · ` : ""}
        {s.kind === "TAKEN"
          ? `TAKEN (AI agent, ${s.mode ?? "PAPER"}) · `
          : "REPLAY TRADE · "}
        BUY {contractLabel(s.symbol, s.expiry, s.strike, s.side)} at{" "}
        {rupees(s.entry_premium)}
        {s.lots ? ` · ${String(s.lots)} lot${s.lots > 1 ? "s" : ""}` : ""}
      </b>
      <div className="muted">
        {s.ts.slice(0, 10)} · entry {(s.entry_ts ?? s.ts).slice(11, 19)} IST
        {s.exit_ts ? ` · exit ${s.exit_ts.slice(11, 19)} IST` : ""}
        {s.symbol ? ` · ${s.symbol}` : ""}
        {s.name ? ` · ${s.name}` : s.strategy ? ` · ${s.strategy}` : ""}
        {s.fut ? ` · futures ${fx(s.fut, 1)}` : ""}
      </div>
      <table>
        <tbody>
          <tr>
            <td>Stop / target premium</td>
            <td>
              {rupees(s.stop_premium)} / {rupees(s.target_premium)}
              {s.reward_risk ? ` · R/R ${fx(s.reward_risk, 2)}` : ""}
            </td>
          </tr>
          {s.invalidation ? (
            <tr>
              <td>Wrong if futures</td>
              <td>
                {buy ? "fall below" : "rise above"} {fx(s.invalidation, 1)}
              </td>
            </tr>
          ) : null}
          {s.invalidation ? (
            <tr>
              <td>SL {n > 0 ? String(n) : ""}</td>
              <td>
                futures {fx(s.invalidation, 1)} · premium{" "}
                {rupees(s.stop_premium)} (at entry)
              </td>
            </tr>
          ) : null}
          <tr>
            <td>Trailing SL {n > 0 ? String(n) : ""}</td>
            <td>
              {s.stop_moves && s.stop_moves.length > 0
                ? s.stop_moves
                    .map(
                      (m, k) =>
                        `${k > 0 ? `move ${String(k + 1)}: ` : ""}${(m.ts ?? "").slice(11, 19)} → futures ${m.stop_fut === null || m.stop_fut === undefined ? "—" : fx(m.stop_fut, 1)}${m.stop_premium === null || m.stop_premium === undefined ? "" : ` (${m.estimated ? "≈" : ""}${rupees(m.stop_premium)})`}${m.reason ? ` · ${m.reason.toLowerCase()}` : ""}`,
                    )
                    .join(" · ")
                : "not moved"}
            </td>
          </tr>
          {s.time_stop_min ? (
            <tr>
              <td>Time stop</td>
              <td>
                {String(s.time_stop_min)} min unless ≥ {rupees(s.paid_premium)}
              </td>
            </tr>
          ) : null}
          <tr>
            <td>Outcome</td>
            <td>
              {STATUS_TEXT[s.status ?? ""] ?? s.status ?? "—"}
              {s.exit_premium !== undefined && s.exit_premium !== null
                ? ` at ${rupees(s.exit_premium)}`
                : s.mark !== undefined && s.mark !== null
                  ? ` · now ${rupees(s.mark)}`
                  : ""}
            </td>
          </tr>
          {s.legs !== undefined && s.legs.length > 1 ? (
            <tr>
              <td>Exits</td>
              <td>
                {s.legs
                  .map(
                    (l) =>
                      `${String(l.lots)} lot${l.lots === 1 ? "" : "s"} at ${rupees(l.exit_premium)} (${l.why === "FIRST_TARGET" ? "first target" : (STATUS_TEXT[l.why] ?? l.why)})`,
                  )
                  .join(" · ")}
                {" — exit premium below is their average"}
              </td>
            </tr>
          ) : null}
          <tr>
            <td>Prices</td>
            <td>
              {s.legs !== undefined && s.legs.length > 1
                ? "Exit is the lot-weighted average of the exits above. "
                : ""}
              Paper fills buy at the ask and sell at the bid of this contract at
              that second; Fyers candles plot the last traded price, so they can
              differ by the spread.
            </td>
          </tr>
          {s.runner_view ? (
            <tr>
              <td>Runner</td>
              <td>{s.runner_view}</td>
            </tr>
          ) : null}
          {s.t1_fut ? (
            <tr>
              <td>Objectives (futures)</td>
              <td>
                T1 {fx(s.t1_fut, 1)}
                {s.t2_fut
                  ? ` · T2 ${fx(s.t2_fut, 1)} (no ceiling while the trend continues)`
                  : ""}
              </td>
            </tr>
          ) : null}
          {s.exit_audits && s.exit_audits.length > 0 ? (
            <tr>
              <td>Exit decisions</td>
              <td>
                {s.exit_audits
                  .map(
                    (a) =>
                      `${(a.timestamp ?? "").slice(11, 16)} ${a.action === "PARTIAL_EXIT" ? "part" : "exit"} ${String(a.filled_lots ?? "")} lot(s) at ${rupees(a.fill_price)}: ${a.triggered_exit_rule ?? ""}` +
                      (a.continuation_score !== undefined &&
                      a.continuation_score !== null
                        ? ` (continuation ${a.continuation_score > 0 ? "+" : ""}${fx(a.continuation_score, 0)} ${a.band ?? ""}; structure ${a.price_action ?? "—"}, flow ${a.orderflow ?? "—"}, delta ${a.delta ?? "—"})`
                        : ""),
                  )
                  .join(" · ")}
              </td>
            </tr>
          ) : null}
          {s.legacy_arm &&
          s.status !== "OPEN" &&
          s.legacy_arm.pnl_net !== null ? (
            <tr>
              <td>Previous exit rules</td>
              <td>
                {`would have made ${s.legacy_arm.pnl_net >= 0 ? "+" : "−"}₹${Math.abs(s.legacy_arm.pnl_net).toLocaleString("en-IN")} net`}
                {s.legacy_arm.exits && s.legacy_arm.exits.length > 0
                  ? ` (${s.legacy_arm.exits.map((e) => `${e.ts.slice(11, 16)} ${String(e.lots)} at ${rupees(e.price)} ${e.reason}`).join(", ")})`
                  : ""}
              </td>
            </tr>
          ) : null}
          {s.fixed_arm && s.legs !== undefined && s.status !== "OPEN" ? (
            <tr>
              <td>Fixed target</td>
              <td>
                {`all lots at the first target would have made ${s.fixed_arm.pnl_net >= 0 ? "+" : "−"}₹${Math.abs(s.fixed_arm.pnl_net).toLocaleString("en-IN")} net`}
              </td>
            </tr>
          ) : null}
          {s.pnl_net !== undefined && s.pnl_net !== null ? (
            <tr>
              <td>Result</td>
              <td>
                {`${rupees(s.entry_premium)} → ${rupees(s.exit_premium)} = ${(s.exit_premium ?? 0) - (s.entry_premium ?? 0) >= 0 ? "+" : "−"}₹${Math.abs((s.exit_premium ?? 0) - (s.entry_premium ?? 0)).toFixed(2)} × ${String(s.lot ?? 65)} × ${String(s.lots ?? 0)} lots = ₹${(s.pnl_gross ?? 0).toLocaleString("en-IN")} gross − ₹${(s.costs ?? 0).toLocaleString("en-IN")} costs = `}
                <b>{`${s.pnl_net >= 0 ? "+" : "−"}₹${Math.abs(s.pnl_net).toLocaleString("en-IN")} net`}</b>
              </td>
            </tr>
          ) : pnl !== null ? (
            <tr>
              <td>Result</td>
              <td>
                <b>{`${pnl >= 0 ? "+" : "−"}₹${Math.abs(pnl).toLocaleString("en-IN")}`}</b>
                {s.kind === "TAKEN"
                  ? " net (paper book)"
                  : " per lot, before costs"}
              </td>
            </tr>
          ) : null}
        </tbody>
      </table>
      {s.regime || (s.evidence && s.evidence.length > 0) ? (
        <div className="why">
          {s.regime
            ? `Market: ${s.regime.replace("_", " ").toLowerCase()}${s.archetype ? ` · ${s.archetype.toLowerCase()} setup` : ""}. `
            : ""}
          {s.evidence && s.evidence.length > 0
            ? `Independent evidence: ${s.evidence.join("; ")}.`
            : ""}
          {s.p_win_shadow !== undefined && s.p_win_shadow !== null
            ? ` Model win probability (shadow until the PAPER month ends): ${String(Math.round(s.p_win_shadow * 100))}%.`
            : ""}
        </div>
      ) : null}
      {s.confirmation || s.room_pts !== undefined ? (
        <div className="why">
          {s.confirmation ? <>Confirmed: {s.confirmation}. </> : null}
          {s.room_pts !== undefined && s.room_pts !== null
            ? `Room: ${fx(s.room_pts, 0)} pts to ${s.next_level ? `${fx(s.next_level.price, 0)} (${s.next_level.sources.slice(0, 2).join(" + ")})` : "the next level"}.`
            : s.kind === "SIGNAL"
              ? "Room: no key level against it within a day's range."
              : ""}
        </div>
      ) : null}
      <div className="why">
        <b>Why:</b>{" "}
        {[...(s.why ?? []), s.reason ?? ""].filter(Boolean).join("; ") || "—"}
        {s.agreeing && s.agreeing.length > 0
          ? ` · also firing: ${s.agreeing.join(", ")}`
          : ""}
      </div>
      {s.kind === "SIGNAL" ? (
        <div className="muted small">
          A trade the system took when this recorded day was replayed through
          it, managed by the risk code&apos;s exits (before costs). Every entry
          gate passed: fresh trigger, confirmed by a second strategy or a key
          level, no key level before the minimum target, liquid strike in the
          delta band, spread ≤ 2.5%, reward/risk ≥ 1.5, fresh quote, entry
          window, no open position, not a repeat within 15 min. On live days the
          tags are the trades actually taken.
        </div>
      ) : null}
    </div>
  );
}

export function EodChart({ eod }: { eod: Eod }): React.JSX.Element {
  const [tf, setTf] = useState<TF>(1);
  const [showHist, setShowHist] = useState(true);
  // one support / resistance layer (owner 2026-12-06): engine/ind/key_levels.py merges the volume-profile
  // levels of the previous and current day, swing S/R and option-OI walls and keeps the strongest 3 a side
  const [showSr, setShowSr] = useState(true);
  const [sigOn, setSigOn] = useState(true);
  const [picked, setPicked] = useState<Signal | null>(null);
  const [sigPicked, setSigPicked] = useState<BattleSignal | null>(null);
  // expected range of the day (owner 2026-12-19 20:03; replaced the volume bubbles)
  const [erOn, setErOn] = useState(false);
  const [fpOn, setFpOn] = useState(true);
  const hist = useMemo(() => eod.history ?? [], [eod.history]);
  const bars = useMemo(
    () => aggregate(showHist ? hist : [], eod.bars, tf),
    [hist, eod.bars, tf, showHist],
  );
  // owner 2026-12-21 12:38: each completed 5-minute candle's border is drawn in the colour of whoever won it on
  // order flow (green buyers, red sellers, grey even), whatever the candle's own colour
  const winBy = useMemo(() => {
    const m = new Map<string, CandleWinner>();
    if (tf !== 5) return m;
    for (const w of eod.candle_winners ?? []) {
      const { day, min } = istParts(w.t);
      m.set(`${day}@${String(min)}`, w);
    }
    return m;
  }, [eod.candle_winners, tf]);
  const n = bars.length;
  const todayN = bars.filter((b) => b.today).length;
  const homeView = (): View => ({
    i0: Math.max(-0.5, n - Math.max(todayN, 60) - 2),
    i1: Math.max(1, n) + 4,
    ylo: null,
    yhi: null,
  });
  const host = useRef<HTMLDivElement>(null);
  const svgRef = useRef<SVGSVGElement>(null);
  const [size, setSize] = useState({ w: 800, h: 400 });
  const [view, setView] = useState<View>(homeView);
  // a new timeframe or history toggle re-homes the view (derived during render, not in an effect)
  const vkey = `${String(tf)}|${String(showHist)}`;
  const [viewKey, setViewKey] = useState(vkey);
  if (viewKey !== vkey) {
    setViewKey(vkey);
    setView(homeView());
  }
  // live session: when the view shows the newest bar, a new bar scrolls it along (TradingView's
  // right-edge follow); a view panned back into history stays where the owner left it
  const prevN = useRef(n);
  useEffect(() => {
    const grew = n - prevN.current;
    if (grew > 0 && grew <= 3) {
      setView((v) =>
        v.i1 >= prevN.current - 0.5
          ? { ...v, i0: v.i0 + grew, i1: v.i1 + grew }
          : v,
      );
    }
    prevN.current = n;
  }, [n]);
  const [mouse, setMouse] = useState<{ x: number; y: number } | null>(null);
  const [tool, setTool] = useState<Tool>("cursor");
  const [magnet, setMagnet] = useState(true);
  const storeKey = `galadriel.drawings.${eod.session?.date ?? "none"}`;
  const [drawings, setDrawings] = useState<Drawing[]>(() =>
    loadDrawings(storeKey),
  );
  const [draft, setDraft] = useState<Drawing | null>(null);
  const [sel, setSel] = useState<string | null>(null);
  const drag = useRef<DragKind | null>(null);

  useEffect(() => {
    try {
      localStorage.setItem(storeKey, JSON.stringify(drawings));
    } catch {
      /* storage unavailable: drawings live for this page only */
    }
  }, [drawings, storeKey]);

  // measure the HOST; the absolutely positioned SVG inside cannot feed back into its size
  useEffect(() => {
    const el = host.current;
    if (!el) return;
    const ro = new ResizeObserver(() => {
      const w = Math.max(320, Math.floor(el.clientWidth));
      const h = Math.max(240, Math.floor(el.clientHeight));
      setSize((s) => (s.w === w && s.h === h ? s : { w, h }));
    });
    ro.observe(el);
    return () => {
      ro.disconnect();
    };
  }, []);

  const W = size.w;
  const H = size.h;
  const plotW = W - AXIS_W - PROF_W;
  const priceH = H - TIME_H - VOL_H - IMB_H - CVD_H - 2 * GAP - 2;
  const volTop = priceH + GAP;
  const imbTop = volTop + VOL_H + 2;
  const deltaTop = imbTop + IMB_H + GAP; // the CVD sub-pane
  const DELTA_H = CVD_H;
  const deltaMid = deltaTop + DELTA_H / 2;
  const span = view.i1 - view.i0;
  const i0 = Math.max(0, Math.floor(view.i0));
  const i1 = Math.min(n, Math.ceil(view.i1));
  const vis: CBar[] = bars.slice(i0, i1);
  const autoHi = vis.length ? Math.max(...vis.map((b) => b.h)) : 1;
  const autoLo = vis.length ? Math.min(...vis.map((b) => b.l)) : 0;
  const pad = (autoHi - autoLo) * 0.08 || 1;
  const yhi = view.yhi ?? autoHi + pad;
  const ylo = view.ylo ?? autoLo - pad;
  const auto = view.ylo === null;

  const x = useCallback(
    (i: number): number => ((i - view.i0) / span) * plotW,
    [view.i0, span, plotW],
  );
  const y = useCallback(
    (p: number): number => ((yhi - p) / (yhi - ylo)) * priceH,
    [yhi, ylo, priceH],
  );
  const iAt = (px: number): number => view.i0 + (px / plotW) * span;
  const pAt = (py: number): number => yhi - (py / priceH) * (yhi - ylo);
  const bw = plotW / span;

  const snap = (px: number, py: number): Pt => {
    const i = iAt(px);
    const p = pAt(py);
    if (!magnet) return { i, p };
    const k = Math.round(i);
    const b = bars[k];
    if (!b) return { i, p };
    const best = [b.o, b.h, b.l, b.c].reduce(
      (acc, v) => (Math.abs(y(v) - py) < Math.abs(y(acc) - py) ? v : acc),
      b.c,
    );
    return Math.abs(y(best) - py) <= 14 ? { i: k, p: best } : { i, p };
  };

  // wheel must be a non-passive listener so the page never scrolls under the chart
  const wheelRef = useRef<(e: WheelEvent) => void>(() => undefined);
  const onWheel = (e: WheelEvent): void => {
    e.preventDefault();
    const el = svgRef.current;
    if (!el) return;
    const r = el.getBoundingClientRect();
    const px = e.clientX - r.left;
    const py = e.clientY - r.top;
    const k = e.deltaY > 0 ? 1.12 : 1 / 1.12;
    if (e.shiftKey || px > plotW) {
      const at = pAt(Math.min(py, priceH));
      setView((v) => ({
        ...v,
        yhi: at + (yhi - at) * k,
        ylo: at - (at - ylo) * k,
      }));
      return;
    }
    const at = iAt(px);
    setView((v) => {
      const s = Math.min(Math.max(8, (v.i1 - v.i0) * k), n + 40);
      const f = (at - v.i0) / (v.i1 - v.i0);
      return { ...v, i0: at - f * s, i1: at + (1 - f) * s };
    });
  };
  useEffect(() => {
    wheelRef.current = onWheel;
  });
  useEffect(() => {
    const el = svgRef.current;
    if (!el) return;
    const h = (e: WheelEvent): void => {
      wheelRef.current(e);
    };
    el.addEventListener("wheel", h, { passive: false });
    return () => {
      el.removeEventListener("wheel", h);
    };
  }, []);

  useEffect(() => {
    const k = (e: KeyboardEvent): void => {
      if (
        (e.key === "Delete" || e.key === "Backspace") &&
        sel &&
        !(e.target instanceof HTMLInputElement)
      ) {
        setDrawings((d) => d.filter((z) => z.id !== sel));
        setSel(null);
      }
      if (e.key === "Escape") {
        setDraft(null);
        setTool("cursor");
      }
    };
    window.addEventListener("keydown", k);
    return () => {
      window.removeEventListener("keydown", k);
    };
  }, [sel]);

  const hitDrawing = (
    px: number,
    py: number,
  ): { id: string; handle?: "a" | "b" } | null => {
    for (const d of [...drawings].reverse()) {
      const ax = x(d.a.i);
      const ay = y(d.a.p);
      const bx = d.b ? x(d.b.i) : ax;
      const by = d.b ? y(d.b.p) : ay;
      if (d.id === sel) {
        if (Math.hypot(px - ax, py - ay) <= HIT_PX + 2)
          return { id: d.id, handle: "a" };
        if (d.b && Math.hypot(px - bx, py - by) <= HIT_PX + 2)
          return { id: d.id, handle: "b" };
      }
      let dist: number;
      if (d.type === "hline") dist = Math.abs(py - ay);
      else if (d.type === "vline") dist = Math.abs(px - ax);
      else if (d.type === "trend") dist = distToSeg(px, py, ax, ay, bx, by);
      else if (d.type === "ray")
        dist = distToSeg(
          px,
          py,
          ax,
          ay,
          bx + (bx - ax) * 50,
          by + (by - ay) * 50,
        );
      else if (d.type === "box" || d.type === "range") {
        const inX =
          px >= Math.min(ax, bx) - HIT_PX && px <= Math.max(ax, bx) + HIT_PX;
        const inY =
          py >= Math.min(ay, by) - HIT_PX && py <= Math.max(ay, by) + HIT_PX;
        dist = inX && inY ? 0 : Infinity;
      } else dist = Math.hypot(px - ax, py - ay) - 4;
      if (dist <= HIT_PX) return { id: d.id };
    }
    return null;
  };

  const region = (
    px: number,
    py: number,
  ): "plot" | "price" | "time" | "delta" => {
    if (py > deltaTop + DELTA_H) return "time";
    if (px > plotW) return "price";
    if (py > priceH) return "delta";
    return "plot";
  };

  // two-finger pinch on phones and tablets (owner 2026-12-25): zooms time around the fingers' midpoint
  const touches = useRef(new Map<number, number>());
  const pinch = useRef<{ dist: number; at: number; v: View } | null>(null);
  const zoomBy = (k: number): void => {
    setView((v) => {
      const c = (v.i0 + v.i1) / 2;
      const s2 = Math.min(Math.max(8, (v.i1 - v.i0) * k), n + 40);
      return { ...v, i0: c - s2 / 2, i1: c + s2 / 2 };
    });
  };
  const onDown = (e: React.PointerEvent<SVGSVGElement>): void => {
    setSigPicked(null);
    if (e.button !== 0) return;
    const r = e.currentTarget.getBoundingClientRect();
    const px = e.clientX - r.left;
    const py = e.clientY - r.top;
    if (e.pointerType === "touch") {
      touches.current.set(e.pointerId, px);
      if (touches.current.size === 2) {
        const [p1, p2] = [...touches.current.values()];
        drag.current = null;
        setDraft(null);
        pinch.current = {
          dist: Math.max(10, Math.abs((p1 ?? 0) - (p2 ?? 0))),
          at: iAt(((p1 ?? 0) + (p2 ?? 0)) / 2),
          v: view,
        };
        return;
      }
    }
    const reg = region(px, py);
    e.currentTarget.setPointerCapture(e.pointerId);
    if (reg === "price") {
      drag.current = { k: "yscale", y: py, lo: ylo, hi: yhi };
      return;
    }
    if (reg === "time") {
      drag.current = { k: "xscale", x: px, v: view };
      return;
    }
    if (reg === "plot" && tool !== "cursor") {
      const pt = snap(px, py);
      const id = `d${String(Date.now())}${String(Math.round(Math.random() * 1e6))}`;
      if (TWO_CLICK.has(tool)) {
        if (draft) {
          setDrawings((d) => [...d, { ...draft, b: pt }]);
          setSel(draft.id);
          setDraft(null);
          setTool("cursor");
        } else setDraft({ id, type: tool, a: pt, b: pt });
        return;
      }
      let text: string | undefined;
      if (tool === "text") {
        const t = window.prompt("Note text");
        if (!t) return;
        text = t;
      }
      setDrawings((d) => [
        ...d,
        text === undefined
          ? { id, type: tool, a: pt }
          : { id, type: tool, a: pt, text },
      ]);
      setSel(id);
      setTool("cursor");
      return;
    }
    if (reg === "plot") {
      const hit = hitDrawing(px, py);
      if (hit) {
        setSel(hit.id);
        const d = drawings.find((z) => z.id === hit.id);
        if (d) {
          drag.current = hit.handle
            ? { k: "handle", id: d.id, which: hit.handle }
            : {
                k: "move",
                id: d.id,
                start: { i: iAt(px), p: pAt(py) },
                orig: d,
              };
        }
        return;
      }
      setSel(null);
    }
    drag.current = { k: "pan", x: px, y: py, v: view, lo: ylo, hi: yhi };
  };

  const onMove = (e: React.PointerEvent<SVGSVGElement>): void => {
    const r = e.currentTarget.getBoundingClientRect();
    const px = e.clientX - r.left;
    const py = e.clientY - r.top;
    if (e.pointerType === "touch" && touches.current.has(e.pointerId)) {
      touches.current.set(e.pointerId, px);
      const pz = pinch.current;
      if (pz && touches.current.size === 2) {
        const [p1, p2] = [...touches.current.values()];
        const k = pz.dist / Math.max(10, Math.abs((p1 ?? 0) - (p2 ?? 0)));
        const s2 = Math.min(Math.max(8, (pz.v.i1 - pz.v.i0) * k), n + 40);
        const f = (pz.at - pz.v.i0) / (pz.v.i1 - pz.v.i0);
        setView({ ...pz.v, i0: pz.at - f * s2, i1: pz.at + (1 - f) * s2 });
        return;
      }
    }
    setMouse({ x: px, y: py });
    if (draft) setDraft({ ...draft, b: snap(px, py) });
    const d = drag.current;
    if (!d) return;
    if (d.k === "pan") {
      const di = (-(px - d.x) / plotW) * (d.v.i1 - d.v.i0);
      const dy = py - d.y;
      const dp = (dy / priceH) * (d.hi - d.lo);
      const keepAuto = d.v.ylo === null && Math.abs(dy) < 4;
      setView({
        i0: d.v.i0 + di,
        i1: d.v.i1 + di,
        ylo: keepAuto ? null : d.lo + dp,
        yhi: keepAuto ? null : d.hi + dp,
      });
    } else if (d.k === "yscale") {
      const k = Math.exp((py - d.y) / 150);
      const mid = (d.lo + d.hi) / 2;
      setView((v) => ({
        ...v,
        ylo: mid - (mid - d.lo) * k,
        yhi: mid + (d.hi - mid) * k,
      }));
    } else if (d.k === "xscale") {
      const k = Math.exp(-(px - d.x) / 200);
      const s = Math.min(Math.max(8, (d.v.i1 - d.v.i0) * k), n + 40);
      setView((v) => ({ ...v, i0: d.v.i1 - s, i1: d.v.i1 }));
    } else if (d.k === "move") {
      const di = iAt(px) - d.start.i;
      const dp = pAt(py) - d.start.p;
      const o = d.orig;
      setDrawings((all) =>
        all.map((z) =>
          z.id === d.id
            ? {
                ...z,
                a: { i: o.a.i + di, p: o.a.p + dp },
                ...(o.b ? { b: { i: o.b.i + di, p: o.b.p + dp } } : {}),
              }
            : z,
        ),
      );
    } else {
      const pt = snap(px, py);
      setDrawings((all) =>
        all.map((z) => (z.id === d.id ? { ...z, [d.which]: pt } : z)),
      );
    }
  };

  const onUp = (e?: React.PointerEvent<SVGSVGElement>): void => {
    drag.current = null;
    if (e) touches.current.delete(e.pointerId);
    if (touches.current.size < 2) pinch.current = null;
  };

  const resetAll = (): void => {
    setView(homeView());
  };
  const onDouble = (e: React.MouseEvent<SVGSVGElement>): void => {
    const r = e.currentTarget.getBoundingClientRect();
    const px = e.clientX - r.left;
    const py = e.clientY - r.top;
    const reg = region(px, py);
    if (reg === "price") setView((v) => ({ ...v, ylo: null, yhi: null }));
    else if (reg === "time")
      setView((v) => ({ ...v, i0: homeView().i0, i1: Math.max(1, n) + 4 }));
    else if (reg === "plot" && !hitDrawing(px, py)) resetAll();
  };

  // the fund's continuous VWAP when each tf bar's last minute closed (history bars: the same continuous value)
  const curve = useMemo(() => {
    const c1 = eod.vwap_curve?.values ?? [];
    return bars.map((b) =>
      b.last1m >= 0 ? (c1[b.last1m] ?? null) : (b.vwap ?? null),
    );
  }, [bars, eod.vwap_curve]);
  const sig = useMemo(() => {
    const s1 = eod.vwap_curve?.sigma ?? [];
    return bars.map((b) => (b.last1m >= 0 ? (s1[b.last1m] ?? null) : null));
  }, [bars, eod.vwap_curve]);
  // owner 2026-12-21 12:04: options-based S/R lines are drawn at their Nifty spot strike (25600 at 25600), not at
  // strike + basis; the engine still trades the futures price, shown in the label. Display only.
  const keyLv = (
    showSr
      ? eod.sr_zones && eod.sr_zones.length > 0
        ? eod.sr_zones
        : (eod.key_levels ?? [])
      : []
  ).map((z) => {
    if (z.strike === undefined) return z;
    const b = z.basis ?? z.price - z.strike;
    return { ...z, price: z.strike, low: z.low - b, high: z.high - b };
  });
  // the bar a trade's entry / exit falls in, by its IST minute (archived bars may carry another offset than
  // the trade times, so ISO strings are never compared)
  const barPos = useMemo(
    () => new Map(bars.map((b, i) => [`${b.day}@${String(b.min)}`, i])),
    [bars],
  );
  const barAt = (ts: string): number | undefined => {
    const { day, min } = istParts(ts);
    return barPos.get(`${day}@${String(bucketMin(min, tf))}`);
  };
  // trade tags that fall in the same bar are stacked, not drawn on top of each other (owner 2026-12-14 10:13: on
  // the 5-minute chart the 09:25 and 09:26 trades — four tags in one bar — showed as one)
  const tagSlot = useMemo(() => {
    const used = new Map<string, number>();
    const out = new Map<string, { e: number; x: number }>();
    const slot = (k: string): number => {
      const n = used.get(k) ?? 0;
      used.set(k, n + 1);
      return n;
    };
    for (const sg of eod.signals ?? []) {
      const pe = istParts(sg.ts);
      const ie = barPos.get(`${pe.day}@${String(bucketMin(pe.min, tf))}`);
      const ix =
        sg.exit_ts !== undefined && sg.exit_ts !== null
          ? (() => {
              const px = istParts(sg.exit_ts);
              return barPos.get(`${px.day}@${String(bucketMin(px.min, tf))}`);
            })()
          : undefined;
      const buy = sg.side === "CE";
      // entry tags sit below a buy-CE bar / above a PE bar; exit tags on the other side — one stack per side
      out.set(`${sg.ts}|${sg.strategy ?? ""}`, {
        e: ie === undefined ? 0 : slot(`${String(ie)}${buy ? "b" : "a"}`),
        x: ix === undefined ? 0 : slot(`${String(ix)}${buy ? "a" : "b"}`),
      });
    }
    return out;
  }, [eod.signals, barPos, tf]);
  // trade numbers (owner 2026-12-14 11:39): the day's trades in entry order — Entry 1 / Exit 1 / SL 1 /
  // Trailing SL 1 for the first trade of the day, 2 for the second …
  const tradeNo = useMemo(() => {
    const out = new Map<string, number>();
    const per = new Map<string, number>();
    const all = [...(eod.signals ?? [])].sort((a, b) =>
      (a.entry_ts ?? a.ts).localeCompare(b.entry_ts ?? b.ts),
    );
    for (const sg of all) {
      const d = sg.session ?? (sg.entry_ts ?? sg.ts).slice(0, 10);
      const k = (per.get(d) ?? 0) + 1;
      per.set(d, k);
      out.set(`${sg.ts}|${sg.strategy ?? ""}`, k);
    }
    return out;
  }, [eod.signals]);
  // session CVD: cumulative bar delta, reset at each session open
  const cvdLine = useMemo(() => {
    const out: (number | null)[] = [];
    let acc = 0;
    for (let i = 0; i < bars.length; i += 1) {
      const b = bars[i];
      if (!b) continue;
      if (i === 0 || bars[i - 1]?.day !== b.day) acc = 0;
      if (b.delta === null) {
        out.push(null);
        continue;
      }
      acc += b.delta;
      out.push(acc);
    }
    return out;
  }, [bars]);
  // rolling CVD over the last 5 minutes of bars (Orderbook §5.2 CVD_WINDOW_SEC 300 s), per session
  const rollLine = useMemo(() => {
    const k = Math.max(1, Math.round(5 / tf));
    return bars.map((b, i) => {
      let acc = 0;
      let any = false;
      for (let j = i; j > i - k && j >= 0; j -= 1) {
        const bj = bars[j];
        if (bj?.day !== b.day) break;
        if (bj.delta !== null) {
          acc += bj.delta;
          any = true;
        }
      }
      return any ? acc : null;
    });
  }, [bars, tf]);
  const cvdVis = [...cvdLine.slice(i0, i1), ...rollLine.slice(i0, i1)].filter(
    (v): v is number => v !== null,
  );
  const dmax = Math.max(1, ...cvdVis.map((v) => Math.abs(v)));
  const vmaxBar = Math.max(1, ...vis.map((b) => b.v ?? 0));
  const livePrice = eod.live?.price ?? eod.bars.at(-1)?.c ?? null;
  const dataTs = eod.live?.data_ts ?? null;
  const prof = eod.profile;
  const pmax = Math.max(1, ...prof.map((p) => p.buy + p.sell + p.uncl));

  if (n === 0)
    return (
      <div className="placeholder">
        No archived bars for {eod.session?.date ?? "—"}
      </div>
    );

  const pStep = niceStep(yhi - ylo, Math.max(4, Math.round(priceH / 45)));
  const pTicks: number[] = [];
  for (let p = Math.ceil(ylo / pStep) * pStep; p <= yhi; p += pStep)
    pTicks.push(p);
  const tStep = Math.max(
    1,
    Math.round(niceStep(span, Math.max(4, Math.round(plotW / 90)))),
  );
  const tTicks: number[] = [];
  for (
    let i = Math.ceil(Math.max(0, view.i0) / tStep) * tStep;
    i < Math.min(n, view.i1);
    i += tStep
  )
    tTicks.push(i);
  const seps: { i: number; day: string }[] = [];
  for (let i = Math.max(1, i0); i < i1; i += 1)
    if (bars[i]?.day !== bars[i - 1]?.day)
      seps.push({ i, day: bars[i]?.day ?? "" });
  const lastBar = bars.at(-1);
  const formingSec =
    eod.live && lastBar?.forming && dataTs
      ? Math.max(
          0,
          Math.round(
            (istParts(dataTs).min - lastBar.min) * 60 +
              (new Date(dataTs).getUTCSeconds() % 60),
          ),
        )
      : null;

  const inChart =
    mouse !== null &&
    mouse.x >= 0 &&
    mouse.x <= plotW &&
    mouse.y <= deltaTop + DELTA_H;
  const rollPath = rollLine
    .map((v, i) =>
      v === null || i < i0 - 1 || i > i1
        ? null
        : `${x(i).toFixed(1)},${(deltaMid - (v / dmax) * (DELTA_H / 2 - 3)).toFixed(1)}`,
    )
    .filter((q): q is string => q !== null);
  const cvdPath = cvdLine
    .map((v, i) =>
      v === null || i < i0 - 1 || i > i1
        ? null
        : `${x(i).toFixed(1)},${(deltaMid - (v / dmax) * (DELTA_H / 2 - 3)).toFixed(1)}`,
    )
    .filter((q): q is string => q !== null);
  const hRaw = inChart ? Math.round(iAt(mouse.x)) : n - 1;
  const hIdx = Math.min(n - 1, Math.max(0, hRaw));
  const hb = bars[hIdx];
  const crossOk = inChart && hRaw >= 0 && hRaw < n;
  const crossP =
    mouse !== null && mouse.y >= 0 && mouse.y <= priceH && mouse.x <= plotW
      ? pAt(mouse.y)
      : null;
  const vAt = curve[hIdx];

  const lvl = (
    v: number | null | undefined,
    cls: string,
    label: string,
  ): React.JSX.Element | null =>
    v === null || v === undefined || v < ylo || v > yhi ? null : (
      <g key={label}>
        <line x1={0} x2={plotW} y1={y(v)} y2={y(v)} className={cls} />
        <text x={4} y={y(v) - 3} className="lvl-label">
          {label} {v.toFixed(1)}
        </text>
      </g>
    );
  // one continuous line through every session: the fund's VWAP carries on from the previous session and never
  // resets at the open (owner 2026-12-21 03:52); a bar without a value is skipped, not a break
  const vwapPaths: string[] = [];
  {
    const seg: string[] = [];
    curve.forEach((v, i) => {
      if (v !== null && i >= i0 - 1 && i <= i1)
        seg.push(`${x(i).toFixed(1)},${y(v).toFixed(1)}`);
    });
    if (seg.length > 1) vwapPaths.push(seg.join(" "));
  }

  const bandPaths = (eod.vwap_curve?.bands ?? [1, 2]).slice(0, 2).flatMap((k) =>
    [1, -1].map((sgn) => ({
      k: k * sgn,
      d: curve
        .map((v, i) => {
          const sd = sig[i];
          return v === null ||
            sd === null ||
            sd === undefined ||
            i < i0 - 1 ||
            i > i1
            ? null
            : `${x(i).toFixed(1)},${y(v + sgn * k * sd).toFixed(1)}`;
        })
        .filter((q): q is string => q !== null)
        .join(" "),
    })),
  );
  const fpMode =
    fpOn &&
    tf === 1 &&
    span <= FP_MAX_BARS &&
    vis.some((b) => (b.cells?.length ?? 0) > 0);
  const cellMax = fpMode
    ? Math.max(
        1,
        ...vis.flatMap((b) =>
          (b.cells ?? []).map((c) => Math.abs((c[2] ?? 0) - (c[1] ?? 0))),
        ),
      )
    : 1;

  const renderDrawing = (d: Drawing, preview: boolean): React.JSX.Element => {
    const ax = x(d.a.i);
    const ay = y(d.a.p);
    const bx = d.b ? x(d.b.i) : ax;
    const by = d.b ? y(d.b.p) : ay;
    const cls = `drw${d.id === sel ? " sel" : ""}${preview ? " preview" : ""}`;
    let body: React.JSX.Element;
    switch (d.type) {
      case "trend":
        body = <line x1={ax} y1={ay} x2={bx} y2={by} />;
        break;
      case "ray":
        body = (
          <line
            x1={ax}
            y1={ay}
            x2={bx + (bx - ax) * 50}
            y2={by + (by - ay) * 50}
          />
        );
        break;
      case "hline":
        body = (
          <>
            <line x1={0} x2={plotW} y1={ay} y2={ay} />
            <text
              x={plotW - 4}
              y={ay - 3}
              textAnchor="end"
              className="drw-label"
            >
              {fx(d.a.p, 1)}
            </text>
          </>
        );
        break;
      case "vline":
        body = <line x1={ax} x2={ax} y1={0} y2={priceH} />;
        break;
      case "box":
        body = (
          <rect
            x={Math.min(ax, bx)}
            y={Math.min(ay, by)}
            width={Math.abs(bx - ax)}
            height={Math.abs(by - ay)}
            className="drw-box"
          />
        );
        break;
      case "range": {
        const dp = (d.b?.p ?? d.a.p) - d.a.p;
        const nb = Math.round((d.b?.i ?? d.a.i) - d.a.i);
        body = (
          <>
            <rect
              x={Math.min(ax, bx)}
              y={Math.min(ay, by)}
              width={Math.abs(bx - ax)}
              height={Math.abs(by - ay)}
              className={`drw-range ${dp >= 0 ? "up" : "down"}`}
            />
            <text
              x={(ax + bx) / 2}
              y={Math.min(ay, by) - 4}
              textAnchor="middle"
              className="drw-label"
            >
              {`${dp >= 0 ? "+" : ""}${dp.toFixed(1)} pts (${((dp / d.a.p) * 100).toFixed(2)}%) · ${String(nb)} bars`}
            </text>
          </>
        );
        break;
      }
      case "up":
        body = (
          <path
            d={`M ${String(ax)} ${String(ay + 2)} l -6 11 h 12 z`}
            className="drw-mk up"
          />
        );
        break;
      case "down":
        body = (
          <path
            d={`M ${String(ax)} ${String(ay - 2)} l -6 -11 h 12 z`}
            className="drw-mk down"
          />
        );
        break;
      case "text":
        body = (
          <text x={ax} y={ay} className="drw-text">
            {d.text}
          </text>
        );
        break;
    }
    return (
      <g key={d.id + (preview ? "-p" : "")} className={cls}>
        {body}
        {d.id === sel && !preview ? (
          <>
            <circle cx={ax} cy={ay} r={4} className="handle" />
            {d.b ? <circle cx={bx} cy={by} r={4} className="handle" /> : null}
          </>
        ) : null}
      </g>
    );
  };

  const pick = (t: Tool): void => {
    setTool(t);
    setDraft(null);
  };

  return (
    <div className="eod-chart-wrap">
      <div className="chart-tools" role="toolbar" aria-label="Drawing tools">
        {TOOLS.map((t) => (
          <button
            key={t.t}
            type="button"
            title={t.title}
            className={tool === t.t ? "on" : ""}
            onClick={() => {
              pick(t.t);
            }}
          >
            {t.icon}
          </button>
        ))}
        <span className="sep" />
        <button
          type="button"
          title="Magnet: snap to open/high/low/close"
          className={magnet ? "on" : ""}
          onClick={() => {
            setMagnet((m) => !m);
          }}
        >
          ⊙
        </button>
        <button
          type="button"
          title="Delete selected (Delete key)"
          disabled={!sel}
          onClick={() => {
            setDrawings((d) => d.filter((z) => z.id !== sel));
            setSel(null);
          }}
        >
          ⌫
        </button>
        <button
          type="button"
          title="Remove all drawings"
          disabled={drawings.length === 0}
          onClick={() => {
            setDrawings([]);
            setSel(null);
          }}
        >
          ✕
        </button>
        <button
          type="button"
          title="Reset view (or double-click the chart)"
          onClick={resetAll}
        >
          ⟲
        </button>
      </div>
      <div className="chart-main">
        <div className="chart-legend">
          <span className="tf-btns">
            {([1, 5] as const).map((k) => (
              <button
                key={k}
                type="button"
                className={tf === k ? "on" : ""}
                onClick={() => {
                  setTf(k);
                }}
              >
                {`${String(k)}m`}
              </button>
            ))}
            <span className="sep" />
            {(
              [
                [
                  "History",
                  showHist,
                  setShowHist,
                  `previous ${String(new Set(hist.map((b) => b.session)).size)} sessions`,
                ],
                [
                  "S/R",
                  showSr,
                  setShowSr,
                  "options-based support / resistance (owner 2026-12-19): the two biggest put-OI strikes below price (put walls), the two biggest call-OI strikes above (call walls) and the gamma flip, drawn at the spot strike (the label gives the futures price the engine trades, strike + basis); a wall changes only when another strike's OI is ≥ 20 % bigger for 15 min",
                ],
                [
                  "Trades",
                  sigOn,
                  setSigOn,
                  "entry and exit tags of the trades taken (a replayed day: the replay's trades); click a tag for the strike, the reason and the result",
                ],
                [
                  "Expected range",
                  erOn,
                  setErOn,
                  "expected high / low of the day from India VIX at the open (8-year calibration: p50 / p80 / p90 bands from the open) and, today, the live projected high / low with the chance it is already in",
                ],
                [
                  "Footprint",
                  fpOn,
                  setFpOn,
                  "footprint cells (sold × bought per 5 pts) at 1 m when ≤ 60 bars are visible — click to zoom there",
                ],
              ] as const
            ).map(([label, on, set, tip]) => (
              <button
                key={label}
                type="button"
                title={tip}
                className={on ? "on" : ""}
                onClick={() => {
                  // the footprint needs ≤ 60 one-minute bars on screen: turning it on (or clicking it while
                  // zoomed out) zooms there directly instead of leaving the owner to find the zoom
                  const fpZoom =
                    label === "Footprint" && (!on || span > FP_MAX_BARS);
                  if (!(label === "Footprint" && on && fpZoom)) {
                    set((v: boolean) => !v);
                  }
                  if (fpZoom) {
                    if (tf !== 1) {
                      setTf(1);
                      setViewKey(`1|${String(showHist)}`); // keep this zoom, not the re-homed view
                    }
                    setView((v) => {
                      // a 5 m view's centre is 5 one-minute bars per index
                      const c = Math.min(n - 1, (v.i0 + v.i1) / 2) * tf;
                      return { i0: c - 20, i1: c + 20, ylo: null, yhi: null };
                    });
                  }
                }}
              >
                {label}
              </button>
            ))}
          </span>
          <b>
            NIFTY FUT · {tf}m · {eod.session?.date}
            {formingSec !== null ? (
              <span className="forming"> · forming {formingSec}s</span>
            ) : null}
          </b>
          {hb ? (
            <span>
              {" "}
              {hm(hb.min)} O <i>{fx(hb.o, 1)}</i> H <i>{fx(hb.h, 1)}</i> L{" "}
              <i>{fx(hb.l, 1)}</i> C{" "}
              <i className={hb.c >= hb.o ? "up" : "down"}>{fx(hb.c, 1)}</i> Vol{" "}
              <i>{hb.v === null ? "—" : hb.v.toLocaleString("en-IN")}</i> Δ{" "}
              <i className={(hb.delta ?? 0) < 0 ? "down" : "up"}>
                {hb.delta === null
                  ? "—"
                  : `${hb.delta > 0 ? "+" : ""}${hb.delta.toLocaleString("en-IN")}`}
              </i>{" "}
              VWAP{" "}
              <i className="vw">
                {vAt === null || vAt === undefined ? "—" : vAt.toFixed(1)}
              </i>
            </span>
          ) : null}
        </div>
        <div ref={host} className="chart-host">
          <div className="sc-zoom">
            <button
              type="button"
              title="Zoom out"
              onClick={() => {
                zoomBy(1.25);
              }}
            >
              −
            </button>
            <button
              type="button"
              title="Zoom in (or pinch on a touch screen)"
              onClick={() => {
                zoomBy(0.8);
              }}
            >
              +
            </button>
          </div>
          <svg
            ref={svgRef}
            className={`eod-chart tool-${tool}`}
            width={W}
            height={H}
            onPointerDown={onDown}
            onPointerMove={onMove}
            onPointerUp={onUp}
            onPointerCancel={onUp}
            onPointerLeave={() => {
              setMouse(null);
            }}
            onDoubleClick={onDouble}
            onContextMenu={(e) => {
              e.preventDefault();
              setDraft(null);
              setTool("cursor");
            }}
          >
            <defs>
              <pattern
                id="hatch-amber"
                width="6"
                height="6"
                patternUnits="userSpaceOnUse"
                patternTransform="rotate(45)"
              >
                <rect width="6" height="6" fill="rgba(245,158,11,0.06)" />
                <line
                  x1="0"
                  y1="0"
                  x2="0"
                  y2="6"
                  stroke="rgba(245,158,11,0.5)"
                  strokeWidth="1.5"
                />
              </pattern>
              <pattern
                id="hatch-violet"
                width="6"
                height="6"
                patternUnits="userSpaceOnUse"
                patternTransform="rotate(45)"
              >
                <rect width="6" height="6" fill="rgba(167,139,250,0.06)" />
                <line
                  x1="0"
                  y1="0"
                  x2="0"
                  y2="6"
                  stroke="rgba(167,139,250,0.5)"
                  strokeWidth="1.5"
                />
              </pattern>
              <clipPath id="plot-clip">
                <rect x={0} y={0} width={plotW} height={priceH} />
              </clipPath>
              <clipPath id="delta-clip">
                <rect x={0} y={deltaTop} width={plotW} height={DELTA_H} />
              </clipPath>
              <clipPath id="vol-clip">
                <rect x={0} y={volTop} width={plotW} height={VOL_H} />
              </clipPath>
              <clipPath id="imb-clip">
                <rect x={0} y={imbTop} width={plotW} height={IMB_H} />
              </clipPath>
              <clipPath id="prof-clip">
                <rect x={plotW} y={0} width={PROF_W} height={priceH} />
              </clipPath>
            </defs>
            <rect x={0} y={0} width={W} height={H} className="bg" />
            {pTicks.map((p) => (
              <g key={`p${String(p)}`}>
                <line x1={0} x2={plotW} y1={y(p)} y2={y(p)} className="grid" />
                <text x={plotW + PROF_W + 6} y={y(p) + 3} className="tick">
                  {p.toFixed(pStep < 1 ? 1 : 0)}
                </text>
              </g>
            ))}
            {tTicks.map((i) => (
              <line
                key={`g${String(i)}`}
                x1={x(i)}
                x2={x(i)}
                y1={0}
                y2={priceH}
                className="grid"
              />
            ))}
            <g clipPath="url(#plot-clip)">
              {(showSr ? (eod.fast_zones ?? []) : []).map((z) => (
                <g key={`fz${String(z.low)}`} className="fast-zone">
                  <rect
                    x={0}
                    width={plotW}
                    y={y(z.high)}
                    height={Math.max(2, y(z.low) - y(z.high))}
                  />
                  <text x={plotW - 4} y={y(z.high) - 2} textAnchor="end">
                    fast {fx(z.low, 0)}–{fx(z.high, 0)} · low volume (
                    {z.sources.join(", ")})
                  </text>
                </g>
              ))}
              {keyLv.map((z) => {
                const top = y(z.high);
                const h = Math.max(3, y(z.low) - top);
                const res = z.role === "RESISTANCE";
                // owner 2026-12-17: a level whose role flipped (support ↔ resistance) is drawn yellow
                const flipped = (z.flips ?? 0) > 0 || z.state === "FLIPPED";
                // owner 2026-12-19 23:13: an options wall is coloured by what it is — put walls green, call
                // walls red, the gamma flip amber — and named by its slot; a wall the price has crossed keeps
                // its colour and says what it acts as now (dashed)
                const wall = z.slot?.slice(0, 2);
                const cls = wall
                  ? `sr ${wall === "PW" ? "sup" : wall === "CW" ? "res" : "gflip"}${(wall === "PW" && res) || (wall === "CW" && !res) ? " crossed" : ""}`
                  : `sr ${res ? "res" : "sup"}${flipped ? " flip" : ""}`;
                return (
                  <g key={`kl${z.id ?? String(z.price)}`} className={cls}>
                    <rect
                      x={0}
                      width={plotW}
                      y={top}
                      height={h}
                      style={{
                        opacity:
                          (fpMode ? 0.4 : 1) *
                          (0.1 + 0.05 * Math.min(6, z.score)),
                      }}
                    />
                    <line x1={0} x2={plotW} y1={y(z.price)} y2={y(z.price)} />
                    {/* resistance labels above their band, support labels below: two levels either side of
                        price never print over each other; the 3 strongest sources, the rest counted */}
                    <text
                      x={6}
                      y={res ? top - 3 : top + h + 10}
                      className="sr-label"
                    >
                      {z.slot
                        ? `${z.slot}${(wall === "PW" && res) || (wall === "CW" && !res) ? ` (crossed: now ${res ? "resistance" : "support"})` : ""}`
                        : `${res ? "R" : "S"}${String(z.rank)}`}{" "}
                      {z.price.toLocaleString("en-IN", {
                        maximumFractionDigits: 0,
                      })}
                      {z.strike !== undefined
                        ? ` spot (futures ≈ ${(z.strike + (z.basis ?? 0)).toLocaleString("en-IN", { maximumFractionDigits: 0 })})`
                        : ""}{" "}
                      {z.strength ? `· ${z.strength} confluence ` : ""}
                      {z.confirmation && z.confirmation.state !== "UNTESTED"
                        ? `· ${z.confirmation.state} `
                        : ""}
                      · {z.sources.slice(0, 3).join(" + ")}
                      {z.sources.length > 3
                        ? ` +${String(z.sources.length - 3)} more`
                        : ""}
                    </text>
                    <title>{srHoverText(z)}</title>
                  </g>
                );
              })}
              {/* BUY / SELL signals (engine/ind/sr_battle.py), kept on the chart for good (owner 2026-12-18 11:40):
                  a tag at the signal candle, the entry (solid), stop (red dashed) and target (green dotted) from the
                  signal to its exit, a ⚠ at the exit warning and an ✕ at the exit; display only */}
              {[
                ...(eod.battle?.past_signals ?? []),
                ...(eod.archived_signals ?? []).filter(
                  (x) =>
                    !(eod.battle?.signals ?? []).some((y) => y.id === x.id),
                ),
                ...(eod.battle?.signals ?? []),
              ].map((sg) => {
                const i = barAt(sg.t);
                if (i === undefined) return null;
                const iw = sg.warning?.t ? barAt(sg.warning.t) : undefined;
                const ix = sg.exit?.t ? barAt(sg.exit.t) : undefined;
                const ip = sg.warning_pressure?.t
                  ? barAt(sg.warning_pressure.t)
                  : undefined;
                const iEnd =
                  ix ?? (sg.state.endsWith("CONFIRMED") ? i1 - 1 : i);
                if (iEnd < i0 || i >= i1) return null;
                const buy = sg.direction === "BUY";
                const bar = bars[i];
                const yy = buy
                  ? y(Math.min(bar?.l ?? sg.entry, sg.entry)) + 30
                  : y(Math.max(bar?.h ?? sg.entry, sg.entry)) - 30;
                const xc = x(i);
                const xa = x(Math.max(i, i0));
                const xb = x(Math.min(iEnd, i1 - 1)) + 4;
                const off = sg.state.endsWith("CONFIRMED") ? "" : " done";
                const res = sg.result
                  ? sg.result.replaceAll("_", " ").toLowerCase()
                  : "";
                const rm =
                  sg.r_multiple === null || sg.r_multiple === undefined
                    ? ""
                    : ` ${sg.r_multiple >= 0 ? "+" : ""}${fx(sg.r_multiple, 2)}R`;
                return (
                  <g
                    key={`bs${sg.id}`}
                    className={`sr-sig ${buy ? "buy" : "sell"}${off}`}
                    onPointerDown={(e) => {
                      e.stopPropagation();
                      setSigPicked(sg);
                    }}
                  >
                    <line
                      className="sig-entry"
                      x1={xa}
                      x2={xb}
                      y1={y(sg.entry)}
                      y2={y(sg.entry)}
                    />
                    <line
                      className="sig-sl"
                      x1={xa}
                      x2={xb}
                      y1={y(sg.invalidation)}
                      y2={y(sg.invalidation)}
                    />
                    {sg.target !== null ? (
                      <line
                        className="sig-tg"
                        x1={xa}
                        x2={xb}
                        y1={y(sg.target)}
                        y2={y(sg.target)}
                      />
                    ) : null}
                    {i >= i0 ? (
                      <>
                        <path
                          d={
                            buy
                              ? `M${String(xc)} ${String(yy - 9)} l7 9 h-4 v12 h-6 v-12 h-4 z`
                              : `M${String(xc)} ${String(yy + 9)} l7 -9 h-4 v-12 h-6 v12 h-4 z`
                          }
                        />
                        <rect
                          x={xc - 19}
                          y={buy ? yy + 13 : yy - 29}
                          width={38}
                          height={16}
                          rx={2}
                        />
                        <text
                          x={xc}
                          y={buy ? yy + 25 : yy - 17}
                          textAnchor="middle"
                        >
                          {buy ? "BUY" : "SELL"}
                        </text>
                        <text
                          className="sig-lbl"
                          x={xc + 8}
                          y={y(sg.entry) - 3}
                        >
                          {`E ${fx(sg.entry, 1)}`}
                        </text>
                        <text
                          className="sig-lbl sl"
                          x={xc + 8}
                          y={y(sg.invalidation) + 11}
                        >
                          {`SL ${fx(sg.invalidation, 1)}`}
                        </text>
                      </>
                    ) : null}
                    {iw !== undefined && iw >= i0 && iw < i1 && sg.warning ? (
                      <text
                        className="sig-warn"
                        x={x(iw)}
                        y={y(sg.warning.price) - 8}
                        textAnchor="middle"
                      >
                        ⚠
                        <title>{`Exit warning ${sg.warning.t.slice(11, 16)}: ${sg.warning.why.join("; ")}`}</title>
                      </text>
                    ) : null}
                    {ip !== undefined &&
                    ip >= i0 &&
                    ip < i1 &&
                    sg.warning_pressure ? (
                      <text
                        className="sig-warn press"
                        x={x(ip)}
                        y={y(sg.warning_pressure.price) - 8}
                        textAnchor="middle"
                      >
                        ⚠
                        <title>{`Pressure building ${sg.warning_pressure.t.slice(11, 16)}: ${sg.warning_pressure.why}`}</title>
                      </text>
                    ) : null}
                    {ix !== undefined &&
                    ix >= i0 &&
                    ix < i1 &&
                    sg.exit?.price !== null &&
                    sg.exit?.price !== undefined ? (
                      <text
                        className="sig-exit"
                        x={x(ix)}
                        y={y(sg.exit.price) + 4}
                        textAnchor="middle"
                      >
                        ✕
                        <title>{`Exit ${sg.exit.t?.slice(11, 16) ?? ""} at ${fx(sg.exit.price, 1)} · ${res}${rm}`}</title>
                      </text>
                    ) : null}
                    <title>{`${buy ? "BUY" : "SELL"} · ${sg.family.replaceAll("_", " ").toLowerCase()} · ${sg.t.slice(0, 16).replace("T", " ")} · entry ${fx(sg.entry, 1)} · stop ${fx(sg.invalidation, 1)} · target ${sg.target === null ? "—" : fx(sg.target, 1)} · ${sg.state.replaceAll("_", " ").toLowerCase()}${res ? ` (${res}${rm})` : ""} — display only`}</title>
                  </g>
                );
              })}
              {seps.map((sp) => (
                <g key={`sep${sp.day}`} className="sess-sep">
                  <line
                    x1={x(sp.i - 0.5)}
                    x2={x(sp.i - 0.5)}
                    y1={0}
                    y2={priceH}
                  />
                  <text x={x(sp.i - 0.5) + 4} y={12}>
                    {sp.day}
                  </text>
                </g>
              ))}
              {fpMode
                ? vis.map((b, k) => {
                    const i = i0 + k;
                    return (
                      <g key={`fp${b.day}${String(b.min)}`} className="fp">
                        {(b.cells ?? []).map((c) => {
                          const [p0 = 0, sold = 0, bought = 0] = c;
                          const d = bought - sold;
                          const top = y(p0 + 5);
                          const h = Math.max(1, y(p0) - top - 0.5);
                          return (
                            <g key={p0}>
                              <rect
                                x={x(i) - bw * 0.45}
                                width={Math.max(1, bw * 0.9)}
                                y={top}
                                height={h}
                                className={d >= 0 ? "fpc up" : "fpc down"}
                                style={{
                                  opacity:
                                    0.15 +
                                    0.75 * Math.min(1, Math.abs(d) / cellMax),
                                }}
                              >
                                <title>{`${p0.toFixed(0)}–${(p0 + 5).toFixed(0)} · sold ${String(sold)} × bought ${String(bought)} · Δ ${String(d)}`}</title>
                              </rect>
                              {bw >= 54 && h >= 9 ? (
                                <text
                                  x={x(i)}
                                  y={top + h / 2 + 3}
                                  textAnchor="middle"
                                  className="fpt"
                                >
                                  {sold}×{bought}
                                </text>
                              ) : null}
                            </g>
                          );
                        })}
                      </g>
                    );
                  })
                : null}
              {vis.map((b, k) => {
                if (fpMode) {
                  const i = i0 + k;
                  return (
                    <g
                      key={`${b.day}${String(b.min)}`}
                      className={`cdl thin ${b.c >= b.o ? "up" : "down"}`}
                    >
                      <line
                        x1={x(i) + bw * 0.47}
                        x2={x(i) + bw * 0.47}
                        y1={y(b.h)}
                        y2={y(b.l)}
                      />
                    </g>
                  );
                }
                const i = i0 + k;
                const up = b.c >= b.o;
                const win = b.today
                  ? winBy.get(`${b.day}@${String(b.min)}`)
                  : undefined;
                const bodyTop = y(Math.max(b.o, b.c));
                const bodyH = Math.max(1, Math.abs(y(b.o) - y(b.c)));
                return (
                  <g
                    key={`${b.day}${String(b.min)}`}
                    className={`cdl ${up ? "up" : "down"}${b.today ? "" : " hist"}`}
                  >
                    <line x1={x(i)} x2={x(i)} y1={y(b.h)} y2={y(b.l)} />
                    <rect
                      x={x(i) - bw * 0.35}
                      width={Math.max(1, bw * 0.7)}
                      y={bodyTop}
                      height={bodyH}
                    />
                    {win ? (
                      <rect
                        className={`cdl-win ${win.winner === "BUYERS" ? "buy" : win.winner === "SELLERS" ? "sell" : "even"}${win.flow ? "" : " price-only"}`}
                        x={x(i) - bw * 0.35 - 1.5}
                        width={Math.max(1, bw * 0.7) + 3}
                        y={bodyTop - 1.5}
                        height={bodyH + 3}
                      >
                        <title>{`${win.winner === "EVEN" ? "No clear winner" : `${win.winner === "BUYERS" ? "Buyers" : "Sellers"} won`} (${win.color.toLowerCase()} candle): ${win.why}`}</title>
                      </rect>
                    ) : null}
                  </g>
                );
              })}
              {bandPaths.map((bp) =>
                bp.d ? (
                  <polyline
                    key={`band${String(bp.k)}`}
                    points={bp.d}
                    className={`vwap-band b${String(Math.abs(bp.k))}`}
                  />
                ) : null,
              )}
              {vwapPaths.map((pts, k) => (
                <polyline
                  key={`vw${String(k)}`}
                  points={pts}
                  className="vwap-curve"
                />
              ))}
              {lvl(eod.indicators?.poc, "lvl poc", "POC")}
              {erOn
                ? [
                    ...(eod.expected_range?.days ?? []),
                    ...(eod.expected_range?.today
                      ? [eod.expected_range.today]
                      : []),
                  ].map((er) => {
                    // one day's bands, drawn across that day's bars only
                    const idx = bars
                      .map((b, i) => (b.day === er.day ? i : -1))
                      .filter((i) => i >= 0);
                    if (idx.length === 0) return null;
                    const a0 = Math.max(idx[0] ?? 0, i0);
                    const a1 = Math.min(idx[idx.length - 1] ?? 0, i1 - 1);
                    if (a1 < a0) return null;
                    const xa = x(a0) - 3;
                    const xb = x(a1) + 3;
                    const band = (
                      v: number,
                      cls: string,
                      label: string,
                    ): React.JSX.Element | null =>
                      v < ylo || v > yhi ? null : (
                        <g key={`${er.day ?? ""}-${label}`}>
                          <line
                            x1={xa}
                            x2={xb}
                            y1={y(v)}
                            y2={y(v)}
                            className={`er-line ${cls}`}
                          />
                          <text
                            x={xb - 4}
                            y={y(v) - 3}
                            textAnchor="end"
                            className="er-label"
                          >
                            {label} {fx(v, 0)}
                          </text>
                        </g>
                      );
                    const lv = er.live;
                    return (
                      <g key={`er${er.day ?? ""}`} className="er">
                        <title>{`Expected range ${er.day ?? ""}: open ${fx(er.open, 0)}, σ ${fx(er.sigma_pts, 0)} pts (${er.source === "vix" ? `India VIX at the open${er.vix_open ? ` ${fx(er.vix_open, 2)}` : ""}` : "previous close ATM IV"}); typical day range ${fx(er.range_pts.p50, 0)} pts (p80 ${fx(er.range_pts.p80, 0)})${er.actual ? `; actual ${fx(er.actual.low, 0)}–${fx(er.actual.high, 0)}` : ""}`}</title>
                        {band(er.up.p50, "up p50", "EH50")}
                        {band(er.up.p80, "up p80", "EH80")}
                        {band(er.up.p90, "up p90", "EH90")}
                        {band(er.down.p50, "dn p50", "EL50")}
                        {band(er.down.p80, "dn p80", "EL80")}
                        {band(er.down.p90, "dn p90", "EL90")}
                        {lv
                          ? band(
                              lv.proj_high.p80,
                              "proj up",
                              `proj HOD p80${lv.p_high_in !== undefined ? ` · high in ${(lv.p_high_in * 100).toFixed(0)}%` : ""}`,
                            )
                          : null}
                        {lv
                          ? band(
                              lv.proj_low.p80,
                              "proj dn",
                              `proj LOD p80${lv.p_low_in !== undefined ? ` · low in ${(lv.p_low_in * 100).toFixed(0)}%` : ""}`,
                            )
                          : null}
                      </g>
                    );
                  })
                : null}
              {sigOn
                ? (eod.signals ?? []).map((sg) => {
                    // a trade: its entry tag, and its exit tag with the result once closed (owner 2026-12-06:
                    // tags only for trades entered and exited)
                    const ie = barAt(sg.ts);
                    const ix =
                      sg.exit_ts !== undefined && sg.exit_ts !== null
                        ? barAt(sg.exit_ts)
                        : undefined;
                    const be = ie === undefined ? undefined : bars[ie];
                    const bx = ix === undefined ? undefined : bars[ix];
                    const buy = sg.side === "CE";
                    const sl = tagSlot.get(`${sg.ts}|${sg.strategy ?? ""}`) ?? {
                      e: 0,
                      x: 0,
                    };
                    const no =
                      tradeNo.get(`${sg.ts}|${sg.strategy ?? ""}`) ?? 0;
                    const nTxt = no > 0 ? ` ${String(no)}` : "";
                    // the account's result: net of costs on the lots the risk code sizes (TAKEN: the book's)
                    const pnl = sg.pnl_net ?? sg.pnl ?? null;
                    const tag = (
                      i: number,
                      yTop: number,
                      label: string,
                      cls: string,
                      anchorY: number,
                    ): React.JSX.Element | null => {
                      if (i < i0 || i >= i1) return null;
                      const wTag = 8 + label.length * 6.2;
                      return (
                        <g
                          key={`${cls}${sg.ts}`}
                          className={`sig-tag ${cls}`}
                          onPointerDown={(e) => {
                            e.stopPropagation();
                            setPicked(sg);
                          }}
                        >
                          <line
                            x1={x(i)}
                            x2={x(i)}
                            y1={anchorY}
                            y2={yTop < anchorY ? yTop + 16 : yTop}
                          />
                          <rect
                            x={x(i) - wTag / 2}
                            y={yTop}
                            width={wTag}
                            height={16}
                            rx={8}
                          />
                          <text x={x(i)} y={yTop + 12} textAnchor="middle">
                            {label}
                          </text>
                          <title>{`${label} · ${String(sg.strike ?? "")} ${sg.side} — click for details`}</title>
                        </g>
                      );
                    };
                    const entry =
                      be && ie !== undefined
                        ? tag(
                            ie,
                            buy
                              ? y(be.l) + 8 + 18 * sl.e
                              : y(be.h) - 24 - 18 * sl.e,
                            `Entry${nTxt} · ${sg.sim ? "SIM " : ""}BUY ${sg.side}${sg.entry_premium !== undefined && sg.entry_premium !== null ? ` ₹${fx(sg.entry_premium, 2)}` : ""}`,
                            buy ? "buy ce" : "buy pe",
                            buy ? y(be.l) + 1 : y(be.h) - 1,
                          )
                        : null;
                    const exit =
                      bx && ix !== undefined
                        ? tag(
                            ix,
                            buy
                              ? y(bx.h) - 24 - 18 * sl.x
                              : y(bx.l) + 8 + 18 * sl.x,
                            `Exit${nTxt} · ${sg.side}${sg.exit_premium !== undefined && sg.exit_premium !== null ? ` ₹${fx(sg.exit_premium, 2)}` : ""}${pnl === null ? "" : ` · ${pnl >= 0 ? "+" : "−"}₹${Math.abs(Math.round(pnl)).toLocaleString("en-IN")}`}`,
                            `exit ${pnl !== null && pnl >= 0 ? "win" : "loss"}`,
                            buy ? y(bx.h) - 1 : y(bx.l) + 1,
                          )
                        : null;
                    const link =
                      be && bx && ie !== undefined && ix !== undefined ? (
                        <line
                          key={`lk${sg.ts}`}
                          className="sig-link"
                          x1={x(ie)}
                          y1={buy ? y(be.l) + 8 : y(be.h) - 8}
                          x2={x(ix)}
                          y2={buy ? y(bx.h) - 8 : y(bx.l) + 8}
                        />
                      ) : null;
                    // trade bubbles (owner 2026-12-07 18:07): a circle at the entry and at the exit, sized by
                    // the lots, green CE / red PE in, blue win / grey loss out; SIM = the system's simulation
                    const r =
                      6 + Math.min(8, 2 * Math.sqrt(Math.max(1, sg.lots ?? 1)));
                    const bubble = (
                      i: number | undefined,
                      price: number | undefined,
                      cls: string,
                      what: string,
                    ): React.JSX.Element | null =>
                      i === undefined ||
                      price === undefined ||
                      i < i0 ||
                      i >= i1 ? null : (
                        <circle
                          key={`tb${cls}${sg.ts}`}
                          cx={x(i)}
                          cy={y(price)}
                          r={r}
                          className={`trade-bubble ${cls}${sg.sim ? " sim" : ""}`}
                          onPointerDown={(e) => {
                            e.stopPropagation();
                            setPicked(sg);
                          }}
                        >
                          <title>{`${sg.sim ? "SIM " : ""}${what} ${String(sg.strike ?? "")} ${sg.side} · ${sg.strategy ?? ""}`}</title>
                        </circle>
                      );
                    const bIn = bubble(
                      ie,
                      sg.fut ?? be?.c,
                      buy ? "in ce" : "in pe",
                      "BUY",
                    );
                    const bOut = bubble(
                      ix,
                      bx?.c,
                      `out ${pnl !== null && pnl >= 0 ? "win" : "loss"}`,
                      "EXIT",
                    );
                    // stepped stop line (owner 2026-12-14 11:39): the futures stop from the entry, stepping at
                    // each trailing move, to the exit (or the last bar while the trade is open), with an "SL n"
                    // tag at the original stop and a "Trailing SL n" tag at every move
                    const pill = (
                      key: string,
                      i: number,
                      price: number,
                      label: string,
                      cls: string,
                    ): React.JSX.Element | null => {
                      if (i < i0 || i >= i1) return null;
                      const w = 8 + label.length * 6.2;
                      return (
                        <g
                          key={key}
                          className={`sig-tag ${cls}`}
                          onPointerDown={(e) => {
                            e.stopPropagation();
                            setPicked(sg);
                          }}
                        >
                          <rect
                            x={x(i) + 3}
                            y={y(price) - 8}
                            width={w}
                            height={16}
                            rx={8}
                          />
                          <text
                            x={x(i) + 3 + w / 2}
                            y={y(price) + 4}
                            textAnchor="middle"
                          >
                            {label}
                          </text>
                          <title>{`${label} · ${String(sg.strike ?? "")} ${sg.side} — click for details`}</title>
                        </g>
                      );
                    };
                    const stops: React.JSX.Element[] = [];
                    if (
                      ie !== undefined &&
                      typeof sg.invalidation === "number"
                    ) {
                      const iEnd =
                        ix ?? (sg.exit_ts ? undefined : bars.length - 1);
                      const pts: [number, number][] = [[ie, sg.invalidation]];
                      let lvl = sg.invalidation;
                      (sg.stop_moves ?? []).forEach((m, k) => {
                        if (typeof m.stop_fut !== "number" || !m.ts) return;
                        const im = barAt(m.ts);
                        if (im === undefined) return;
                        pts.push([im, lvl], [im, m.stop_fut]);
                        lvl = m.stop_fut;
                        const t = pill(
                          `tsl${String(k)}${sg.ts}`,
                          im,
                          m.stop_fut,
                          `Trailing SL${nTxt}${k > 0 ? ` (${String(k + 1)})` : ""} ${fx(m.stop_fut, 0)}`,
                          "trail",
                        );
                        if (t) stops.push(t);
                      });
                      if (iEnd !== undefined) pts.push([iEnd, lvl]);
                      stops.unshift(
                        <polyline
                          key={`sl${sg.ts}`}
                          className="stop-step"
                          points={pts
                            .map(([i, p]) => `${String(x(i))},${String(y(p))}`)
                            .join(" ")}
                        />,
                      );
                      const t0 = pill(
                        `sl0${sg.ts}`,
                        ie,
                        sg.invalidation,
                        `SL${nTxt} ${fx(sg.invalidation, 0)}`,
                        "sl",
                      );
                      if (t0) stops.push(t0);
                    }
                    return (
                      <g key={`trade${sg.ts}`}>
                        {stops}
                        {link}
                        {bIn}
                        {bOut}
                        {entry}
                        {exit}
                      </g>
                    );
                  })
                : null}
              {drawings.map((d) => renderDrawing(d, false))}
              {draft ? renderDrawing(draft, true) : null}
            </g>
            <g clipPath="url(#prof-clip)">
              {(() => {
                // weekly composite profile (owner 2026-12-06): an outline behind the day profiles
                const wk = eod.profile_week ?? [];
                const wm = Math.max(1, ...wk.map((q) => q[1]));
                return wk.map(([price, vol]) => {
                  const w = (vol / wm) * (PROF_W - 6);
                  return (
                    <rect
                      key={`pw${String(price)}`}
                      x={plotW + PROF_W - w}
                      y={y(price + 5)}
                      width={w}
                      height={Math.max(1, y(price) - y(price + 5) - 1)}
                      className="prof week"
                    />
                  );
                });
              })()}
              {(eod.profile_prev ?? []).map((p) => {
                const pm = Math.max(
                  1,
                  ...(eod.profile_prev ?? []).map(
                    (q) => q.buy + q.sell + q.uncl,
                  ),
                );
                const w = ((p.buy + p.sell + p.uncl) / pm) * (PROF_W - 6);
                return (
                  <rect
                    key={`pp${String(p.price)}`}
                    x={plotW + PROF_W - w}
                    y={y(p.price + 5)}
                    width={w}
                    height={Math.max(1, y(p.price) - y(p.price + 5) - 1)}
                    className="prof prev"
                  />
                );
              })}
              {prof.map((p) => {
                const w = ((p.buy + p.sell + p.uncl) / pmax) * (PROF_W - 6);
                return (
                  <rect
                    key={p.price}
                    x={plotW + PROF_W - w}
                    y={y(p.price + 5)}
                    width={w}
                    height={Math.max(1, y(p.price) - y(p.price + 5) - 1)}
                    className="prof"
                  />
                );
              })}
            </g>
            <line
              x1={plotW + PROF_W}
              x2={plotW + PROF_W}
              y1={0}
              y2={deltaTop + DELTA_H}
              className="axis"
            />
            <line
              x1={0}
              x2={W}
              y1={deltaTop + DELTA_H}
              y2={deltaTop + DELTA_H}
              className="axis"
            />
            <line
              x1={0}
              x2={plotW}
              y1={deltaMid}
              y2={deltaMid}
              className="axis"
            />
            <g clipPath="url(#vol-clip)">
              {vis.map((b, k) => {
                const i = i0 + k;
                const h = ((b.v ?? 0) / vmaxBar) * (VOL_H - 2);
                const cls =
                  b.delta === null
                    ? "vol na"
                    : b.delta >= 0
                      ? "vol up"
                      : "vol down";
                return (
                  <rect
                    key={`v${b.day}${String(b.min)}`}
                    x={x(i) - bw * 0.35}
                    width={Math.max(1, bw * 0.7)}
                    y={volTop + VOL_H - h}
                    height={h}
                    className={cls}
                  />
                );
              })}
            </g>
            <text x={4} y={volTop + 10} className="tick">
              Volume (coloured by bar delta)
            </text>
            <g clipPath="url(#imb-clip)">
              {vis.map((b, k) => {
                const i = i0 + k;
                if (b.delta === null || !b.v) return null;
                const cls = b.v * (1 - (b.uncl ?? 0));
                const fi = cls > 0 ? b.delta / cls : 0;
                return (
                  <rect
                    key={`f${b.day}${String(b.min)}`}
                    x={x(i) - bw / 2}
                    width={Math.max(1, bw)}
                    y={imbTop}
                    height={IMB_H}
                    className={fi >= 0 ? "imb up" : "imb down"}
                    style={{ opacity: Math.min(1, 0.15 + Math.abs(fi) * 1.5) }}
                  >
                    <title>{`FI ${fi.toFixed(2)}`}</title>
                  </rect>
                );
              })}
            </g>
            <g clipPath="url(#delta-clip)">
              <line
                x1={0}
                x2={plotW}
                y1={deltaMid}
                y2={deltaMid}
                className="zero"
              />
              {rollPath.length > 1 ? (
                <polyline points={rollPath.join(" ")} className="cvd-roll" />
              ) : null}
              {cvdPath.length > 1 ? (
                <polyline points={cvdPath.join(" ")} className="cvd-line" />
              ) : null}
            </g>
            <text x={4} y={deltaTop + 10} className="tick">
              CVD session (blue) · rolling 5 m (amber) · zero line
              {vis.every((b) => b.delta === null)
                ? " — no footprint for these bars"
                : ""}
            </text>
            {tTicks.map((i) => (
              <text
                key={`t${String(i)}`}
                x={x(i)}
                y={H - 6}
                textAnchor="middle"
                className="tick"
              >
                {bars[i] ? hm(bars[i].min) : null}
              </text>
            ))}
            {livePrice !== null && livePrice >= ylo && livePrice <= yhi ? (
              <g pointerEvents="none" className="last-px">
                <line
                  x1={0}
                  x2={plotW + PROF_W}
                  y1={y(livePrice)}
                  y2={y(livePrice)}
                />
                <rect
                  data-link="chart-price"
                  x={plotW + PROF_W + 1}
                  y={y(livePrice) - 8}
                  width={AXIS_W - 2}
                  height={16}
                />
                <text x={plotW + PROF_W + 6} y={y(livePrice) + 4}>
                  {livePrice.toFixed(1)}
                </text>
              </g>
            ) : null}
            {crossOk && hb ? (
              <g pointerEvents="none">
                <line
                  x1={x(hIdx)}
                  x2={x(hIdx)}
                  y1={0}
                  y2={deltaTop + DELTA_H}
                  className="crosshair"
                />
                <rect
                  x={x(hIdx) - 22}
                  y={deltaTop + DELTA_H + 2}
                  width={44}
                  height={16}
                  className="axis-tag"
                />
                <text
                  x={x(hIdx)}
                  y={deltaTop + DELTA_H + 14}
                  textAnchor="middle"
                  className="axis-tag-t"
                >
                  {hm(hb.min)}
                </text>
                {hb.delta !== null && mouse.y >= volTop ? (
                  <text
                    x={x(hIdx) + 6}
                    y={deltaTop + 22}
                    className={`delta-tag ${hb.delta < 0 ? "down" : "up"}`}
                  >
                    {`Δ ${hb.delta > 0 ? "+" : ""}${hb.delta.toLocaleString("en-IN")} · CVD ${(cvdLine[hIdx] ?? 0).toLocaleString("en-IN")}`}
                  </text>
                ) : null}
              </g>
            ) : null}
            {crossP !== null && mouse !== null ? (
              <g pointerEvents="none">
                <line
                  x1={0}
                  x2={plotW}
                  y1={mouse.y}
                  y2={mouse.y}
                  className="crosshair"
                />
                <rect
                  x={plotW + PROF_W + 1}
                  y={mouse.y - 8}
                  width={AXIS_W - 2}
                  height={16}
                  className="axis-tag"
                />
                <text
                  x={plotW + PROF_W + 6}
                  y={mouse.y + 4}
                  className="axis-tag-t"
                >
                  {crossP.toFixed(1)}
                </text>
              </g>
            ) : null}
            <g
              className={`auto-btn${auto ? " on" : ""}`}
              onPointerDown={(e) => {
                e.stopPropagation();
                setView((v) => ({ ...v, ylo: null, yhi: null }));
              }}
            >
              <title>Auto-scale price</title>
              <rect
                x={W - AXIS_W + 4}
                y={H - TIME_H + 2}
                width={18}
                height={16}
                rx={3}
              />
              <text x={W - AXIS_W + 13} y={H - TIME_H + 14} textAnchor="middle">
                A
              </text>
            </g>
          </svg>
          {sigPicked ? (
            <BattleSignalCard
              key={sigPicked.id}
              s={sigPicked}
              onClose={() => {
                setSigPicked(null);
              }}
            />
          ) : null}
          {picked ? (
            <SignalCard
              s={picked}
              n={tradeNo.get(`${picked.ts}|${picked.strategy ?? ""}`) ?? 0}
              onClose={() => {
                setPicked(null);
              }}
            />
          ) : null}
        </div>
        <div className="chart-foot">
          VWAP curve: CANDLE-tier ({eod.vwap_curve?.method ?? "—"}); archived
          exact session VWAP{" "}
          {(eod.indicators?.vwap ?? null) === null
            ? "—"
            : (eod.indicators?.vwap ?? 0).toFixed(2)}
          . S/R: the strongest 3 levels each side, voted by the previous-day,
          weekly-composite and today's volume profile, PDH/PDL/PDC, previous
          week and month high/low, Initial Balance, untouched swing extremes,
          anchored VWAPs, order blocks
          {eod.options.snapshot_ts ? ", option-OI walls" : ""}; grey =
          low-volume gaps price crosses fast. Profiles: outline = week, faint =
          previous day, solid = today.
          {(() => {
            // the footer totals this session only; history sessions' tags are drawn but not summed here
            const sd = eod.session?.date;
            const tr = (eod.signals ?? []).filter(
              (t) => !t.session || t.session === sd,
            );
            const nh = (eod.signals ?? []).length - tr.length;
            const histNote =
              nh > 0
                ? ` ${String(nh)} more tagged trades on earlier sessions.`
                : "";
            if (tr.length === 0) return ` No trades this session.${histNote}`;
            const closed = tr.filter((t) => t.exit_ts);
            const pl = closed.reduce(
              (a, t) => a + (t.pnl_net ?? t.pnl ?? 0),
              0,
            );
            const won = closed.filter((t) => (t.pnl_net ?? t.pnl ?? 0) > 0);
            const src =
              tr[0]?.kind === "TAKEN"
                ? "trades taken"
                : tr[0]?.sim
                  ? "simulated trades (SIM: the system's own paper simulation; the agents took none)"
                  : "trades the system took in the replay";
            return ` Tags: ${String(tr.length)} ${src} (${String(won.length)} won of ${String(closed.length)} closed, ${pl >= 0 ? "+" : "−"}₹${Math.abs(Math.round(pl)).toLocaleString("en-IN")} net after costs on the risk code's lots).${histNote}`;
          })()}
        </div>
      </div>
    </div>
  );
}
