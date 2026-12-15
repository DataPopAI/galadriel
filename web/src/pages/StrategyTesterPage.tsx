import { Fragment, useEffect, useState } from "react";
import { num } from "../eod/useEod";

/**
 * Strategy tester (owner 2026-12-15 07:46): every strategy with its history test (edge lab, after costs), its live
 * per-strategy paper ledger, how often it was used, win / loss rate and a 0–10 meter saying whether to keep it.
 * The meter updates as trades close (refreshed every minute). Final review 2027-04-15 (agents/strategy_rating.py).
 */

interface Block {
  n: number;
  wins?: number;
  losses?: number;
  win_rate?: number | null;
  loss_rate?: number | null;
  avg?: number | null;
  net?: number | null;
  pf?: number | null;
}
interface Lab extends Block {
  ts: string;
  status: string;
  error: string | null;
  t?: number | null;
  dsr?: number | null;
  max_dd?: number | null;
  periods?: Record<string, Block> | null;
  by_year?: Record<string, number> | null;
  stability?: number | null;
  pbo?: number | null;
  avg_premium?: number | null;
  avg_hold_min?: number | null;
  method?: string | null;
  data_to?: string | null;
  filter?: {
    baseline: Block;
    allowed: Block;
    blocked: Block;
    improves: boolean | null;
  } | null;
}
interface Split {
  n: number;
  win_rate: number | null;
  avg: number | null;
}
interface Live extends Block {
  t?: number | null;
  max_dd?: number;
  max_losing_streak?: number;
  options_agreed?: Split;
  options_disagreed?: Split;
  with_gate?: Block;
}
interface Row {
  id: string;
  name: string;
  family: string;
  group: string;
  tier: string | null;
  kind: "ENTRY" | "FILTER" | "RULE";
  testable: string;
  lab: Lab | null;
  live: Live;
  open: { ts: string; side: string; entry_premium: number | null } | null;
  main_book: { n: number; wins?: number; net?: number | null };
  used: number;
  rating: number | null;
  history_score: number | null;
  live_score: number | null;
  live_weight: number;
  verdict: string;
  reasons: string[];
  history: {
    available: boolean;
    criteria?: Record<string, boolean | null>;
    passed?: boolean;
  };
}
interface HitBlock {
  calls: number;
  hit_rate: number | null;
  ic: number | null;
  agent_calls: number;
  agent_hit_rate: number | null;
}
interface Tester {
  today: string;
  evaluation_end: string;
  days_left: number;
  strategies: Row[];
  verdicts: Record<string, number>;
  options_view: {
    rows: number;
    sessions: number;
    h15: HitBlock;
    h30: HitBlock;
    streams?: Record<
      string,
      {
        kappa: number;
        hit_rate_15: number | null;
        calls: number;
        sessions: number;
      }
    >;
  };
  lab_last_run: string | null;
}

const VERDICT_TEXT: Record<string, string> = {
  KEEP: "Keep",
  PROMISING: "Promising",
  TESTING: "Testing",
  WATCH: "Watch",
  ELIMINATE: "Eliminate",
  PAPER_ONLY: "Paper only",
  NO_DATA: "No data yet",
  FILTER: "Filter",
  RULE: "Rule",
};
const GROUPS = ["Code plans", "Registry", "Book setups", "New candidates"];
const CRITERIA: Record<string, string> = {
  H1_sample: "≥ 100 trades, ≥ 20 per period",
  H2_every_period: "profitable in every period",
  H3_profit_factor: "profit factor ≥ 1.15",
  H4_deflated_sharpe: "luck-adjusted Sharpe > 0",
  H5_no_one_year: "no one year > 50 % of profit",
  H6_stability: "±20 % parameters still profitable",
  H7_overfitting: "overfitting probability ≤ 0.5",
};

const pct = (v: number | null | undefined): string =>
  v === null || v === undefined ? "—" : `${(v * 100).toFixed(0)}%`;
const rs = (v: number | null | undefined): string =>
  v === null || v === undefined ? "—" : `₹${num(v, 0)}`;

function Meter({
  rating,
  verdict,
}: {
  rating: number | null;
  verdict: string;
}): React.JSX.Element {
  const w = rating === null ? 0 : Math.max(0, Math.min(10, rating)) * 10;
  return (
    <div
      className={`st-meter v-${verdict.toLowerCase()}`}
      title="0–10: 5 = no evidence either way"
    >
      <div className="st-meter-bar">
        <span style={{ width: `${String(w)}%` }} />
        <i style={{ left: "50%" }} />
      </div>
      <b>{rating === null ? "—" : rating.toFixed(1)}</b>
      <em>{VERDICT_TEXT[verdict] ?? verdict}</em>
    </div>
  );
}

function Detail({ r }: { r: Row }): React.JSX.Element {
  const lab = r.lab;
  return (
    <div className="st-detail">
      <div>
        <h4>Why this verdict</h4>
        <ul>
          {r.reasons.length ? (
            r.reasons.map((x) => <li key={x}>{x}</li>)
          ) : (
            <li>No rule triggered yet.</li>
          )}
          <li>
            Meter = {Math.round((1 - r.live_weight) * 100)}% history (
            {r.history_score === null ? "none" : r.history_score.toFixed(1)}) +{" "}
            {Math.round(r.live_weight * 100)}% live (
            {r.live_score === null ? "none" : r.live_score.toFixed(1)})
          </li>
        </ul>
        {r.history.criteria ? (
          <>
            <h4>History criteria</h4>
            <ul className="st-crit">
              {Object.entries(r.history.criteria).map(([k, v]) => (
                <li key={k} className={v === null ? "na" : v ? "ok" : "bad"}>
                  {v === null ? "n/a" : v ? "✓" : "✗"} {CRITERIA[k] ?? k}
                </li>
              ))}
            </ul>
          </>
        ) : null}
      </div>
      <div>
        <h4>History test (after costs, per lot)</h4>
        {lab ? (
          lab.status === "ERROR" ? (
            <p className="muted">Last run failed: {lab.error}</p>
          ) : (
            <>
              <table className="tbl">
                <thead>
                  <tr>
                    <th>Period</th>
                    <th>Trades</th>
                    <th>Win</th>
                    <th>Avg</th>
                    <th>PF</th>
                  </tr>
                </thead>
                <tbody>
                  {Object.entries(lab.periods ?? {}).map(([p, b]) => (
                    <tr key={p}>
                      <td>{p}</td>
                      <td>{b.n}</td>
                      <td>{pct(b.win_rate)}</td>
                      <td>{rs(b.avg)}</td>
                      <td>{num(b.pf)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <p className="muted">
                t {num(lab.t)} · deflated Sharpe {num(lab.dsr, 3)} · stability{" "}
                {pct(lab.stability)} · PBO {num(lab.pbo)} · max drawdown{" "}
                {rs(lab.max_dd)} · avg premium {num(lab.avg_premium)} · avg hold{" "}
                {num(lab.avg_hold_min, 0)} min · data to {lab.data_to ?? "—"}
              </p>
              {lab.filter ? (
                <p>
                  Filter: allowed trades avg {rs(lab.filter.allowed.avg)} vs all{" "}
                  {rs(lab.filter.baseline.avg)} vs blocked{" "}
                  {rs(lab.filter.blocked.avg)} —{" "}
                  {lab.filter.improves
                    ? "improves results"
                    : "does not improve results"}
                </p>
              ) : null}
              {lab.method ? <p className="muted">{lab.method}</p> : null}
            </>
          )
        ) : (
          <p className="muted">
            {r.testable === "LIVE ONLY"
              ? "Needs order-book / order-flow / option-chain history that does not exist before Dec 2026 — judged on live trades only."
              : "Waiting for the first nightly run (16:00 IST)."}
          </p>
        )}
      </div>
      <div>
        <h4>Live paper ledger</h4>
        <p>
          {r.live.n} trades · net {rs(r.live.net)} · avg {rs(r.live.avg)} · t{" "}
          {num(r.live.t)} · max drawdown {rs(r.live.max_dd)} · longest losing
          streak {r.live.max_losing_streak ?? 0}
        </p>
        <p>
          Options agreed: {r.live.options_agreed?.n ?? 0} trades, win{" "}
          {pct(r.live.options_agreed?.win_rate)} · options against:{" "}
          {r.live.options_disagreed?.n ?? 0} trades, win{" "}
          {pct(r.live.options_disagreed?.win_rate)}
        </p>
        {r.live.with_gate && r.live.with_gate.n > 0 ? (
          <p>
            Taken through a system gate (that would have blocked it):{" "}
            {r.live.with_gate.n} trades, win {pct(r.live.with_gate.win_rate)},
            avg {rs(r.live.with_gate.avg)}
          </p>
        ) : null}
        <p>
          Main book: {r.main_book.n} trades{" "}
          {r.main_book.n ? `· net ${rs(r.main_book.net)}` : ""}
        </p>
        {r.open ? (
          <p>
            Open now: {r.open.side} since {r.open.ts.slice(11, 16)} at{" "}
            {num(r.open.entry_premium)}
          </p>
        ) : null}
      </div>
    </div>
  );
}

export function StrategyTesterPage(): React.JSX.Element {
  const [data, setData] = useState<Tester | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(null);

  useEffect(() => {
    let dead = false;
    const load = (): void => {
      void fetch("/api/strategy-tester", {
        credentials: "same-origin",
        cache: "no-store",
      })
        .then(async (r) => {
          const b = (await r.json()) as Tester & { error?: string };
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
    };
    load();
    const id = setInterval(load, 60_000);
    return () => {
      dead = true;
      clearInterval(id);
    };
  }, []);

  if (err) return <div className="card padded">Strategy tester: {err}</div>;
  if (!data) return <div className="card padded muted">Loading…</div>;
  const ov = data.options_view;
  return (
    <div className="st-page">
      <div className="st-head">
        <div className="card padded st-sum">
          <h3>Strategy tester</h3>
          <p>
            Paper trading until <b>{data.evaluation_end}</b> ({data.days_left}{" "}
            days left), then every strategy is kept or eliminated by the rules.
            History test last run:{" "}
            {data.lab_last_run?.slice(0, 16).replace("T", " ") ?? "not yet"}.
          </p>
          <div className="st-counts">
            {Object.entries(data.verdicts).map(([k, v]) => (
              <span key={k} className={`st-pill v-${k.toLowerCase()}`}>
                {VERDICT_TEXT[k] ?? k} {v}
              </span>
            ))}
          </div>
        </div>
        <div className="card padded st-sum">
          <h3>Options view as a direction call</h3>
          <p className="muted">
            Scored every minute against the futures move ({ov.sessions}{" "}
            sessions, {ov.rows} calls). 50% = no better than a coin.
          </p>
          <table className="tbl kv">
            <tbody>
              <tr>
                <td>Chain read, 15 min</td>
                <td>
                  {pct(ov.h15.hit_rate)} of {ov.h15.calls} · IC{" "}
                  {num(ov.h15.ic, 3)}
                </td>
              </tr>
              <tr>
                <td>Chain read, 30 min</td>
                <td>
                  {pct(ov.h30.hit_rate)} of {ov.h30.calls} · IC{" "}
                  {num(ov.h30.ic, 3)}
                </td>
              </tr>
              {Object.entries(ov.streams ?? {}).map(([k, v]) => (
                <tr key={k}>
                  <td>
                    {k === "chain"
                      ? "Full option chain (since open)"
                      : "Order flow"}
                    , 15 min
                  </td>
                  <td>
                    {pct(v.hit_rate_15)} of {v.calls} · trend-read weight{" "}
                    {num(v.kappa, 2)}
                  </td>
                </tr>
              ))}
              <tr>
                <td>Options agent, 15 / 30 min</td>
                <td>
                  {pct(ov.h15.agent_hit_rate)} / {pct(ov.h30.agent_hit_rate)} of{" "}
                  {ov.h15.agent_calls}
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
      {GROUPS.map((g) => {
        const rows = data.strategies.filter((r) => r.group === g);
        if (!rows.length) return null;
        return (
          <div key={g} className="card st-group">
            <h3>
              {g} <span className="muted">({rows.length})</span>
            </h3>
            <div className="table-wrap">
              <table className="tbl st-tbl">
                <thead>
                  <tr>
                    <th>Strategy</th>
                    <th>Tested on</th>
                    <th>History trades</th>
                    <th>History win</th>
                    <th>History PF</th>
                    <th>History avg/lot</th>
                    <th>Used live</th>
                    <th>Win rate</th>
                    <th>Loss rate</th>
                    <th>Live PF</th>
                    <th>Live net</th>
                    <th>Keep? (0–10)</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((r) => (
                    <Fragment key={r.id}>
                      <tr
                        className="row"
                        onClick={() => {
                          setOpen(open === r.id ? null : r.id);
                        }}
                      >
                        <td>
                          <span className="st-name">{r.name}</span>
                          <span className="muted st-id">
                            {r.id}
                            {r.kind !== "ENTRY"
                              ? ` · ${r.kind.toLowerCase()}`
                              : ""}
                            {r.open ? " · open now" : ""}
                          </span>
                        </td>
                        <td>{r.testable}</td>
                        <td>{r.lab?.n ?? "—"}</td>
                        <td>{pct(r.lab?.win_rate)}</td>
                        <td>{num(r.lab?.pf)}</td>
                        <td>{rs(r.lab?.avg)}</td>
                        <td>{r.used}</td>
                        <td>{pct(r.live.win_rate)}</td>
                        <td>{pct(r.live.loss_rate)}</td>
                        <td>{num(r.live.pf)}</td>
                        <td>{rs(r.live.net)}</td>
                        <td>
                          <Meter rating={r.rating} verdict={r.verdict} />
                        </td>
                      </tr>
                      {open === r.id ? (
                        <tr className="st-open">
                          <td colSpan={12}>
                            <Detail r={r} />
                          </td>
                        </tr>
                      ) : null}
                    </Fragment>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        );
      })}
      <div className="card padded st-rules">
        <h3>Elimination rules</h3>
        <ul>
          <li>
            <b>Early cut:</b> 30+ live trades, profit factor below 0.7 and
            losing money.
          </li>
          <li>
            <b>Statistical:</b> 60+ live trades and t-statistic of net profit
            per lot ≤ −1.0 (about 84% sure the edge is negative).
          </li>
          <li>
            <b>History fail:</b> loses money in 2 of the 3 history periods with
            profit factor below 0.9 over 100+ trades — unless 30+ live trades
            prove otherwise (t ≥ 1.5).
          </li>
          <li>
            <b>Final review {data.evaluation_end}:</b> keep only with 100+ live
            trades, profit factor ≥ 1.10, average net profit &gt; 0 and t ≥ 1.0.
            Fewer than 100 trades → paper only (never the main book) until it
            has the sample.
          </li>
          <li>
            <b>Watch (warning only):</b> 12 losses in a row, or the last 30
            trades with profit factor below 0.8 after a positive start.
          </li>
          <li>
            <b>Keep before the review:</b> 60+ live trades, profit factor ≥ 1.2
            and t ≥ 1.5.
          </li>
        </ul>
        <p className="muted">
          All figures are after brokerage, STT, exchange charges, GST, stamp
          duty and the bid-ask spread, per lot of 65. Click a strategy for its
          full record.
        </p>
      </div>
    </div>
  );
}
