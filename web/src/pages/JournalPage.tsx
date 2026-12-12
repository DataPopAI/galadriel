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
  summary: Record<"LIVE" | "PAPER", Card>;
  goal: {
    month: string;
    label: string | null;
    target: number;
    realised: number;
    progress: number | null;
  } | null;
}

const FILTERS = [
  "from",
  "to",
  "strategy",
  "type",
  "trigger",
  "outcome",
  "session_type",
  "fill_model",
  "late_start",
] as const;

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
  // PAPER-only fund: open on ALL (a LIVE-first tab looked empty — owner 2026-12-12 09:51)
  const [tab, setTab] = useState<"LIVE" | "PAPER" | "ALL">("ALL");
  const [tick, setTick] = useState(0);
  useEffect(() => {
    const id = window.setInterval(() => {
      setTick((n) => n + 1);
    }, 15_000); // new fills appear without a reload
    return () => {
      window.clearInterval(id);
    };
  }, []);
  const [f, setF] = useState<Record<string, string>>({});
  const [data, setData] = useState<Journal | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  useEffect(() => {
    const qs = new URLSearchParams({
      mode: tab,
      ...Object.fromEntries(Object.entries(f).filter(([, v]) => v)),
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
  }, [tab, f, tick]);
  const g = data?.goal;
  return (
    <div className="card padded">
      <h2>Trading Journal</h2>
      <div className="tabs">
        {(["LIVE", "PAPER", "ALL"] as const).map((t) => (
          <button
            key={t}
            className={`tab ${tab === t ? "on" : ""}`}
            onClick={() => {
              setTab(t);
            }}
          >
            {t === "ALL" ? "All" : t === "LIVE" ? "Live" : "Paper"}
          </button>
        ))}
      </div>
      {tab === "LIVE" ? (
        <div className="goal-line">
          {g
            ? `Goal ${g.month}${g.label ? ` (${g.label})` : ""}: ${inr(g.realised)} realised of ${inr(g.target)} — ${g.progress === null ? "—" : `${(g.progress * 100).toFixed(0)}%`}`
            : "No monthly goal set (Risk & Settings → Owner actions)."}
        </div>
      ) : null}
      <div className="filters">
        {FILTERS.map((k) => (
          <label key={k}>
            {k.replace("_", " ")}
            <input
              type={k === "from" || k === "to" ? "date" : "text"}
              value={f[k] ?? ""}
              placeholder={
                k === "outcome"
                  ? "WIN|LOSS|OPEN"
                  : k === "type"
                    ? "CE|PE"
                    : k === "late_start"
                      ? "true|false"
                      : ""
              }
              onChange={(e) => {
                setF({ ...f, [k]: e.target.value });
              }}
            />
          </label>
        ))}
      </div>
      {err ? <div className="eod-banner warn">{err}</div> : null}
      <div className="sum-cards">
        {(tab === "ALL" ? (["LIVE", "PAPER"] as const) : [tab]).map((m) => (
          <SummaryCard key={m} mode={m} c={data?.summary[m]} />
        ))}
      </div>
      {tab === "ALL" ? (
        <p className="muted">
          PAPER and LIVE are shown side by side and never summed.
        </p>
      ) : null}
      {!data || data.trades.length === 0 ? (
        <p className="muted">
          No trades for this filter. Paper trades appear here once trading is
          STARTed in PAPER mode.
        </p>
      ) : (
        <table className="tbl journal">
          <thead>
            <tr>
              <th>Mode</th>
              <th>Date</th>
              <th>Strategy</th>
              <th>Option</th>
              <th>Lots</th>
              <th>Entry</th>
              <th>Exit</th>
              <th>Trigger</th>
              <th>Net</th>
              <th>R</th>
            </tr>
          </thead>
          <tbody>
            {data.trades.map((t) => {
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
                    <span className={`mode-badge ${t.mode.toLowerCase()}`}>
                      {t.mode}
                    </span>
                    {t.fill_model ? (
                      <span className="muted"> {t.fill_model}</span>
                    ) : null}
                  </td>
                  <td>
                    {t.session_date}
                    {t.late_start ? " ⏱" : ""}
                  </td>
                  <td>{t.strategy_id}</td>
                  <td>
                    {num(t.strike, 0)} {t.type}
                  </td>
                  <td>{t.lots}</td>
                  <td>
                    {t.entry_ts.slice(11, 16)} @ {num(t.entry_price)}
                  </td>
                  <td>
                    {t.exit_ts
                      ? `${t.exit_ts.slice(11, 16)} @ ${num(t.exit_price)}`
                      : "open"}
                  </td>
                  <td>{t.exit_trigger ?? "—"}</td>
                  <td className={(t.net_pnl ?? 0) >= 0 ? "up" : "down"}>
                    {inr(t.net_pnl)}
                  </td>
                  <td>
                    {t.r === null
                      ? "—"
                      : `${t.r >= 0 ? "+" : ""}${t.r.toFixed(2)}`}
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
                        Switch at entry: {t.switch_position ?? "—"} · Reason:{" "}
                        {t.entry_reason ?? "—"} · Scores:{" "}
                        {t.scores
                          ? Object.entries(t.scores)
                              .map(
                                ([a, b]) =>
                                  `${a} ${typeof b === "number" ? b.toFixed(2) : JSON.stringify(b)}`,
                              )
                              .join(" · ")
                          : "—"}
                      </div>
                    </td>
                  </tr>
                ) : null,
              ];
            })}
          </tbody>
        </table>
      )}
    </div>
  );
}
