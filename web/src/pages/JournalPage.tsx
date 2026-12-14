import { useEffect, useState } from "react";
import { num } from "../eod/useEod";

/**
 * UI_SPEC §3 (Memory §4.5A–4.5B): tabs Live · Paper · All (default Live); filters; per-mode summary cards,
 * never summed; trade rows with mode badges that expand into the event timeline with each one-line reason,
 * the ECS breakdown and the switch position at entry; the monthly goal line on the Live tab.
 */

interface Ev {
  seq: number;
  event: string;
  ts: string;
  price: number | null;
  lots: number | null;
  stop: number | null;
  description: string;
}
interface Trade {
  trade_id: string;
  mode: string;
  session_date: string;
  session_type: string;
  strategy_id: string;
  type: string;
  strike: number;
  lots: number;
  entry_ts: string;
  entry_price: number;
  exit_ts: string | null;
  exit_price: number | null;
  exit_trigger: string | null;
  net_pnl: number | null;
  r: number | null;
  fill_model: string | null;
  late_start: boolean;
  switch_position: string | null;
  entry_reason: string | null;
  scores: Record<string, unknown> | null;
  events: Ev[];
  expiry?: string | null;
  market_direction?: string | null; // the central decision's market bias at entry (decision_log)
  stop_initial?: number | null;
  stop_trailed?: number | null; // where the stop ended when it moved (trailing / protective)
  stop_moves?: number;
}
interface Tot {
  closed: number;
  net_pnl: number;
  wins: number;
  losses: number;
  open: number;
  since: string | null;
}
interface Card {
  trades: number;
  win_rate: number | null;
  expectancy_r: number | null;
  expectancy_r_ci95: [number, number] | null;
  net_pnl: number;
  max_drawdown: number;
  refusals: number;
}
interface Journal {
  trades: Trade[];
  totals?: Record<"LIVE" | "PAPER", { period: Tot; overall: Tot }>;
  summary: Record<"LIVE" | "PAPER", Card>;
  goal: {
    month: string;
    label: string | null;
    target: number;
    realised: number;
    progress: number | null;
  } | null;
}

const MONTHS = [
  "January",
  "February",
  "March",
  "April",
  "May",
  "June",
  "July",
  "August",
  "September",
  "October",
  "November",
  "December",
];

function inr(v: number | null): string {
  return v === null
    ? "—"
    : `${v < 0 ? "−" : ""}₹${Math.abs(v).toLocaleString("en-IN", { maximumFractionDigits: 0 })}`;
}

function SummaryCard({
  mode,
  c,
}: {
  mode: string;
  c: Card | undefined;
}): React.JSX.Element {
  return (
    <div className={`sum-card ${mode.toLowerCase()}`}>
      <div className={`mode-badge ${mode.toLowerCase()}`}>{mode}</div>
      {!c ? (
        "—"
      ) : (
        <table className="tbl kv">
          <tbody>
            <tr>
              <td>Closed trades</td>
              <td>{c.trades}</td>
            </tr>
            <tr>
              <td>Win rate</td>
              <td>
                {c.win_rate === null
                  ? "—"
                  : `${(c.win_rate * 100).toFixed(0)}%`}
              </td>
            </tr>
            <tr>
              <td>Expectancy</td>
              <td>
                {c.expectancy_r === null
                  ? "—"
                  : `${c.expectancy_r >= 0 ? "+" : ""}${c.expectancy_r.toFixed(2)}R`}
                {c.expectancy_r_ci95
                  ? ` (95%: ${c.expectancy_r_ci95[0].toFixed(2)} to ${c.expectancy_r_ci95[1].toFixed(2)})`
                  : ""}
              </td>
            </tr>
            <tr>
              <td>Net P&amp;L</td>
              <td className={c.net_pnl >= 0 ? "up" : "down"}>
                {inr(c.net_pnl)}
              </td>
            </tr>
            <tr>
              <td>Max drawdown</td>
              <td>{inr(c.max_drawdown)}</td>
            </tr>
            <tr>
              <td>Refusals</td>
              <td>{c.refusals}</td>
            </tr>
          </tbody>
        </table>
      )}
    </div>
  );
}

export function JournalPage(): React.JSX.Element {
  // owner 2026-12-14 10:13: only a month and a year filter; every trade (paper and live) of that month is shown
  const [nowIst] = useState(() => new Date(Date.now() + 330 * 60_000)); // IST, read once
  const [year, setYear] = useState(nowIst.getUTCFullYear());
  const [month, setMonth] = useState(nowIst.getUTCMonth() + 1); // 1-12
  const [tick, setTick] = useState(0);
  useEffect(() => {
    const id = window.setInterval(() => {
      setTick((n) => n + 1);
    }, 15_000); // new fills appear without a reload
    return () => {
      window.clearInterval(id);
    };
  }, []);
  const [data, setData] = useState<Journal | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  useEffect(() => {
    const mm = String(month).padStart(2, "0");
    const last = new Date(Date.UTC(year, month, 0)).getUTCDate();
    const qs = new URLSearchParams({
      mode: "ALL",
      from: `${String(year)}-${mm}-01`,
      to: `${String(year)}-${mm}-${String(last).padStart(2, "0")}`,
    });
    let dead = false;
    void fetch(`/api/journal?${qs.toString()}`, {
      credentials: "same-origin",
      cache: "no-store",
    })
      .then(async (r) => {
        const b = (await r.json()) as Journal & { error?: string };
        if (dead) return;
        if (!r.ok) setErr(b.error ?? `HTTP ${String(r.status)}`);
        else {
          setData(b);
          setErr(null);
        }
      })
      .catch((e: unknown) => {
        if (!dead) setErr(e instanceof Error ? e.message : "unavailable");
      });
    return () => {
      dead = true;
    };
  }, [year, month, tick]);
  const years = Array.from(
    { length: nowIst.getUTCFullYear() - 2025 + 1 },
    (_, i) => 2025 + i,
  );
  const g = data?.goal;
  return (
    <div className="card padded">
      <h2>Trading Journal</h2>
      <div className="goal-line">
        {g
          ? `Goal ${g.month}${g.label ? ` (${g.label})` : ""}: ${inr(g.realised)} realised of ${inr(g.target)} — ${g.progress === null ? "—" : `${(g.progress * 100).toFixed(0)}%`}`
          : "No monthly goal set (Risk & Settings → Owner actions)."}
      </div>
      <div className="filters">
        <label>
          Month
          <select
            value={month}
            onChange={(e) => {
              setMonth(Number(e.target.value));
            }}
          >
            {MONTHS.map((m, i) => (
              <option key={m} value={i + 1}>
                {m}
              </option>
            ))}
          </select>
        </label>
        <label>
          Year
          <select
            value={year}
            onChange={(e) => {
              setYear(Number(e.target.value));
            }}
          >
            {years.map((y) => (
              <option key={y} value={y}>
                {y}
              </option>
            ))}
          </select>
        </label>
      </div>
      {err ? <div className="eod-banner warn">{err}</div> : null}
      <div className="sum-cards">
        {(["LIVE", "PAPER"] as const).map((m) => (
          <SummaryCard key={m} mode={m} c={data?.summary[m]} />
        ))}
      </div>
      <p className="muted">
        PAPER and LIVE are shown side by side and never summed.
      </p>
      <TotalsCard data={data} label={`${MONTHS[month - 1] ?? ""} ${String(year)}`} />
      {!data || data.trades.length === 0 ? (
        <p className="muted">
          No paper or live trades in {MONTHS[month - 1]} {year}. A trade appears
          here once the agents fill it (simulated SIM trades on the chart are
          not trades).
        </p>
      ) : (
        byDay(data.trades).map(([day, ts]) => {
          const net = ts.reduce(
            (a, t) => a + (t.exit_ts ? (t.net_pnl ?? 0) : 0),
            0,
          );
          return (
            <div key={day} className="journal-day">
              <h3 className="journal-day-head">
                {dayLabel(day)} · {ts.length} trade{ts.length === 1 ? "" : "s"}{" "}
                · <span className={net >= 0 ? "up" : "down"}>{inr(net)}</span>
              </h3>
              <div style={{ overflowX: "auto" }}>
                <table className="tbl journal">
                  <thead>
                    <tr>
                      <th>Time (IST)</th>
                      <th>Mode</th>
                      <th>Option contract</th>
                      <th>Market direction</th>
                      <th>Buy</th>
                      <th>Entry ₹</th>
                      <th>Exit ₹</th>
                      <th>SL ₹</th>
                      <th>Trailing SL ₹</th>
                      <th>P&amp;L</th>
                    </tr>
                  </thead>
                  <tbody>
                    {ts.map((t) => {
                      const k = `${t.mode}-${t.trade_id}`;
                      return [
                        <tr
                          key={k}
                          className="row"
                          onClick={() => {
                            setOpen(open === k ? null : k);
                          }}
                        >
                          <td>
                            {t.session_date} {t.entry_ts.slice(11, 19)}
                            {t.exit_ts ? ` → ${t.exit_ts.slice(11, 19)}` : ""}
                          </td>
                          <td>
                            <span
                              className={`mode-badge ${t.mode.toLowerCase()}`}
                            >
                              {t.mode}
                            </span>
                          </td>
                          <td>{contractLabel(t)}</td>
                          <td>{t.market_direction ?? "—"}</td>
                          <td className={t.type === "CE" ? "up" : "down"}>
                            BUY {t.type}
                          </td>
                          <td>{num(t.entry_price)}</td>
                          <td>
                            {t.exit_ts ? num(t.exit_price) : "open"}
                            {t.exit_trigger ? (
                              <span className="muted"> {t.exit_trigger}</span>
                            ) : null}
                          </td>
                          <td>
                            {t.stop_initial === null ||
                            t.stop_initial === undefined
                              ? "—"
                              : num(t.stop_initial)}
                          </td>
                          <td>
                            {t.stop_trailed === null ||
                            t.stop_trailed === undefined
                              ? "not moved"
                              : `${num(t.stop_trailed)} (${String(t.stop_moves ?? 0)} move${t.stop_moves === 1 ? "" : "s"})`}
                          </td>
                          <td className={(t.net_pnl ?? 0) >= 0 ? "up" : "down"}>
                            {t.exit_ts ? inr(t.net_pnl) : "open"}
                          </td>
                        </tr>,
                        open === k ? (
                          <tr key={`${k}-x`} className="detail">
                            <td colSpan={10}>
                              <div className="timeline">
                                {t.events.map((e) => (
                                  <div key={e.seq}>
                                    <b>
                                      {e.ts.slice(11, 19)} {e.event}
                                    </b>{" "}
                                    — {e.description}
                                  </div>
                                ))}
                              </div>
                              <div className="muted">
                                {t.strategy_id} · {t.lots} lot
                                {t.lots === 1 ? "" : "s"} · R{" "}
                                {t.r === null
                                  ? "—"
                                  : `${t.r >= 0 ? "+" : ""}${t.r.toFixed(2)}`}{" "}
                                · Reason: {t.entry_reason ?? "—"}
                              </div>
                            </td>
                          </tr>
                        ) : null,
                      ];
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          );
        })
      )}
    </div>
  );
}

/** Trades grouped by session day, newest day first; within a day in entry order. */
function byDay(ts: readonly Trade[]): [string, Trade[]][] {
  const m = new Map<string, Trade[]>();
  for (const t of ts)
    m.set(t.session_date, [...(m.get(t.session_date) ?? []), t]);
  return [...m.entries()]
    .sort((a, b) => b[0].localeCompare(a[0]))
    .map(([d, xs]) => [
      d,
      [...xs].sort((a, b) => a.entry_ts.localeCompare(b.entry_ts)),
    ]);
}

function dayLabel(d: string): string {
  const x = new Date(`${d}T00:00:00Z`);
  return x.toLocaleDateString("en-IN", {
    weekday: "short",
    day: "numeric",
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  });
}

function contractLabel(t: Trade): string {
  const e = t.expiry ? new Date(`${t.expiry}T00:00:00Z`) : null;
  const ex = e
    ? e.toLocaleDateString("en-IN", {
        day: "numeric",
        month: "short",
        timeZone: "UTC",
      })
    : "";
  return `NIFTY ${ex} ${num(t.strike, 0)} ${t.type}`.replace("  ", " ");
}

/** Owner 2026-12-14 10:56: net P&L and won / lost counts, LIVE and PAPER apart (never summed), for the selected month
 * and overall since the first journalled trade (paper trading's start). */
function TotalsCard({
  data,
  label,
}: {
  data: Journal | null;
  label: string;
}): React.JSX.Element {
  const row = (
    m: "LIVE" | "PAPER",
    k: "period" | "overall",
  ): React.JSX.Element => {
    const t = data?.totals?.[m][k];
    return (
      <td>
        {t ? (
          <>
            <b className={t.net_pnl >= 0 ? "up" : "down"}>{inr(t.net_pnl)}</b>
            <span className="muted">
              {" "}
              · {t.wins} won / {t.losses} lost of {t.closed}
              {t.open ? ` · ${String(t.open)} open` : ""}
            </span>
          </>
        ) : (
          "—"
        )}
      </td>
    );
  };
  const since =
    data?.totals?.PAPER.overall.since ?? data?.totals?.LIVE.overall.since;
  return (
    <div className="card padded" style={{ margin: "8px 0" }}>
      <table className="tbl kv">
        <thead>
          <tr>
            <th />
            <th>{label}</th>
            <th>Overall{since ? ` (since ${since})` : ""}</th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <td>Paper</td>
            {row("PAPER", "period")}
            {row("PAPER", "overall")}
          </tr>
          <tr>
            <td>Live</td>
            {row("LIVE", "period")}
            {row("LIVE", "overall")}
          </tr>
        </tbody>
      </table>
    </div>
  );
}
