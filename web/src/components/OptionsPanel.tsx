import { useEffect, useMemo, useRef, useState } from "react";

// Owner 2026-12-14 02:28 / 03:25: under the futures chart, in a window of the same size, the options the trading
// system used that day (paper / live trades, replay / simulation trades, evaluated candidates); selecting one loads
// its 5-minute candles built from Fyers' own 1-minute candles (the same data Fyers' chart draws), with numbered
// bubbles numbered in the order the trades were taken (Entry 1 / Exit 1 / SL 1 / Trailing SL 1, then 2 …; owner
// 2026-12-14 11:39), the stepped stop line and the target line.

interface Leg {
  ts?: string | null;
  lots?: number | null;
  exit?: number | null;
  why?: string | null;
}
interface Trade {
  source: string;
  strategy?: string | null;
  entry_ts?: string | null;
  entry?: number | null;
  stop?: number | null;
  target?: number | null;
  exit_ts?: string | null;
  exit?: number | null;
  legs: Leg[];
  status?: string | null;
  pnl?: number | null;
  lots?: number | null;
  /** Trailing-stop moves (owner 2026-12-14 11:39): premium (estimated from the futures stop) and futures level. */
  stop_moves?: {
    ts?: string | null;
    stop?: number | null;
    stop_fut?: number | null;
    estimated?: boolean;
    reason?: string | null;
  }[];
  stop_fut?: number | null;
}
interface Contract {
  symbol: string;
  label: string;
  roles: string[];
  trades: Trade[];
  candidates?: {
    ts?: string | null;
    strategy?: string | null;
    verdict?: string | null;
  }[];
}
interface Candle {
  t: string;
  o: number;
  h: number;
  l: number;
  c: number;
  v: number | null;
}
interface CandleBody {
  candles: Candle[];
  source?: string | null;
  fyers_error?: string | null;
  stale?: boolean;
}

const PAD_L = 8;
const PAD_R = 56;
const PAD_T = 26;
const PAD_B = 22;
const BAR_MIN = 5; // owner 2026-12-14 03:25: the options chart shows 5-minute candles only

function hhmm(iso: string | null | undefined): string {
  return iso ? iso.slice(11, 16) : "—";
}
function rupee(x: number | null | undefined): string {
  return typeof x === "number" ? `₹${x.toFixed(2)}` : "—";
}

/** The 5-minute bucket of a timestamp, to the minute (YYYY-MM-DDTHH:MM). */
export function bucket(iso: string | null | undefined): string {
  if (!iso || iso.length < 16) return "";
  const mm = Number(iso.slice(14, 16));
  return `${iso.slice(0, 14)}${String(mm - (mm % BAR_MIN)).padStart(2, "0")}`;
}

/** 1-minute candles → 5-minute candles (open first, high max, low min, close last, volume sum). */
export function toFive(c1: readonly Candle[]): Candle[] {
  const out: Candle[] = [];
  for (const k of c1) {
    const key = bucket(k.t);
    const last = out[out.length - 1];
    if (last?.t === key) {
      last.h = Math.max(last.h, k.h);
      last.l = Math.min(last.l, k.l);
      last.c = k.c;
      last.v = last.v === null || k.v === null ? null : last.v + k.v;
    } else {
      out.push({ ...k, t: key });
    }
  }
  return out;
}

function useSize(): [
  React.RefObject<HTMLDivElement | null>,
  { w: number; h: number },
] {
  const ref = useRef<HTMLDivElement | null>(null);
  const [size, setSize] = useState({ w: 600, h: 400 });
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const ro = new ResizeObserver((es) => {
      const r = es[0]?.contentRect;
      if (r)
        setSize({
          w: Math.max(240, Math.floor(r.width)),
          h: Math.max(160, Math.floor(r.height)),
        });
    });
    ro.observe(el);
    return () => {
      ro.disconnect();
    };
  }, []);
  return [ref, size];
}

function usePoll<T>(
  url: string | null,
  live: boolean,
): [T | null, string | null] {
  const [data, setData] = useState<T | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    if (!url) return;
    let alive = true;
    const load = async (): Promise<void> => {
      try {
        const r = await fetch(url, { credentials: "same-origin" });
        if (!r.ok)
          throw new Error(`${url.split("?")[0] ?? url} ${String(r.status)}`);
        const j = (await r.json()) as T;
        if (alive) {
          setData(j);
          setErr(null);
        }
      } catch (e) {
        if (alive) setErr(String(e));
      }
    };
    setData(null);
    void load();
    const id = live ? window.setInterval(() => void load(), 30000) : undefined;
    return () => {
      alive = false;
      if (id !== undefined) window.clearInterval(id);
    };
  }, [url, live]);
  return [data, err];
}

export function OptionsPanel({ date }: { date: string }): React.JSX.Element {
  const today =
    new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" }) ===
    date;
  const [lst, errL] = usePoll<{ contracts: Contract[] }>(
    `/api/options/contracts?date=${date}`,
    today,
  );
  const list = lst?.contracts ?? null;
  const [pick, setPick] = useState<string | null>(null);
  const sel = pick ?? list?.[0]?.symbol ?? null;
  const [body, errC] = usePoll<CandleBody>(
    sel
      ? `/api/options/candles?symbol=${encodeURIComponent(sel)}&date=${date}`
      : null,
    today,
  );
  const cur = list?.find((c) => c.symbol === sel) ?? null;
  // trade numbers: the day's trades of each source (paper / live / replay / sim) in entry order — B1 / S1, B2 / S2 …
  const seq = useMemo(() => {
    const all: { key: string; source: string; ts: string }[] = [];
    for (const c of list ?? [])
      for (const t of c.trades)
        all.push({
          key: `${c.symbol}|${t.entry_ts ?? ""}`,
          source: t.source,
          ts: t.entry_ts ?? "",
        });
    all.sort((a, b) => a.ts.localeCompare(b.ts));
    const n = new Map<string, number>();
    const per = new Map<string, number>();
    for (const x of all) {
      const k = (per.get(x.source) ?? 0) + 1;
      per.set(x.source, k);
      n.set(x.key, k);
    }
    return n;
  }, [list]);
  const num = (t: Trade): number =>
    cur ? (seq.get(`${cur.symbol}|${t.entry_ts ?? ""}`) ?? 0) : 0;
  const five = useMemo(() => toFive(body?.candles ?? []), [body]);
  const err = errL ?? errC;

  return (
    <div
      className="options-panel"
      style={{
        display: "flex",
        flexDirection: "column",
        height: "100%",
        minHeight: 0,
      }}
    >
      <div className="muted" style={{ fontSize: 12 }}>
        <b>Options used by the trading system</b> · {date} · 5-minute candles ·{" "}
        {body?.source === "FYERS_HISTORY"
          ? "from Fyers' own 1-minute candles (last traded price — as on Fyers)"
          : body?.source === "RECORDED_TICKS"
            ? `rebuilt from recorded quotes (Fyers returned no candles${body.fyers_error ? `: ${body.fyers_error}` : ""})`
            : list?.length === 0
              ? "no option used this day (no paper / live trade, replay or evaluated candidate)"
              : "loading…"}
        {body?.stale ? " · cached" : ""}
        {err ? ` · ${err}` : ""}
      </div>
      <div style={{ display: "flex", gap: 8, flex: "1 1 0", minHeight: 0 }}>
        <div
          style={{
            width: 180,
            flex: "0 0 180px",
            overflowY: "auto",
            fontSize: 12,
          }}
          role="listbox"
          aria-label="Option contracts"
        >
          {(list ?? []).map((c) => (
            <div
              key={c.symbol}
              role="option"
              aria-selected={c.symbol === sel}
              tabIndex={0}
              onClick={() => {
                setPick(c.symbol);
              }}
              onKeyDown={(e) => {
                if (e.key === "Enter") setPick(c.symbol);
              }}
              style={{
                cursor: "pointer",
                padding: "2px 4px",
                borderRadius: 4,
                background:
                  c.symbol === sel ? "rgba(120,140,255,0.18)" : "transparent",
              }}
            >
              {c.label}
              <span className="muted">
                {" "}
                · {c.roles.join("/").toLowerCase()}
              </span>
            </div>
          ))}
        </div>
        <div
          style={{
            flex: "1 1 0",
            minWidth: 0,
            display: "flex",
            flexDirection: "column",
            minHeight: 0,
          }}
        >
          {cur ? (
            <Chart
              key={cur.symbol}
              candles={five}
              trades={cur.trades}
              num={num}
            />
          ) : (
            <div style={{ flex: "1 1 0" }} />
          )}
          {cur ? <TradeLines c={cur} num={num} /> : null}
        </div>
      </div>
    </div>
  );
}

interface View {
  i0: number;
  i1: number;
  ylo: number | null; // null = auto-fit the visible candles and trade lines
  yhi: number | null;
}
type Drag =
  | { k: "pan"; x: number; y: number; v: View; lo: number; hi: number }
  | { k: "yscale"; y: number; lo: number; hi: number }
  | { k: "xscale"; x: number; v: View };

/** The 5-minute option chart. Navigation as on the futures chart (owner 2026-12-14 05:04): drag in the plot pans
 * time and price · wheel zooms time around the cursor · wheel over the price axis (or shift + wheel) and dragging
 * the price axis scale price · dragging the time axis scales time · double-click or ↺ resets. */
function Chart({
  candles,
  trades,
  num,
}: {
  candles: Candle[];
  trades: Trade[];
  num: (t: Trade) => number;
}): React.JSX.Element {
  const [ref, size] = useSize();
  const svgRef = useRef<SVGSVGElement | null>(null);
  const W = size.w;
  const H = size.h;
  const plotW = Math.max(40, W - PAD_L - PAD_R);
  const plotH = Math.max(40, H - PAD_T - PAD_B);
  const n = candles.length;
  // null = the home view (the whole day, following new candles); any pan / zoom stores the owner's own view
  const [user, setUser] = useState<View | null>(null);
  const homeV: View = {
    i0: -0.5,
    i1: Math.max(n, 12) - 0.5,
    ylo: null,
    yhi: null,
  };
  const view = user ?? homeV;
  const setView = (f: View | ((v: View) => View)): void => {
    setUser((u) => (typeof f === "function" ? f(u ?? homeV) : f));
  };
  const span = view.i1 - view.i0;
  const vis = candles.filter(
    (_, i) => i >= Math.floor(view.i0) && i <= Math.ceil(view.i1),
  );
  const auto = useMemo(() => {
    const prices: number[] = [];
    for (const k of vis) prices.push(k.h, k.l);
    for (const t of trades) {
      for (const p of [
        t.entry,
        t.stop,
        t.target,
        t.exit,
        ...t.legs.map((l) => l.exit),
        ...(t.stop_moves ?? []).map((m) => m.stop),
      ])
        if (typeof p === "number") prices.push(p);
    }
    const lo = prices.length ? Math.min(...prices) : 0;
    const hi = prices.length ? Math.max(...prices) : 1;
    const pad = (hi - lo) * 0.08 || 1;
    return { lo: lo - pad, hi: hi + pad };
  }, [vis, trades]);
  const ylo = view.ylo ?? auto.lo;
  const yhi = view.yhi ?? auto.hi;
  const xOf = (i: number): number => PAD_L + ((i - view.i0) / span) * plotW;
  const iAt = (px: number): number => view.i0 + ((px - PAD_L) / plotW) * span;
  const y = (p: number): number => PAD_T + ((yhi - p) / (yhi - ylo)) * plotH;
  const pAt = (py: number): number =>
    yhi - ((py - PAD_T) / plotH) * (yhi - ylo);
  const cw = plotW / span;
  const idx = new Map(candles.map((k, i) => [k.t.slice(0, 16), i]));
  const x = (iso: string | null | undefined): number | null => {
    const i = idx.get(bucket(iso));
    return i === undefined ? null : xOf(i);
  };
  const [mouse, setMouse] = useState<{ x: number; y: number } | null>(null);
  const drag = useRef<Drag | null>(null);

  const onWheel = (e: WheelEvent): void => {
    e.preventDefault();
    const el = svgRef.current;
    if (!el) return;
    const r = el.getBoundingClientRect();
    const px = e.clientX - r.left;
    const py = e.clientY - r.top;
    const k = e.deltaY > 0 ? 1.12 : 1 / 1.12;
    if (e.shiftKey || px > PAD_L + plotW) {
      const at = pAt(Math.min(Math.max(py, PAD_T), PAD_T + plotH));
      setView((v) => ({
        ...v,
        yhi: at + (yhi - at) * k,
        ylo: at - (at - ylo) * k,
      }));
      return;
    }
    const at = iAt(px);
    setView((v) => {
      const s = Math.min(Math.max(6, (v.i1 - v.i0) * k), n + 40);
      const f = (at - v.i0) / (v.i1 - v.i0);
      return { ...v, i0: at - f * s, i1: at + (1 - f) * s };
    });
  };
  const wheelRef = useRef(onWheel);
  useEffect(() => {
    wheelRef.current = onWheel;
  });
  useEffect(() => {
    const el = svgRef.current;
    if (!el) return;
    const h = (e: WheelEvent): void => {
      wheelRef.current(e);
    };
    el.addEventListener("wheel", h, { passive: false }); // the page never scrolls under the chart
    return () => {
      el.removeEventListener("wheel", h);
    };
  }, []);

  const onDown = (e: React.PointerEvent<SVGSVGElement>): void => {
    if (e.button !== 0) return;
    const r = e.currentTarget.getBoundingClientRect();
    const px = e.clientX - r.left;
    const py = e.clientY - r.top;
    e.currentTarget.setPointerCapture(e.pointerId);
    if (px > PAD_L + plotW)
      drag.current = { k: "yscale", y: py, lo: ylo, hi: yhi };
    else if (py > PAD_T + plotH) drag.current = { k: "xscale", x: px, v: view };
    else drag.current = { k: "pan", x: px, y: py, v: view, lo: ylo, hi: yhi };
  };
  const onMove = (e: React.PointerEvent<SVGSVGElement>): void => {
    const r = e.currentTarget.getBoundingClientRect();
    const px = e.clientX - r.left;
    const py = e.clientY - r.top;
    setMouse({ x: px, y: py });
    const d = drag.current;
    if (!d) return;
    if (d.k === "pan") {
      const di = (-(px - d.x) / plotW) * (d.v.i1 - d.v.i0);
      const dy = py - d.y;
      const dp = (dy / plotH) * (d.hi - d.lo);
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
    } else {
      const k = Math.exp(-(px - d.x) / 200);
      const s = Math.min(Math.max(6, (d.v.i1 - d.v.i0) * k), n + 40);
      setView((v) => ({ ...v, i0: d.v.i1 - s, i1: d.v.i1 }));
    }
  };
  const onUp = (): void => {
    drag.current = null;
  };
  const reset = (): void => {
    setUser(null);
  };

  const bubble = (
    key: string,
    cx: number,
    p: number,
    text: string,
    buy: boolean,
    title: string,
  ): React.JSX.Element => {
    const w = 6.6 * text.length + 12;
    const col = buy ? "#16a34a" : "#dc2626";
    const by = buy ? y(p) + 8 : y(p) - 24; // buys hang below their fill price, sells sit above
    return (
      <g key={key}>
        <line x1={cx} x2={cx} y1={y(p)} y2={buy ? by : by + 16} stroke={col} />
        <circle cx={cx} cy={y(p)} r={2.5} fill={col} />
        <rect x={cx - w / 2} y={by} width={w} height={16} rx={8} fill={col} />
        <text
          x={cx}
          y={by + 12}
          fontSize={11}
          fill="#fff"
          textAnchor="middle"
          fontWeight={600}
        >
          {text}
        </text>
        <title>{title}</title>
      </g>
    );
  };
  const pill = (
    key: string,
    cx: number,
    p: number,
    text: string,
    col: string,
    title: string,
  ): React.JSX.Element => {
    const w = 6.2 * text.length + 10;
    return (
      <g key={key}>
        <rect x={cx + 3} y={y(p) - 8} width={w} height={16} rx={8} fill={col} />
        <text
          x={cx + 3 + w / 2}
          y={y(p) + 4}
          fontSize={10}
          fill="#fff"
          textAnchor="middle"
          fontWeight={600}
        >
          {text}
        </text>
        <title>{title}</title>
      </g>
    );
  };
  const ticks = 6;
  const step = Math.max(1, Math.round(span / Math.max(3, plotW / 70)));
  const inPlot =
    mouse !== null &&
    mouse.x >= PAD_L &&
    mouse.x <= PAD_L + plotW &&
    mouse.y >= PAD_T &&
    mouse.y <= PAD_T + plotH;
  const hi = inPlot ? Math.round(iAt(mouse.x)) : -1;
  const hc = hi >= 0 && hi < n ? candles[hi] : undefined;
  return (
    <div
      ref={ref}
      style={{ flex: "1 1 0", minHeight: 0, position: "relative" }}
    >
      <button
        type="button"
        className="btn"
        onClick={reset}
        title="Reset zoom and pan (or double-click the chart)"
        style={{
          position: "absolute",
          right: PAD_R + 4,
          top: 2,
          zIndex: 1,
          padding: "0 6px",
          fontSize: 12,
        }}
      >
        ↺
      </button>
      {hc ? (
        <div
          className="muted"
          style={{
            position: "absolute",
            left: PAD_L + 4,
            top: 0,
            fontSize: 11,
            zIndex: 1,
          }}
        >
          {hhmm(hc.t)} O {hc.o.toFixed(2)} H {hc.h.toFixed(2)} L{" "}
          {hc.l.toFixed(2)} C {hc.c.toFixed(2)}
          {hc.v !== null ? ` V ${String(hc.v)}` : ""}
        </div>
      ) : null}
      <svg
        ref={svgRef}
        width={W}
        height={H}
        role="img"
        aria-label="Option 5-minute chart"
        style={{
          touchAction: "none",
          cursor: "crosshair",
          userSelect: "none",
        }}
        onPointerDown={onDown}
        onPointerMove={onMove}
        onPointerUp={onUp}
        onPointerLeave={() => {
          setMouse(null);
        }}
        onDoubleClick={reset}
      >
        <defs>
          <clipPath id="opt-plot-clip">
            <rect x={PAD_L} y={PAD_T} width={plotW} height={plotH} />
          </clipPath>
        </defs>
        {Array.from({ length: ticks + 1 }, (_, i) => {
          const p = ylo + ((yhi - ylo) * i) / ticks;
          return (
            <g key={i}>
              <line
                x1={PAD_L}
                x2={PAD_L + plotW}
                y1={y(p)}
                y2={y(p)}
                stroke="currentColor"
                opacity={0.08}
              />
              <text
                x={PAD_L + plotW + 4}
                y={y(p) + 4}
                fontSize={10}
                fill="currentColor"
                opacity={0.6}
              >
                {p.toFixed(1)}
              </text>
            </g>
          );
        })}
        <g clipPath="url(#opt-plot-clip)">
          {candles.map((k, i) => {
            if (i < view.i0 - 1 || i > view.i1 + 1) return null;
            const cx = xOf(i);
            const col = k.c >= k.o ? "#16a34a" : "#dc2626";
            return (
              <g key={k.t}>
                <line x1={cx} x2={cx} y1={y(k.h)} y2={y(k.l)} stroke={col} />
                <rect
                  x={cx - Math.max(cw * 0.35, 0.5)}
                  width={Math.max(cw * 0.7, 1)}
                  y={y(Math.max(k.o, k.c))}
                  height={Math.max(Math.abs(y(k.o) - y(k.c)), 1)}
                  fill={col}
                />
              </g>
            );
          })}
          {trades.map((t, ti) => {
            const k = String(num(t));
            const xe = x(t.entry_ts);
            const exits =
              t.legs.length > 0
                ? t.legs.map((l) => ({ ts: l.ts, p: l.exit }))
                : [{ ts: t.exit_ts, p: t.exit }];
            return (
              <g key={ti}>
                {typeof t.stop === "number"
                  ? (() => {
                      // stepped stop line (owner 2026-12-14 11:39): the stop from the entry, stepping at each
                      // trailing move, to the last exit (or across while open); SL n / Trailing SL n tags
                      const xEnd =
                        exits.reduce<number | null>((a, e) => {
                          const xx = x(e.ts);
                          return xx === null ? a : Math.max(a ?? xx, xx);
                        }, null) ?? PAD_L + plotW;
                      const x0 = xe ?? PAD_L;
                      const pts: [number, number][] = [[x0, t.stop]];
                      let lvl = t.stop;
                      const tags: React.JSX.Element[] = [];
                      (t.stop_moves ?? []).forEach((m, mi) => {
                        const xm = x(m.ts);
                        if (xm === null || typeof m.stop !== "number") return;
                        pts.push([xm, lvl], [xm, m.stop]);
                        lvl = m.stop;
                        tags.push(
                          pill(
                            `tsl${String(mi)}`,
                            xm,
                            m.stop,
                            `Trailing SL ${k}${mi > 0 ? ` (${String(mi + 1)})` : ""} ${m.estimated ? "≈" : ""}${m.stop.toFixed(1)}`,
                            "#d97706",
                            `Trade ${k}: stop moved at ${hhmm(m.ts)}${typeof m.stop_fut === "number" ? ` to futures ${m.stop_fut.toFixed(1)}` : ""} · premium ${m.estimated ? "≈ " : ""}${rupee(m.stop)}${m.reason ? ` · ${m.reason.toLowerCase()}` : ""}`,
                          ),
                        );
                      });
                      pts.push([xEnd, lvl]);
                      return (
                        <>
                          <polyline
                            points={pts
                              .map(
                                ([px, pp]) => `${String(px)},${String(y(pp))}`,
                              )
                              .join(" ")}
                            fill="none"
                            stroke="#dc2626"
                            strokeDasharray="4 3"
                          />
                          {pill(
                            "sl0",
                            x0,
                            t.stop,
                            `SL ${k} ${t.stop.toFixed(1)}`,
                            "#991b1b",
                            `Trade ${k}: stop loss ${rupee(t.stop)} at entry${typeof t.stop_fut === "number" ? ` (futures ${t.stop_fut.toFixed(1)})` : ""}`,
                          )}
                          {tags}
                        </>
                      );
                    })()
                  : null}
                {typeof t.target === "number" ? (
                  <line
                    x1={xe ?? PAD_L}
                    x2={PAD_L + plotW}
                    y1={y(t.target)}
                    y2={y(t.target)}
                    stroke="#16a34a"
                    strokeDasharray="4 3"
                  />
                ) : null}
                {xe !== null && typeof t.entry === "number"
                  ? bubble(
                      "b",
                      xe,
                      t.entry,
                      `Entry ${k} ${t.entry.toFixed(1)}`,
                      true,
                      `Trade ${k}: BUY ${rupee(t.entry)} at ${hhmm(t.entry_ts)} (ask) · ${t.strategy ?? ""}`,
                    )
                  : null}
                {exits.map((e, ei) => {
                  const xx = x(e.ts);
                  return xx !== null && typeof e.p === "number"
                    ? bubble(
                        `s${String(ei)}`,
                        xx,
                        e.p,
                        `Exit ${k} ${e.p.toFixed(1)}`,
                        false,
                        `Trade ${k}: SELL ${rupee(e.p)} at ${hhmm(e.ts)} (bid)`,
                      )
                    : null;
                })}
              </g>
            );
          })}
        </g>
        {candles.map((k, i) =>
          i % step === 0 && i >= view.i0 && i <= view.i1 ? (
            <text
              key={`t${k.t}`}
              x={xOf(i)}
              y={H - 6}
              fontSize={10}
              fill="currentColor"
              opacity={0.6}
              textAnchor="middle"
            >
              {hhmm(k.t)}
            </text>
          ) : null,
        )}
        {inPlot ? (
          <g pointerEvents="none">
            <line
              x1={mouse.x}
              x2={mouse.x}
              y1={PAD_T}
              y2={PAD_T + plotH}
              stroke="currentColor"
              opacity={0.3}
              strokeDasharray="3 3"
            />
            <line
              x1={PAD_L}
              x2={PAD_L + plotW}
              y1={mouse.y}
              y2={mouse.y}
              stroke="currentColor"
              opacity={0.3}
              strokeDasharray="3 3"
            />
            <rect
              x={PAD_L + plotW + 1}
              y={mouse.y - 8}
              width={PAD_R - 2}
              height={16}
              fill="#334155"
              rx={3}
            />
            <text
              x={PAD_L + plotW + 4}
              y={mouse.y + 4}
              fontSize={10}
              fill="#fff"
            >
              {pAt(mouse.y).toFixed(2)}
            </text>
          </g>
        ) : null}
      </svg>
    </div>
  );
}

function TradeLines({
  c,
  num,
}: {
  c: Contract;
  num: (t: Trade) => number;
}): React.JSX.Element {
  return (
    <div
      className="muted"
      style={{
        fontSize: 12,
        maxHeight: 96,
        overflowY: "auto",
        flex: "0 0 auto",
      }}
    >
      {c.trades.map((t, i) => (
        <div key={i}>
          #{num(t)} {t.source} · {t.strategy ?? "—"} · BUY {rupee(t.entry)} at{" "}
          {hhmm(t.entry_ts)} (ask) · stop {rupee(t.stop)} · target{" "}
          {rupee(t.target)} · exit{" "}
          {t.legs.length > 1
            ? t.legs
                .map(
                  (l) =>
                    `${String(l.lots ?? "")}×${rupee(l.exit)} at ${hhmm(l.ts)}`,
                )
                .join(", ")
            : `${rupee(t.exit)} at ${hhmm(t.exit_ts)}`}{" "}
          (bid) · {t.status ?? "OPEN"}
          {typeof t.pnl === "number"
            ? ` · P&L ₹${Math.round(t.pnl).toLocaleString("en-IN")}`
            : ""}
        </div>
      ))}
      {c.trades.length === 0 && c.candidates?.length ? (
        <div>
          evaluated, not traded:{" "}
          {c.candidates
            .slice(0, 4)
            .map(
              (k) => `${hhmm(k.ts)} ${k.strategy ?? ""} (${k.verdict ?? ""})`,
            )
            .join(" · ")}
        </div>
      ) : null}
      <div>
        Fills are at the ask (buy) and bid (sell) — the price actually paid;
        candles plot the last traded price, so a fill can sit up to the spread
        away from a candle.
      </div>
    </div>
  );
}
