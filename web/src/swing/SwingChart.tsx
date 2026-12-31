import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  SWING_TFS,
  fmt,
  useSwingPoll,
  type SwingBar,
  type SwingChartBody,
  type SwingLevel,
  type SwingQuoteBody,
  type SwingSignalsBody,
  type SwingTf,
} from "./useSwing";

/**
 * A watchlist stock's chart (owner 2026-12-21 13:55 / 20:57): the Nifty intraday chart's tools and actions on
 * 30m, 1H, 4H, 1D and 1W candles of the cash line, with the swing support / resistance (top 3 a side).
 *
 * Navigation      drag in the plot pans (time and price) · wheel zooms time around the cursor
 *                 drag the price axis / wheel over it (or Shift + wheel) scales price · drag the time axis scales
 *                 time · double-click an axis resets it · double-click empty plot resets both · "A" = auto price
 * Drawing tools   cursor · trend line · ray · horizontal line · vertical line · box · price range ·
 *                 marker ▲ / ▼ · text · magnet (snaps to O/H/L/C) · delete selected · clear all · reset view
 *                 Lines and boxes: click the first point, click the second (Esc cancels). Click a drawing to
 *                 select it, drag it to move, drag a handle to reshape, Delete removes it. Drawings are kept per
 *                 stock in this browser and anchored in time, so they stay put when the timeframe changes.
 * Layers          candles, swing S/R zones with labels on the price axis, crosshair with price and time; the
 *                 expected range of each session (intraday), the volume pane coloured by bar delta and the delta /
 *                 CVD pane from the future's classified order flow, as on the Nifty chart (owner 2026-12-25).
 */

const AXIS_W = 64;
const TIME_H = 22;
const VOL_FRAC = 0.13; // the volume pane, coloured by bar delta
const FLOW_FRAC = 0.17; // the delta bars and CVD pane (owner 2026-12-25)
const PANE_GAP = 4;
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
  t: number; // time (ms since epoch), mapped to a fractional bar position through the bar times
  p: number;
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
  ylo: number | null;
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
  { t: "range", icon: "⇕", title: "Price range (Δ, %, bars)" },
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
  const p = Math.pow(10, Math.floor(Math.log10(raw || 1)));
  const m = raw / p;
  return (m < 1.5 ? 1 : m < 3.5 ? 2 : m < 7.5 ? 5 : 10) * p;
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

const TF_KEY = "galadriel.swing.tf";
let chosenTf: SwingTf | null = null;
/** The last timeframe chosen on any stock chart: this page's choice, else the browser's remembered one, else 1D. */
function readTf(): SwingTf {
  if (chosenTf) return chosenTf;
  try {
    const v = localStorage.getItem(TF_KEY);
    const hit = SWING_TFS.find((t) => t.tf === v);
    if (hit) chosenTf = hit.tf;
  } catch {
    /* no storage */
  }
  return chosenTf ?? "1d";
}

function rememberTf(t: SwingTf): void {
  chosenTf = t;
  try {
    localStorage.setItem(TF_KEY, t);
  } catch {
    /* storage refused: the choice lasts for this page */
  }
}

const MON = [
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
const DOW = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];

/** Times in IST, 24-hour (owner 2026-12-25 12:52), whatever the browser's time zone: the hover reads
 *  "Thu 24 Dec 2026 14:35 IST"; the axis shows each day's date at its first bar and HH:MM between. */
function label(ms: number, tf: SwingTf, long = false): string {
  const d = new Date(ms + 330 * 60_000); // IST wall clock read through the UTC getters
  const day = `${String(d.getUTCDate())} ${MON[d.getUTCMonth()] ?? ""}`;
  const hm = `${String(d.getUTCHours()).padStart(2, "0")}:${String(d.getUTCMinutes()).padStart(2, "0")}`;
  if (long) {
    const date = `${DOW[d.getUTCDay()] ?? ""} ${day} ${String(d.getUTCFullYear())}`;
    return tf === "1d" || tf === "1w" ? date : `${date} ${hm} IST`;
  }
  return tf === "1d" || tf === "1w" ? day : hm;
}

/** The axis label of a day's first bar: the date (with the year in January), or the month on daily charts. */
function dayLabel(ms: number, tf: SwingTf): string {
  const d = new Date(ms + 330 * 60_000);
  if (tf === "1d" || tf === "1w")
    return `${MON[d.getUTCMonth()] ?? ""} ${String(d.getUTCFullYear()).slice(2)}`;
  return `${DOW[d.getUTCDay()] ?? ""} ${String(d.getUTCDate())} ${MON[d.getUTCMonth()] ?? ""}`;
}

function loadDrawings(key: string): Drawing[] {
  try {
    const s = localStorage.getItem(key);
    return s ? (JSON.parse(s) as Drawing[]) : [];
  } catch {
    return [];
  }
}

const IST_MS = 330 * 60_000;
const OPEN_MIN = 9 * 60 + 15;
const CLOSE_MIN = 15 * 60 + 45;
const TF_MIN: Readonly<Record<string, number>> = {
  "5m": 5,
  "15m": 15,
  "30m": 30,
  "1h": 60,
  "4h": 240,
};

/** The start (ms) of the ``tf`` candle that holds ``ms``, as engine/plumbing/swing_view.aggregate buckets them
 *  (intraday aligned on 09:15 IST, days at IST midnight, weeks on Monday); null outside the session. */
function bucketStart(ms: number, tf: SwingTf): number | null {
  const d = new Date(ms + IST_MS);
  const day =
    Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate()) - IST_MS;
  const mins = d.getUTCHours() * 60 + d.getUTCMinutes();
  if (mins < OPEN_MIN || mins > CLOSE_MIN) return null;
  if (tf === "1d") return day;
  if (tf === "1w") return day - ((d.getUTCDay() + 6) % 7) * 86_400_000;
  const m = TF_MIN[tf] ?? 30;
  return day + (OPEN_MIN + Math.floor((mins - OPEN_MIN) / m) * m) * 60_000;
}

/** The stored and minute candles with the live price folded into the last one (or a new one when the price is in
 *  the next candle): owner 2026-12-22 12:44, the chart's price in real time. */
function withLive(
  bars: readonly SwingBar[],
  q: SwingQuoteBody | null,
  tf: SwingTf,
): readonly SwingBar[] {
  const lq = q?.chart ?? q?.EQ;
  const last = bars.at(-1);
  if (!lq || !last || !(lq.ltp > 0)) return bars;
  const at = (lq.ltt ?? lq.ts) * 1000;
  const start = bucketStart(at, tf);
  if (start === null) return bars;
  const lastStart = Date.parse(last.t);
  const p = lq.ltp;
  const dayH = tf === "1d" || tf === "1w" ? (lq.high ?? p) : p;
  const dayL = tf === "1d" || tf === "1w" ? (lq.low ?? p) : p;
  if (start === lastStart) {
    const upd: SwingBar = {
      ...last,
      h: Math.max(last.h, p, dayH),
      l: Math.min(last.l, p, dayL),
      c: p,
    };
    return [...bars.slice(0, -1), upd];
  }
  if (start > lastStart) {
    const o = tf === "1d" ? (lq.open ?? p) : p;
    return [
      ...bars,
      {
        t: new Date(start).toISOString(),
        o,
        h: Math.max(o, p, dayH),
        l: Math.min(o, p, dayL),
        c: p,
        v: null,
      },
    ];
  }
  return bars;
}

/** GEX at a level (owner 2027-01-01): positive → red ▼ (moves damped, volatility down), negative → green ▲
 *  (moves amplified, volatility up). The arrow shows the speed of moves, not their direction. */
const GEX_HELP =
  "GEX (gamma exposure): how much option dealers must buy or sell to stay hedged as price moves, from the nearest expiry's open interest at this level (₹ crore per 1 % move). Positive (red ▼): hedging works against the move, so price tends to stall or pin here (volatility down). Negative (green ▲): hedging adds to the move, so price tends to move fast through here (volatility up). The arrow is about speed, not direction; it assumes dealers are long calls and short puts.";

function gexArrow(v: number | null | undefined): string {
  return v === null || v === undefined || v === 0 ? "" : v > 0 ? "▼" : "▲";
}

function gexClass(v: number | null | undefined): string {
  return v !== null && v !== undefined && v < 0 ? "neg" : "pos";
}

function gexText(v: number | null | undefined): string {
  if (v === null || v === undefined) return "";
  return v > 0
    ? `\nGEX +${v.toFixed(1)} Cr per 1% — positive: moves tend to be damped here (stall / pin)`
    : `\nGEX ${v.toFixed(1)} Cr per 1% — negative: moves tend to speed up through here`;
}

const SIG_KEY = "galadriel.swing.signal";

function readSig(): boolean {
  try {
    return window.localStorage.getItem(SIG_KEY) !== "off";
  } catch {
    return true;
  }
}

function rememberSig(on: boolean): void {
  try {
    window.localStorage.setItem(SIG_KEY, on ? "on" : "off");
  } catch {
    // private window: the choice lasts for the page only
  }
}

/** The bar holding a minute: the last bar starting at or before it. */
function barOf(times: readonly number[], t: string): number {
  const ms = Date.parse(t);
  let lo = 0;
  let hi = times.length - 1;
  let ans = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if ((times[mid] ?? 0) <= ms) {
      ans = mid;
      lo = mid + 1;
    } else hi = mid - 1;
  }
  return ans;
}

const SIG_WORD: Record<string, string> = {
  A: "pullback",
  B: "VWAP reclaim",
  C: "band fade",
  D: "trap reversal",
};

/** VWAP Confluence markers (owner 2027-01-01): ▲ BUY CE below the candle, ▼ BUY PE above it; ✓ confirmed,
 *  × cancelled, ! exit warning, ✕ exit; the open signal's stop and target as dashed lines; EARLY? on the forming
 *  candle (provisional, never stored). */
function renderSignals(
  sig: SwingSignalsBody,
  times: readonly number[],
  x: (i: number) => number,
  y: (p: number) => number,
  bars: readonly SwingBar[],
  a0: number,
  a1: number,
  plotW: number,
): React.JSX.Element {
  const out: React.JSX.Element[] = [];
  sig.events.forEach((e, k) => {
    const i = barOf(times, e.t);
    if (i < a0 - 1 || i > a1 + 1 || i < 0) return;
    const b = bars[i];
    if (!b) return;
    const buy = e.side === "BUY";
    const cx = x(i);
    const tip = `${(e.at ?? e.t).slice(11, 16)} ${e.kind} ${e.side} (buy ${e.option})${e.playbook ? ` · ${SIG_WORD[e.playbook] ?? e.playbook}` : ""} @ ${e.price.toFixed(2)}${e.stop !== null ? ` · stop ${e.stop.toFixed(2)}` : ""}${e.target !== null ? ` · target ${e.target.toFixed(2)}` : ""}${e.grade ? ` · grade ${e.grade}` : ""}${e.exit ? ` · ${e.exit} ${e.pts !== undefined ? `${e.pts >= 0 ? "+" : ""}${e.pts.toFixed(2)} pts` : ""}` : ""}\n${e.reasons.join("\n")}`;
    const yb = buy ? y(b.l) + 14 : y(b.h) - 14;
    if (e.kind === "SIGNAL") {
      const pts = buy
        ? `${String(cx)},${String(yb - 8)} ${String(cx - 6)},${String(yb + 3)} ${String(cx + 6)},${String(yb + 3)}`
        : `${String(cx)},${String(yb + 8)} ${String(cx - 6)},${String(yb - 3)} ${String(cx + 6)},${String(yb - 3)}`;
      out.push(
        <g key={`s${String(k)}`} className={`sc-sig ${buy ? "buy" : "sell"}`}>
          <polygon points={pts} />
          <text x={cx} y={buy ? yb + 15 : yb - 9} textAnchor="middle">
            {buy ? "BUY CE" : "BUY PE"} · {e.playbook}
          </text>
          <title>{tip}</title>
        </g>,
      );
    } else {
      const mark =
        e.kind === "CONFIRM"
          ? `✓${e.grade ?? ""}`
          : e.kind === "CANCEL"
            ? "×"
            : e.kind === "WARN"
              ? "!"
              : `✕ ${e.exit ?? ""}`;
      out.push(
        <text
          key={`s${String(k)}`}
          className={`sc-sig-ev ${e.kind.toLowerCase()}`}
          x={cx + 8}
          y={buy ? y(b.l) + 26 : y(b.h) - 22}
        >
          {mark}
          <title>{tip}</title>
        </text>,
      );
    }
  });
  const a = sig.state?.active;
  if (a) {
    out.push(
      <g key="sig-active" className="sc-sig-lines">
        <line
          className="stop"
          x1={0}
          x2={plotW}
          y1={y(a.stop)}
          y2={y(a.stop)}
        />
        <line
          className="target"
          x1={0}
          x2={plotW}
          y1={y(a.target)}
          y2={y(a.target)}
        />
        <text x={plotW - 4} y={y(a.stop) - 3} textAnchor="end">
          stop {a.stop.toFixed(2)}
        </text>
        <text x={plotW - 4} y={y(a.target) - 3} textAnchor="end">
          target {a.target.toFixed(2)}
        </text>
      </g>,
    );
  }
  const early = sig.early;
  const lb = bars.at(-1);
  if (early && lb) {
    const i = bars.length - 1;
    out.push(
      <text
        key="sig-early"
        className={`sc-sig-early ${early.side === "BUY" ? "buy" : "sell"}`}
        x={x(i)}
        y={early.side === "BUY" ? y(lb.l) + 30 : y(lb.h) - 26}
        textAnchor="middle"
      >
        EARLY {early.side === "BUY" ? "CE" : "PE"}?
        <title>{`Provisional, on the candle still forming (not stored): ${early.reasons.join("; ")}`}</title>
      </text>,
    );
  }
  return <g className="sc-signals">{out}</g>;
}

export function SwingChart({ name }: { name: string }): React.JSX.Element {
  // owner 2026-12-28: the timeframe stays as chosen whichever ticker is picked (the chart remounts per ticker)
  const [tf, setTfState] = useState<SwingTf>(readTf);
  const setTf = (t: SwingTf): void => {
    rememberTf(t);
    setTfState(t);
  };
  const [body, err] = useSwingPoll<SwingChartBody>(
    `/api/swing/chart?u=${encodeURIComponent(name)}&tf=${tf}`,
    60_000,
  );
  // the live price every 2 s from the recorder's data socket; the candles themselves reload every 60 s
  const [quote] = useSwingPoll<SwingQuoteBody>(
    `/api/swing/quote?u=${encodeURIComponent(name)}`,
    2_000,
  );
  const bars: readonly SwingBar[] = useMemo(
    () => withLive(body?.bars ?? [], quote, tf),
    [body, quote, tf],
  );
  const lineQ = quote?.chart ?? quote?.EQ ?? null;
  const liveLtp: number | null = lineQ?.ltp ?? null;
  // the VWAP Confluence signal (owner 2027-01-01): computed in the background for the TBT list; this only shows it
  const [showSig, setShowSigState] = useState<boolean>(readSig);
  const setShowSig = (f: (v: boolean) => boolean): void => {
    setShowSigState((v) => {
      const nv = f(v);
      rememberSig(nv);
      return nv;
    });
  };
  const intraday = tf === "15m"; // generated and shown on the 15-minute chart (owner 2027-01-01 01:38)
  const [sig] = useSwingPoll<SwingSignalsBody>(
    showSig && intraday
      ? `/api/swing/signals?u=${encodeURIComponent(name)}`
      : null,
    10_000,
  );
  const levels: readonly SwingLevel[] = useMemo(
    () => body?.levels ?? [],
    [body],
  );
  const times = useMemo(() => bars.map((b) => Date.parse(b.t)), [bars]);
  const n = bars.length;
  const T = (k: number): number => times[k] ?? 0;
  const step = n > 1 ? (T(n - 1) - T(0)) / (n - 1) : 86_400_000;
  const homeView = useCallback(
    (): View => ({
      i0: Math.max(-0.5, n - 120),
      i1: n + 4,
      ylo: null,
      yhi: null,
    }),
    [n],
  );
  const [view, setView] = useState<View>(homeView);
  const [seen, setSeen] = useState(`${name}|${tf}|0`);
  const key = `${name}|${tf}|${String(n > 0 ? 1 : 0)}`;
  if (key !== seen) {
    setSeen(key);
    setView(homeView());
  }
  const [showSr, setShowSr] = useState(true);
  const [showVol, setShowVol] = useState(true);
  const [showFlow, setShowFlow] = useState(true);
  const [showVwap, setShowVwap] = useState(true);
  const [showEr, setShowEr] = useState(false); // off by default, as on the Nifty chart (owner 2026-12-28)
  const [showTable, setShowTable] = useState(true);
  const [tool, setTool] = useState<Tool>("cursor");
  const [magnet, setMagnet] = useState(true);
  const storeKey = `galadriel.swing.drawings.${name}`;
  const [drawings, setDrawings] = useState<Drawing[]>(() =>
    loadDrawings(storeKey),
  );
  const [drawKey, setDrawKey] = useState(storeKey);
  if (drawKey !== storeKey) {
    setDrawKey(storeKey);
    setDrawings(loadDrawings(storeKey));
  }
  const [draft, setDraft] = useState<Drawing | null>(null);
  const [sel, setSel] = useState<string | null>(null);
  const [mouse, setMouse] = useState<{ x: number; y: number } | null>(null);
  const drag = useRef<DragKind | null>(null);
  const host = useRef<HTMLDivElement>(null);
  const svgRef = useRef<SVGSVGElement>(null);
  const [size, setSize] = useState({ w: 800, h: 520 });

  useEffect(() => {
    try {
      localStorage.setItem(drawKey, JSON.stringify(drawings));
    } catch {
      /* storage unavailable: drawings live for this page only */
    }
  }, [drawings, drawKey]);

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
  const plotW = W - AXIS_W;
  const plotH = H - TIME_H;
  const volH = showVol ? Math.round(plotH * VOL_FRAC) : 0;
  const flowH = showFlow ? Math.round(plotH * FLOW_FRAC) : 0;
  const priceH =
    plotH - (volH ? volH + PANE_GAP : 0) - (flowH ? flowH + PANE_GAP : 0);
  const volTop = priceH + PANE_GAP;
  const flowTop = (volH ? volTop + volH : priceH) + PANE_GAP;
  const flowMid = flowTop + flowH / 2;
  const span = view.i1 - view.i0;
  const a0 = Math.max(0, Math.floor(view.i0));
  const a1 = Math.min(n, Math.ceil(view.i1));
  const vis = useMemo(() => bars.slice(a0, a1), [bars, a0, a1]);
  const autoHi = vis.length ? Math.max(...vis.map((b) => b.h)) : 1;
  const autoLo = vis.length ? Math.min(...vis.map((b) => b.l)) : 0;
  const pad = (autoHi - autoLo) * 0.08 || 1;
  const yhi = view.yhi ?? autoHi + pad;
  const ylo = view.ylo ?? autoLo - pad;
  const auto = view.ylo === null;
  const vmax = Math.max(1, ...vis.map((b) => b.v ?? 0));
  // CVD: cumulative bar delta, reset at each session open on intraday charts; over the loaded range on 1D / 1W
  const cvd = useMemo(() => {
    const intra = tf !== "1d" && tf !== "1w";
    const out: (number | null)[] = [];
    let acc = 0;
    let day = "";
    let any = false;
    for (const b of bars) {
      const d = b.t.slice(0, 10);
      if (intra && d !== day) {
        day = d;
        acc = 0;
        any = false;
      }
      if (b.delta === null || b.delta === undefined) {
        out.push(any ? acc : null);
        continue;
      }
      any = true;
      acc += b.delta;
      out.push(acc);
    }
    return out;
  }, [bars, tf]);
  const dVis = vis.map((b) => Math.abs(b.delta ?? 0));
  const dmax = Math.max(1, ...dVis);
  const cVis = cvd.slice(a0, a1).filter((v): v is number => v !== null);
  const cmax = Math.max(1, ...cVis.map((v) => Math.abs(v)));
  const flowBars = body?.flow?.bars ?? 0;

  const x = (i: number): number => ((i - view.i0) / span) * plotW;
  const y = (p: number): number => ((yhi - p) / (yhi - ylo)) * priceH;
  const iAt = (px: number): number => view.i0 + (px / plotW) * span;
  const pAt = (py: number): number => yhi - (py / priceH) * (yhi - ylo);
  const bw = plotW / span;
  // time ↔ fractional bar index, through the bar times (past the ends: the bar spacing)
  const iOf = (t: number): number => {
    if (n === 0) return 0;
    if (t <= T(0)) return (t - T(0)) / step;
    if (t >= T(n - 1)) return n - 1 + (t - T(n - 1)) / step;
    let lo = 0;
    let hi = n - 1;
    while (hi - lo > 1) {
      const m = (lo + hi) >> 1;
      if (T(m) <= t) lo = m;
      else hi = m;
    }
    return lo + (t - T(lo)) / Math.max(1, T(hi) - T(lo));
  };
  const tOf = (i: number): number => {
    if (n === 0) return 0;
    if (i <= 0) return T(0) + i * step;
    if (i >= n - 1) return T(n - 1) + (i - (n - 1)) * step;
    const k = Math.floor(i);
    return T(k) + (i - k) * (T(k + 1) - T(k));
  };

  const snap = (px: number, py: number): Pt => {
    const i = iAt(px);
    const p = pAt(py);
    if (!magnet) return { t: tOf(i), p };
    const k = Math.round(i);
    const b = k >= 0 && k < n ? bars[k] : undefined;
    if (!b) return { t: tOf(i), p };
    const best = [b.o, b.h, b.l, b.c].reduce(
      (acc, v) => (Math.abs(y(v) - py) < Math.abs(y(acc) - py) ? v : acc),
      b.c,
    );
    return Math.abs(y(best) - py) <= 14
      ? { t: T(k), p: best }
      : { t: tOf(i), p };
  };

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
      const ax = x(iOf(d.a.t));
      const ay = y(d.a.p);
      const bx = d.b ? x(iOf(d.b.t)) : ax;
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

  const region = (px: number, py: number): "plot" | "price" | "time" => {
    if (py > plotH) return "time";
    if (px > plotW) return "price";
    return "plot";
  };

  // two-finger pinch on phones and tablets (owner 2026-12-25): zooms time around the fingers' midpoint
  const touches = useRef(new Map<number, number>());
  const pinch = useRef<{ dist: number; at: number; v: View } | null>(null);
  const zoomBy = (k: number, at?: number): void => {
    setView((v) => {
      const c = at ?? (v.i0 + v.i1) / 2;
      const s2 = Math.min(Math.max(8, (v.i1 - v.i0) * k), n + 40);
      const f = (c - v.i0) / (v.i1 - v.i0);
      return { ...v, i0: c - f * s2, i1: c + (1 - f) * s2 };
    });
  };
  const onDown = (e: React.PointerEvent<SVGSVGElement>): void => {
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
    if (tool !== "cursor") {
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
              start: { t: tOf(iAt(px)), p: pAt(py) },
              orig: d,
            };
      }
      return;
    }
    setSel(null);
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
      const dt = tOf(iAt(px)) - d.start.t;
      const dp = pAt(py) - d.start.p;
      const o = d.orig;
      setDrawings((all) =>
        all.map((z) =>
          z.id === d.id
            ? {
                ...z,
                a: { t: o.a.t + dt, p: o.a.p + dp },
                ...(o.b ? { b: { t: o.b.t + dt, p: o.b.p + dp } } : {}),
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
      setView((v) => ({ ...v, i0: homeView().i0, i1: homeView().i1 }));
    else if (!hitDrawing(px, py)) resetAll();
  };

  const ticks = useMemo(() => {
    const out: number[] = [];
    const st = niceStep(yhi - ylo, 8);
    for (let p = Math.ceil(ylo / st) * st; p <= yhi; p += st) out.push(p);
    return out;
  }, [ylo, yhi]);
  // axis ticks: every day's (month's, on 1D / 1W) first bar carries its date; times fill the gaps, 64 px apart
  const tTicks = useMemo(() => {
    const daily = tf === "1d" || tf === "1w";
    const minBars = 64 / Math.max(0.01, plotW / span);
    const key = (t: string): string => (daily ? t.slice(0, 7) : t.slice(0, 10));
    const firsts: { b: SwingBar; i: number; day: boolean }[] = [];
    vis.forEach((b, k) => {
      const prev = k > 0 ? vis[k - 1] : a0 > 0 ? bars[a0 - 1] : undefined;
      if (!prev || key(prev.t) !== key(b.t))
        firsts.push({ b, i: a0 + k, day: true });
    });
    const kept: { b: SwingBar; i: number; day: boolean }[] = [];
    for (const f of firsts)
      if (kept.every((q) => Math.abs(q.i - f.i) >= minBars)) kept.push(f);
    const every = Math.max(1, Math.ceil(minBars));
    vis.forEach((b, k) => {
      const i = a0 + k;
      if (i % every === 0 && kept.every((q) => Math.abs(q.i - i) >= minBars))
        kept.push({ b, i, day: false });
    });
    return kept.sort((p, q) => p.i - q.i);
  }, [vis, a0, bars, tf, plotW, span]);

  const renderDrawing = (d: Drawing, preview: boolean): React.JSX.Element => {
    const ax = x(iOf(d.a.t));
    const ay = y(d.a.p);
    const bx = d.b ? x(iOf(d.b.t)) : ax;
    const by = d.b ? y(d.b.p) : ay;
    const cls = `drw${d.id === sel ? " sel" : ""}${preview ? " preview" : ""}`;
    let el: React.JSX.Element;
    switch (d.type) {
      case "trend":
        el = <line x1={ax} y1={ay} x2={bx} y2={by} />;
        break;
      case "ray":
        el = (
          <line
            x1={ax}
            y1={ay}
            x2={bx + (bx - ax) * 50}
            y2={by + (by - ay) * 50}
          />
        );
        break;
      case "hline":
        el = (
          <>
            <line x1={0} x2={plotW} y1={ay} y2={ay} />
            <text
              x={plotW - 4}
              y={ay - 3}
              textAnchor="end"
              className="drw-label"
            >
              {fmt(d.a.p)}
            </text>
          </>
        );
        break;
      case "vline":
        el = <line x1={ax} x2={ax} y1={0} y2={plotH} />;
        break;
      case "box":
        el = (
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
        const nb = Math.round(iOf(d.b?.t ?? d.a.t) - iOf(d.a.t));
        el = (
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
              {`${dp >= 0 ? "+" : ""}${dp.toFixed(2)} (${((dp / d.a.p) * 100).toFixed(2)}%) · ${String(nb)} bars`}
            </text>
          </>
        );
        break;
      }
      case "up":
        el = (
          <path
            d={`M ${String(ax)} ${String(ay + 2)} l -6 11 h 12 z`}
            className="drw-mk up"
          />
        );
        break;
      case "down":
        el = (
          <path
            d={`M ${String(ax)} ${String(ay - 2)} l -6 -11 h 12 z`}
            className="drw-mk down"
          />
        );
        break;
      case "text":
        el = (
          <text x={ax} y={ay} className="drw-text">
            {d.text}
          </text>
        );
        break;
    }
    return (
      <g key={d.id + (preview ? "-p" : "")} className={cls}>
        {el}
        {d.id === sel && !preview ? (
          <>
            <circle cx={ax} cy={ay} r={4} className="handle" />
            {d.b ? <circle cx={bx} cy={by} r={4} className="handle" /> : null}
          </>
        ) : null}
      </g>
    );
  };

  const last = bars.at(-1);
  const hoverI = mouse ? Math.round(iAt(mouse.x)) : null;
  const hb = hoverI !== null && hoverI >= 0 && hoverI < n ? bars[hoverI] : last;
  const pick = (t: Tool): void => {
    setTool(t);
    setDraft(null);
  };
  const toggles: readonly [
    string,
    boolean,
    (f: (v: boolean) => boolean) => void,
    string,
  ][] = [
    [
      "S/R",
      showSr,
      setShowSr,
      "swing support / resistance, top 3 a side (engine/ind/swing_levels.py)",
    ],
    [
      "Volume",
      showVol,
      setShowVol,
      "volume, coloured by the bar's order-flow delta",
    ],
    [
      "Δ / CVD",
      showFlow,
      setShowFlow,
      "bar delta (bought at the ask − sold at the bid, the future) and the cumulative delta",
    ],
    [
      "VWAP",
      showVwap,
      setShowVwap,
      "the continuous VWAP: the last 375 traded minutes (one session), so it carries on from the previous close and never breaks at the open; by the close it is the day's own session VWAP (1D / 1W: each session's VWAP)",
    ],
    [
      "Exp. range",
      showEr,
      setShowEr,
      "expected range of each session from its open and the previous close's ATM IV (intraday charts)",
    ],
    ["Levels table", showTable, setShowTable, "the levels with their evidence"],
    [
      "Signal",
      showSig,
      setShowSig,
      "VWAP Confluence BUY / SELL signals on 15-minute candles (shown on the 15-minute chart, TBT list): BUY = buy a CE, SELL = buy a PE. It keeps running in the background; this only shows or hides it. Display only — never an order.",
    ],
  ];

  return (
    <div className="swing-chart">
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
            title="Remove all drawings on this stock"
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
          <div className="chart-legend sc-bar">
            <b>{name}</b>
            <span className="tf-btns">
              {SWING_TFS.map((t) => (
                <button
                  type="button"
                  key={t.tf}
                  className={t.tf === tf ? "on" : ""}
                  onClick={() => {
                    setTf(t.tf);
                  }}
                >
                  {t.label}
                </button>
              ))}
              <span className="sep" />
              {toggles.map(([lab, on, set, title]) => (
                <button
                  key={lab}
                  type="button"
                  className={on ? "on" : ""}
                  title={title}
                  onClick={() => {
                    set((v) => !v);
                  }}
                >
                  {lab}
                </button>
              ))}
              <button
                type="button"
                className={auto ? "on" : ""}
                title="Auto-scale price"
                onClick={() => {
                  setView((v) => ({ ...v, ylo: null, yhi: null }));
                }}
              >
                A
              </button>
            </span>
            <div className="sc-info">
              {hb ? (
                <span className="sc-ohlc">
                  {label(Date.parse(hb.t), tf, true)} O {fmt(hb.o)} H{" "}
                  {fmt(hb.h)} L {fmt(hb.l)} C{" "}
                  <i className={hb.c >= hb.o ? "up" : "down"}>{fmt(hb.c)}</i>{" "}
                  Vol {(hb.v ?? 0).toLocaleString("en-IN")}
                  {hb.vwap !== undefined && hb.vwap !== null ? (
                    <>
                      {" "}
                      VWAP <i className="sc-vwap-lbl">{fmt(hb.vwap)}</i>
                    </>
                  ) : null}
                  {hb.delta !== undefined && hb.delta !== null ? (
                    <>
                      {" "}
                      Δ{" "}
                      <i className={hb.delta >= 0 ? "up" : "down"}>
                        {hb.delta > 0 ? "+" : ""}
                        {hb.delta.toLocaleString("en-IN")}
                      </i>{" "}
                      CVD{" "}
                      {(
                        cvd[
                          hoverI !== null && hoverI >= 0 && hoverI < n
                            ? hoverI
                            : n - 1
                        ] ?? 0
                      ).toLocaleString("en-IN")}
                    </>
                  ) : null}
                </span>
              ) : null}
              {lineQ ? (
                <span
                  className="sc-live"
                  title={`data socket, ${fmt(lineQ.age, 1)} s old${body?.contract ? ` · ${body.contract}` : ""}`}
                >
                  {" "}
                  ● LIVE {fmt(lineQ.ltp)}
                  {lineQ.chp !== undefined ? (
                    <i className={lineQ.chp >= 0 ? "up" : "down"}>
                      {" "}
                      {lineQ.chp >= 0 ? "+" : ""}
                      {fmt(lineQ.chp)}%
                    </i>
                  ) : null}
                </span>
              ) : body && body.live_minutes > 0 ? (
                <span className="muted"> · today live</span>
              ) : null}
            </div>
          </div>
          <div className="chart-host" ref={host}>
            {err ? <div className="sc-msg">chart: {err}</div> : null}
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
            {body && n === 0 ? (
              <div className="sc-msg">
                No candles stored yet for {name}: the history loads after the
                session.
              </div>
            ) : null}
            <svg
              ref={svgRef}
              className="eod-chart"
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
            >
              <rect className="bg" x={0} y={0} width={W} height={H} />
              <defs>
                <clipPath id={`sc-clip-${name}`}>
                  <rect x={0} y={0} width={plotW} height={priceH} />
                </clipPath>
                <clipPath id={`sc-clipp-${name}`}>
                  <rect
                    x={0}
                    y={priceH}
                    width={plotW}
                    height={plotH - priceH}
                  />
                </clipPath>
              </defs>
              {ticks.map((p) => (
                <g key={p} className="sc-grid">
                  <line x1={0} x2={plotW} y1={y(p)} y2={y(p)} />
                  <text x={plotW + 4} y={y(p) + 4}>
                    {fmt(p)}
                  </text>
                </g>
              ))}
              <g clipPath={`url(#sc-clip-${name})`}>
                {showSr
                  ? levels.map((z) => {
                      const res = z.role === "RESISTANCE";
                      return (
                        <g
                          key={z.id}
                          className={`sc-lvl ${res ? "res" : "sup"}`}
                        >
                          <rect
                            x={0}
                            width={plotW}
                            y={y(z.high)}
                            height={Math.max(2, y(z.low) - y(z.high))}
                          />
                          <line
                            x1={0}
                            x2={plotW}
                            y1={y(z.price)}
                            y2={y(z.price)}
                          />
                          <text x={6} y={res ? y(z.high) - 3 : y(z.low) + 11}>
                            {gexArrow(z.gex_cr) ? (
                              <tspan className={`sc-gex ${gexClass(z.gex_cr)}`}>
                                {gexArrow(z.gex_cr)}{" "}
                              </tspan>
                            ) : null}
                            {z.label} {fmt(z.price)} · {z.strength ?? ""} ·{" "}
                            {z.sources.slice(0, 3).join(" + ")}
                          </text>
                          <title>{`${z.label} ${fmt(z.price)} (${fmt(z.low)}–${fmt(z.high)}), score ${z.score.toFixed(2)}\n${z.sources.join("\n")}${gexText(z.gex_cr)}`}</title>
                        </g>
                      );
                    })
                  : null}
                {vis.map((b, k) => {
                  const i = a0 + k;
                  const up = b.c >= b.o;
                  const cx = x(i);
                  const w = Math.max(1, bw * 0.7);
                  return (
                    <g key={b.t} className={`sc-cdl ${up ? "up" : "down"}`}>
                      <line x1={cx} x2={cx} y1={y(b.h)} y2={y(b.l)} />
                      <rect
                        x={cx - w / 2}
                        width={w}
                        y={y(Math.max(b.o, b.c))}
                        height={Math.max(1, Math.abs(y(b.o) - y(b.c)))}
                      />
                    </g>
                  );
                })}
                {showEr && tf !== "1d" && tf !== "1w"
                  ? [
                      ...(body?.expected_range?.days ?? []),
                      ...(body?.expected_range?.today
                        ? [body.expected_range.today]
                        : []),
                    ].map((er) => {
                      // one session's bands, across that session's bars only (the Nifty chart's drawing)
                      let e0 = -1;
                      let e1 = -1;
                      bars.forEach((b, i) => {
                        if (b.t.slice(0, 10) === er.day) {
                          if (e0 < 0) e0 = i;
                          e1 = i;
                        }
                      });
                      const s0 = Math.max(e0, a0);
                      const s1 = Math.min(e1, a1 - 1);
                      if (e0 < 0 || s1 < s0) return null;
                      const xa = x(s0) - bw / 2;
                      const xb = x(s1) + bw / 2;
                      const band = (
                        v: number,
                        cls: string,
                        lab: string,
                      ): React.JSX.Element | null =>
                        v < ylo || v > yhi ? null : (
                          <g key={`${er.day}-${lab}`}>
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
                              {lab} {fmt(v)}
                            </text>
                          </g>
                        );
                      const lv = er.live;
                      return (
                        <g key={`er${er.day}`} className="er">
                          <title>{`Expected range ${er.day}: open ${fmt(er.open)}, σ ${fmt(er.sigma_pts)} (${fmt(er.sigma_pct, 2)} %) from the ${er.iv_day ?? "previous"} close ATM IV ${fmt(er.iv_prev ?? null, 1)} %; typical day range ${fmt(er.range_pts.p50)} (p80 ${fmt(er.range_pts.p80)})${er.actual ? `; actual ${fmt(er.actual.low)}–${fmt(er.actual.high)}` : ""}. ${body?.expected_range?.calibration ?? ""}`}</title>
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
                {tf === "15m"
                  ? vis.map((b, k) =>
                      b.trap ? (
                        // owner 2026-12-30: T above the candle — green buyer trap, red seller trap
                        <text
                          key={`trap${b.t}`}
                          className={`sc-trap ${b.trap.kind === "BUYER" ? "buyer" : "seller"}${b.trap.confirmed ? "" : " prov"}`}
                          x={x(a0 + k)}
                          y={y(b.h) - 6}
                          textAnchor="middle"
                        >
                          <title>{`${b.trap.kind === "BUYER" ? "Buyer" : "Seller"} trap${b.trap.confirmed ? "" : " (provisional: the next bar has not closed)"} — ${b.trap.why}`}</title>
                          T
                        </text>
                      ) : null,
                    )
                  : null}
                {showSig && intraday && sig
                  ? renderSignals(sig, times, x, y, bars, a0, a1, plotW)
                  : null}
                {showVwap ? (
                  // one line through every session (owner 2026-12-28): broken only where no minute was recorded
                  <path
                    className="sc-vwap"
                    d={bars
                      .map((b, i) => {
                        if (i < a0 - 1 || i > a1) return "";
                        const v = b.vwap;
                        if (v === null || v === undefined) return "";
                        const pv = i > 0 ? bars[i - 1]?.vwap : null;
                        const cmd =
                          pv === null || pv === undefined || i === a0 - 1
                            ? "M"
                            : "L";
                        return `${cmd}${x(i).toFixed(1)},${y(v).toFixed(1)}`;
                      })
                      .join(" ")}
                  />
                ) : null}
                {drawings.map((d) => renderDrawing(d, false))}
                {draft ? renderDrawing(draft, true) : null}
              </g>
              <g clipPath={`url(#sc-clipp-${name})`}>
                {volH ? (
                  <>
                    <line
                      className="sc-pane"
                      x1={0}
                      x2={plotW}
                      y1={volTop - PANE_GAP / 2}
                      y2={volTop - PANE_GAP / 2}
                    />
                    {vis.map((b, k) => {
                      const vh = ((b.v ?? 0) / vmax) * (volH - 2);
                      const w = Math.max(1, bw * 0.7);
                      const cls =
                        b.delta === null || b.delta === undefined
                          ? "na"
                          : b.delta >= 0
                            ? "up"
                            : "down";
                      return (
                        <rect
                          key={`v${b.t}`}
                          className={`sc-vol ${cls}`}
                          x={x(a0 + k) - w / 2}
                          width={w}
                          y={volTop + volH - vh}
                          height={vh}
                        />
                      );
                    })}
                    <text className="sc-pane-lbl" x={4} y={volTop + 10}>
                      Volume (coloured by bar delta)
                      {flowBars === 0 ? " · no order flow recorded yet" : ""}
                    </text>
                  </>
                ) : null}
                {flowH ? (
                  <>
                    <line
                      className="sc-pane"
                      x1={0}
                      x2={plotW}
                      y1={flowTop - PANE_GAP / 2}
                      y2={flowTop - PANE_GAP / 2}
                    />
                    <line
                      className="sc-zero"
                      x1={0}
                      x2={plotW}
                      y1={flowMid}
                      y2={flowMid}
                    />
                    {vis.map((b, k) => {
                      if (b.delta === null || b.delta === undefined)
                        return null;
                      const h = (Math.abs(b.delta) / dmax) * (flowH / 2 - 2);
                      const w = Math.max(1, bw * 0.6);
                      return (
                        <rect
                          key={`d${b.t}`}
                          className={`sc-delta ${b.delta >= 0 ? "up" : "down"}`}
                          x={x(a0 + k) - w / 2}
                          width={w}
                          y={b.delta >= 0 ? flowMid - h : flowMid}
                          height={Math.max(0.5, h)}
                        />
                      );
                    })}
                    <path
                      className="sc-cvd"
                      d={cvd
                        .map((v, i) => {
                          if (v === null || i < a0 - 1 || i > a1) return "";
                          const prev = i > 0 ? cvd[i - 1] : null;
                          const yy = flowMid - (v / cmax) * (flowH / 2 - 2);
                          const cmd =
                            prev === null || prev === undefined || i === a0 - 1
                              ? "M"
                              : "L";
                          return `${cmd}${x(i).toFixed(1)},${yy.toFixed(1)}`;
                        })
                        .join(" ")}
                    />
                    <text className="sc-pane-lbl" x={4} y={flowTop + 10}>
                      Δ bars (max {Math.round(dmax).toLocaleString("en-IN")}) ·{" "}
                      <tspan className="sc-cvd-lbl">CVD</tspan>
                      {tf === "1d" || tf === "1w"
                        ? " (over the range)"
                        : " (per session)"}
                      {body?.flow?.today === "live"
                        ? " · today live (data-socket prints; replaced after the session)"
                        : ""}
                    </text>
                  </>
                ) : null}
              </g>
              {showSr
                ? levels.map((z) => (
                    <g
                      key={`ax${z.id}`}
                      className={`sc-axlbl ${z.role === "RESISTANCE" ? "res" : "sup"}`}
                    >
                      <rect
                        x={plotW}
                        y={y(z.price) - 8}
                        width={AXIS_W}
                        height={16}
                      />
                      <text x={plotW + 4} y={y(z.price) + 4}>
                        {z.label} {fmt(z.price)}
                      </text>
                    </g>
                  ))
                : null}
              {last ? (
                <g className="sc-last">
                  <line x1={0} x2={plotW} y1={y(last.c)} y2={y(last.c)} />
                  <rect
                    x={plotW}
                    y={y(last.c) - 8}
                    width={AXIS_W}
                    height={16}
                  />
                  <text x={plotW + 4} y={y(last.c) + 4}>
                    {fmt(last.c)}
                  </text>
                </g>
              ) : null}
              {tTicks.map(({ b, i, day }) => (
                <g key={`t${b.t}`}>
                  {day ? (
                    <line
                      className="sc-daysep"
                      x1={x(i) - bw / 2}
                      x2={x(i) - bw / 2}
                      y1={0}
                      y2={plotH}
                    />
                  ) : null}
                  <text
                    className={`sc-time${day ? " day" : ""}`}
                    x={x(i)}
                    y={H - 6}
                    textAnchor="middle"
                  >
                    {day
                      ? dayLabel(Date.parse(b.t), tf)
                      : label(Date.parse(b.t), tf)}
                  </text>
                </g>
              ))}
              <text className="sc-time" x={plotW + 4} y={H - 6}>
                IST
              </text>
              {mouse && mouse.x < plotW && mouse.y < plotH ? (
                <g className="sc-cross">
                  <line x1={mouse.x} x2={mouse.x} y1={0} y2={plotH} />
                  <line x1={0} x2={plotW} y1={mouse.y} y2={mouse.y} />
                  <rect
                    x={plotW}
                    y={mouse.y - 8}
                    width={AXIS_W}
                    height={16}
                    className="lbl"
                  />
                  <text x={plotW + 4} y={mouse.y + 4} className="lbl">
                    {fmt(pAt(mouse.y))}
                  </text>
                  {n > 0 ? (
                    <>
                      <rect
                        x={mouse.x - 52}
                        y={plotH + 2}
                        width={104}
                        height={16}
                        className="lbl"
                      />
                      <text
                        x={mouse.x}
                        y={plotH + 14}
                        textAnchor="middle"
                        className="lbl"
                      >
                        {label(tOf(iAt(mouse.x)), tf, true)}
                      </text>
                    </>
                  ) : null}
                </g>
              ) : null}
            </svg>
          </div>
          {body?.levels_note ? (
            <div className="sc-note muted">{body.levels_note}</div>
          ) : null}
          {showTable && levels.length > 0 ? (
            <div className="sc-levels">
              {/* owner 2026-12-28: the levels are recomputed every minute in the session (live chains, flow,
                  candles); the distance column follows the live price every 2 s */}
              <div className="sc-levels-cap muted">
                levels computed{" "}
                {body?.levels_at ? `${body.levels_at.slice(11, 19)} IST` : "—"}
                {body?.levels_chain === "LIVE"
                  ? " from the live option chains"
                  : body?.levels_chain === "STORED"
                    ? " from the last stored chains"
                    : ""}{" "}
                · recomputed every minute in the session · distance from the
                live price {fmt(liveLtp)}
              </div>
              <div className="sc-levels-cap sc-gex-help">
                <b>GEX (gamma exposure)</b>: how much option dealers must buy or
                sell to stay hedged as price moves, from the nearest
                expiry&apos;s open interest at the level, in ₹ crore per 1 %
                move. <span className="sc-gex pos">▼ positive</span>: their
                hedging works against the move, so price tends to slow down,
                stall or pin at the level (volatility down).{" "}
                <span className="sc-gex neg">▲ negative</span>: their hedging
                adds to the move, so price tends to move fast through the level
                (volatility up). The arrow is about the speed of moves, not
                their direction; it assumes dealers are long calls and short
                puts, a common model the data cannot confirm.
              </div>
              <table>
                <thead>
                  <tr>
                    <th>level</th>
                    <th>price</th>
                    <th>zone</th>
                    <th>distance</th>
                    <th>strength</th>
                    <th title={GEX_HELP}>GEX ⓘ</th>
                    <th>order flow</th>
                    <th>last touch</th>
                    <th>built from</th>
                  </tr>
                </thead>
                <tbody>
                  {[...levels]
                    .sort((a, b2) => b2.price - a.price)
                    .map((z) => (
                      <tr
                        key={`t${z.id}`}
                        className={z.role === "RESISTANCE" ? "res" : "sup"}
                      >
                        <td>{z.label}</td>
                        <td>{fmt(z.price)}</td>
                        <td>
                          {fmt(z.low)}–{fmt(z.high)}
                        </td>
                        <td>
                          {(() => {
                            // from the live price when there is one; ATR recovered from the server's own pair
                            const sd = z.dist ?? 0;
                            const atr = z.dist_atr
                              ? Math.abs(sd / z.dist_atr)
                              : null;
                            const d =
                              liveLtp !== null
                                ? Math.abs(z.price - liveLtp)
                                : Math.abs(sd);
                            return `${fmt(d)} (${atr ? fmt(d / atr, 1) : "—"} ATR)`;
                          })()}
                        </td>
                        <td>
                          {z.strength ?? "—"} · {z.score.toFixed(2)}
                        </td>
                        <td title={`${GEX_HELP}${gexText(z.gex_cr)}`}>
                          {z.gex_cr === null || z.gex_cr === undefined ? (
                            "—"
                          ) : (
                            <span className={`sc-gex ${gexClass(z.gex_cr)}`}>
                              {gexArrow(z.gex_cr)} {z.gex_cr > 0 ? "+" : ""}
                              {z.gex_cr.toFixed(1)} Cr
                            </span>
                          )}
                        </td>
                        <td title={z.confirmation?.events.join(", ") ?? ""}>
                          {z.confirmation?.state ?? "—"}
                          {z.confirmation?.events.length
                            ? ` · ${z.confirmation.events.join(", ")}`
                            : ""}
                        </td>
                        <td title={z.confirmation?.last_touch?.why ?? ""}>
                          {z.confirmation?.last_touch
                            ? `${z.confirmation.last_touch.date.slice(5)} ${z.confirmation.last_touch.winner.toLowerCase()}${z.confirmation.last_touch.flow ? "" : " (price)"}`
                            : "—"}
                        </td>
                        <td className="src">
                          {z.sources.slice(0, 4).join(" + ")}
                        </td>
                      </tr>
                    ))}
                </tbody>
              </table>
            </div>
          ) : null}
        </div>
      </div>
    </div>
  );
}
