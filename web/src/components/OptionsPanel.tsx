import { useEffect, useMemo, useRef, useState } from "react";

// Owner 2026-12-14 02:28 / 03:25: under the futures chart, in a window of the same size, the options the trading
// system used that day (paper / live trades, replay / simulation trades, evaluated candidates); selecting one loads
// its 5-minute candles built from Fyers' own 1-minute candles (the same data Fyers' chart draws), with numbered
// BUY / SELL bubbles (B1 / S1, B2 / S2 … in the order the trades were taken) and the stop / target lines.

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
            <Chart candles={five} trades={cur.trades} num={num} />
          ) : (
            <div style={{ flex: "1 1 0" }} />
          )}
          {cur ? <TradeLines c={cur} num={num} /> : null}
        </div>
      </div>
    </div>
  );
}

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
  const W = size.w;
  const H = size.h;
  const geo = useMemo(() => {
    const prices: number[] = [];
    for (const k of candles) prices.push(k.h, k.l);
    for (const t of trades) {
      for (const p of [
        t.entry,
        t.stop,
        t.target,
        t.exit,
        ...t.legs.map((l) => l.exit),
      ])
        if (typeof p === "number") prices.push(p);
    }
    const lo = prices.length ? Math.min(...prices) : 0;
    const hi = prices.length ? Math.max(...prices) : 1;
    const pad = (hi - lo) * 0.08 || 1;
    return { lo: lo - pad, hi: hi + pad };
  }, [candles, trades]);
  const n = Math.max(candles.length, 1);
  const cw = (W - PAD_L - PAD_R) / n;
  const y = (p: number): number =>
    PAD_T + ((geo.hi - p) / (geo.hi - geo.lo)) * (H - PAD_T - PAD_B);
  const idx = new Map(candles.map((k, i) => [k.t.slice(0, 16), i]));
  const x = (iso: string | null | undefined): number | null => {
    const i = idx.get(bucket(iso));
    return i === undefined ? null : PAD_L + (i + 0.5) * cw;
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
  const ticks = 6;
  return (
    <div ref={ref} style={{ flex: "1 1 0", minHeight: 0 }}>
      <svg width={W} height={H} role="img" aria-label="Option 5-minute chart">
        {Array.from({ length: ticks + 1 }, (_, i) => {
          const p = geo.lo + ((geo.hi - geo.lo) * i) / ticks;
          return (
            <g key={i}>
              <line
                x1={PAD_L}
                x2={W - PAD_R}
                y1={y(p)}
                y2={y(p)}
                stroke="currentColor"
                opacity={0.08}
              />
              <text
                x={W - PAD_R + 4}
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
        {candles.map((k, i) => {
          const cx = PAD_L + (i + 0.5) * cw;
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
              {i % 6 === 0 ? (
                <text
                  x={cx}
                  y={H - 6}
                  fontSize={10}
                  fill="currentColor"
                  opacity={0.6}
                  textAnchor="middle"
                >
                  {hhmm(k.t)}
                </text>
              ) : null}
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
              {typeof t.stop === "number" ? (
                <line
                  x1={xe ?? PAD_L}
                  x2={W - PAD_R}
                  y1={y(t.stop)}
                  y2={y(t.stop)}
                  stroke="#dc2626"
                  strokeDasharray="4 3"
                />
              ) : null}
              {typeof t.target === "number" ? (
                <line
                  x1={xe ?? PAD_L}
                  x2={W - PAD_R}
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
                    `B${k} ${t.entry.toFixed(1)}`,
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
                      `S${k} ${e.p.toFixed(1)}`,
                      false,
                      `Trade ${k}: SELL ${rupee(e.p)} at ${hhmm(e.ts)} (bid)`,
                    )
                  : null;
              })}
            </g>
          );
        })}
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
