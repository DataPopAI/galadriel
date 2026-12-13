import { useEffect, useMemo, useState } from "react";

// Owner 2026-12-14 02:28: below the futures chart, the options the trading system used today (paper / live
// trades, replay / simulation trades, evaluated candidates); selecting one loads its real 1-minute candles
// (Fyers history API — the same candles Fyers' chart draws) with entry / exit / stop / target markers.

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

const W = 760;
const H = 260;
const PAD_L = 8;
const PAD_R = 56;
const PAD_T = 10;
const PAD_B = 22;

function hhmm(iso: string | null | undefined): string {
  return iso ? iso.slice(11, 16) : "—";
}
function rupee(x: number | null | undefined): string {
  return typeof x === "number" ? `₹${x.toFixed(2)}` : "—";
}
function minuteKey(iso: string | null | undefined): string {
  return iso ? iso.slice(0, 16) : "";
}

export function OptionsPanel({
  date,
}: {
  date: string;
}): React.JSX.Element | null {
  const [list, setList] = useState<Contract[] | null>(null);
  const [sel, setSel] = useState<string | null>(null);
  const [body, setBody] = useState<CandleBody | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const today =
    new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" }) ===
    date;

  useEffect(() => {
    let alive = true;
    const load = async (): Promise<void> => {
      try {
        const r = await fetch(`/api/options/contracts?date=${date}`, {
          credentials: "same-origin",
        });
        if (!r.ok) throw new Error(`contracts ${String(r.status)}`);
        const j = (await r.json()) as { contracts: Contract[] };
        if (!alive) return;
        setList(j.contracts);
        setSel((s) => s ?? j.contracts[0]?.symbol ?? null);
      } catch (e) {
        if (alive) setErr(String(e));
      }
    };
    void load();
    const id = today ? window.setInterval(() => void load(), 30000) : undefined;
    return () => {
      alive = false;
      if (id !== undefined) window.clearInterval(id);
    };
  }, [date, today]);

  useEffect(() => {
    if (!sel) return;
    let alive = true;
    const load = async (): Promise<void> => {
      try {
        const r = await fetch(
          `/api/options/candles?symbol=${encodeURIComponent(sel)}&date=${date}`,
          { credentials: "same-origin" },
        );
        if (!r.ok) throw new Error(`candles ${String(r.status)}`);
        const j = (await r.json()) as CandleBody;
        if (alive) setBody(j);
      } catch (e) {
        if (alive) setErr(String(e));
      }
    };
    setBody(null);
    void load();
    const id = today ? window.setInterval(() => void load(), 30000) : undefined;
    return () => {
      alive = false;
      if (id !== undefined) window.clearInterval(id);
    };
  }, [sel, date, today]);

  const cur = list?.find((c) => c.symbol === sel) ?? null;

  if (list !== null && list.length === 0) {
    return (
      <div className="muted options-panel">
        <b>Options used</b> · none on {date} (no paper / live trade, replay or
        evaluated candidate)
      </div>
    );
  }

  return (
    <div className="options-panel">
      <div className="muted">
        <b>Options used by the trading system</b> · {date} ·{" "}
        {body?.source === "FYERS_HISTORY"
          ? "Fyers 1-minute candles (last traded price — as on Fyers)"
          : body?.source === "RECORDED_TICKS"
            ? `rebuilt from recorded quotes (Fyers returned no candles${body.fyers_error ? `: ${body.fyers_error}` : ""})`
            : "loading…"}
        {body?.stale ? " · cached" : ""}
        {err ? ` · ${err}` : ""}
      </div>
      <div
        style={{
          display: "flex",
          gap: 8,
          alignItems: "flex-start",
          flexWrap: "wrap",
        }}
      >
        <div
          style={{
            minWidth: 170,
            maxHeight: H,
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
                setSel(c.symbol);
              }}
              onKeyDown={(e) => {
                if (e.key === "Enter") setSel(c.symbol);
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
        <div style={{ flex: "1 1 520px", minWidth: 0, overflowX: "auto" }}>
          {body && cur ? (
            <Chart candles={body.candles} trades={cur.trades} />
          ) : null}
          {cur ? <TradeLines c={cur} /> : null}
        </div>
      </div>
    </div>
  );
}

function Chart({
  candles,
  trades,
}: {
  candles: Candle[];
  trades: Trade[];
}): React.JSX.Element {
  const geo = useMemo(() => {
    const prices: number[] = [];
    for (const k of candles) prices.push(k.h, k.l);
    for (const t of trades) {
      for (const x of [
        t.entry,
        t.stop,
        t.target,
        t.exit,
        ...t.legs.map((l) => l.exit),
      ])
        if (typeof x === "number") prices.push(x);
    }
    const lo = prices.length ? Math.min(...prices) : 0;
    const hi = prices.length ? Math.max(...prices) : 1;
    const pad = (hi - lo) * 0.06 || 1;
    return { lo: lo - pad, hi: hi + pad };
  }, [candles, trades]);
  const n = Math.max(candles.length, 1);
  const cw = (W - PAD_L - PAD_R) / n;
  const y = (p: number): number =>
    PAD_T + ((geo.hi - p) / (geo.hi - geo.lo)) * (H - PAD_T - PAD_B);
  const idx = new Map(candles.map((k, i) => [minuteKey(k.t), i]));
  const x = (iso: string | null | undefined): number | null => {
    const i = idx.get(minuteKey(iso));
    return i === undefined ? null : PAD_L + (i + 0.5) * cw;
  };
  const ticks = 5;
  return (
    <svg
      viewBox={`0 0 ${String(W)} ${String(H)}`}
      width="100%"
      role="img"
      aria-label="Option 1-minute chart"
    >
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
        const up = k.c >= k.o;
        const col = up ? "#16a34a" : "#dc2626";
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
            {i % 30 === 0 ? (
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
        const xe = x(t.entry_ts);
        const lines: React.JSX.Element[] = [];
        if (typeof t.stop === "number")
          lines.push(
            <line
              key="s"
              x1={xe ?? PAD_L}
              x2={W - PAD_R}
              y1={y(t.stop)}
              y2={y(t.stop)}
              stroke="#dc2626"
              strokeDasharray="4 3"
            />,
          );
        if (typeof t.target === "number")
          lines.push(
            <line
              key="t"
              x1={xe ?? PAD_L}
              x2={W - PAD_R}
              y1={y(t.target)}
              y2={y(t.target)}
              stroke="#16a34a"
              strokeDasharray="4 3"
            />,
          );
        const exits =
          t.legs.length > 0
            ? t.legs.map((l) => ({ ts: l.ts, p: l.exit }))
            : [{ ts: t.exit_ts, p: t.exit }];
        return (
          <g key={ti}>
            {lines}
            {xe !== null && typeof t.entry === "number" ? (
              <polygon
                points={`${String(xe)},${String(y(t.entry))} ${String(xe - 5)},${String(y(t.entry) + 9)} ${String(xe + 5)},${String(y(t.entry) + 9)}`}
                fill="#2563eb"
              >
                <title>{`BUY ${rupee(t.entry)} at ${hhmm(t.entry_ts)} (${t.strategy ?? ""})`}</title>
              </polygon>
            ) : null}
            {exits.map((e, ei) => {
              const xx = x(e.ts);
              return xx !== null && typeof e.p === "number" ? (
                <polygon
                  key={ei}
                  points={`${String(xx)},${String(y(e.p))} ${String(xx - 5)},${String(y(e.p) - 9)} ${String(xx + 5)},${String(y(e.p) - 9)}`}
                  fill="#f59e0b"
                >
                  <title>{`SELL ${rupee(e.p)} at ${hhmm(e.ts)}`}</title>
                </polygon>
              ) : null;
            })}
          </g>
        );
      })}
    </svg>
  );
}

function TradeLines({ c }: { c: Contract }): React.JSX.Element {
  return (
    <div className="muted" style={{ fontSize: 12 }}>
      {c.trades.map((t, i) => (
        <div key={i}>
          {t.source} · {t.strategy ?? "—"} · BUY {rupee(t.entry)} at{" "}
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
        Fills are at the ask (buy) and bid (sell) — the price actually paid; the
        candles plot the last traded price, so a fill can sit up to the spread
        away from the candle.
      </div>
    </div>
  );
}
