import { useEffect, useState } from "react";
import { TrendNowcastBlock, type TrendNowcastView } from "./TrendNowcastBlock";
import {
  EarlyTransitionBlock,
  type EarlyTransitionView,
} from "./EarlyTransitionBlock";
import type { Eod, KeyLevel } from "../eod/useEod";
import type { DataStatus } from "../types";
import { ModeSwitch } from "./ModeSwitch";

/**
 * The coordinated trading system (owner 2026-12-12): every step of the latest architecture on one page —
 * market bias and decision status, the three specialists' reports on one snapshot, memory, the Strategies
 * agent's setup, the central decision (stages), risk approval, execution, the position supervisor (index stop,
 * breakeven, T1 / T2, trail, or the straddle's two legs), the plans on the table (with the hedged straddle's
 * conditions), price × OI buildup, the 3 + 3 S/R zones, the permanent rules, and the whole-system replays of
 * the last recorded sessions. Polls /api/agents and /api/replays; reads the S/R zones from the live view.
 */

/** The fields this page reads, declared so they read as plain properties; anything else stays reachable. */
type Field =
  | "action"
  | "regime"
  | "strength"
  | "parts"
  | "er"
  | "t"
  | "above_vwap"
  | "entry_due"
  | "block"
  | "live_plans"
  | "dtme"
  | "components"
  | "events"
  | "warnings"
  | "band"
  | "breakout_mode"
  | "coverage"
  | "score"
  | "label"
  | "at_level"
  | "bias"
  | "blocked"
  | "breakeven"
  | "capital_split"
  | "class"
  | "condition"
  | "conditions"
  | "confidence"
  | "consensus_score"
  | "contradicting_agents"
  | "contradictory_evidence"
  | "data_quality"
  | "date"
  | "decision"
  | "direction"
  | "entry"
  | "entry_premium"
  | "evidence"
  | "exit_condition"
  | "exit_premium"
  | "flushed"
  | "indicators"
  | "invalidation_conditions"
  | "lean"
  | "legs"
  | "lots"
  | "ltp_change"
  | "mae_pts"
  | "mandatory_conditions"
  | "mark"
  | "market_snapshot_id"
  | "met"
  | "mfe_pts"
  | "neutral_agents"
  | "note"
  | "oi_change"
  | "oi_change_pct"
  | "options"
  | "orderbook"
  | "pnl"
  | "position"
  | "price_change"
  | "quality"
  | "reading"
  | "reason"
  | "reasoning"
  | "refused"
  | "relevance"
  | "reward_risk"
  | "setup_valid"
  | "side"
  | "source"
  | "state"
  | "status"
  | "stop_fut"
  | "stop_fut0"
  | "stop_premium"
  | "strategy"
  | "strike"
  | "structure"
  | "supporting_agents"
  | "t1_done"
  | "t1_fut"
  | "t2_fut"
  | "target_premium"
  | "text"
  | "thesis"
  | "top"
  | "trail_k"
  | "ts"
  | "type"
  | "units"
  | "unrealized"
  | "verdict";
type Obj = Partial<Record<Field, unknown>> & Record<string, unknown>;

interface Orch {
  market_bias: string;
  decision_status: string;
  reports: Partial<Record<"orderbook" | "options" | "indicators", Obj>>;
  strategies: Obj | null;
  memory: {
    status: string;
    items: number;
    database: boolean | null;
    curated?: Obj[] | null;
  };
  decision: Obj | null;
  risk: Obj | null;
  execution: Obj;
  position_management: Obj | null;
  plans?: Obj[];
  buildup?: { futures?: Obj | null; chain?: Obj | null } | null;
  recent_decisions?: Obj[];
  rules?: string[] | null;
  trend?: Obj | null;
  router?: Obj | null;
  regime?: Obj | null;
  direction?: Obj | null;
  selection?: Obj | null;
  trend_lifecycle?: Obj | null;
  market_state?: Obj | null;
  trade_quality?: Obj | null;
  day_context?: Obj | null;
  orb_review?: Obj | null;
  learning?: Obj | null;
  entry_gate?: Obj | null;
  supervisor_error: string | null;
  journal: Obj | null;
  cycles_today?: number;
}
interface AgentsView {
  configured?: boolean;
  spend?: {
    spent_day: number;
    spent_month: number;
    daily_budget: number;
    monthly_budget: number;
  };
  ts: string;
  armed: boolean;
  rung: string;
  capital: number;
  pnl_day: number;
  trades_entered?: number;
  max_trades_day?: number;
  orchestrator?: Orch;
}
interface Replay {
  day: string;
  session_type?: string;
  commit?: string;
  ran_at?: string;
  agents: {
    trades: number;
    wins: number;
    pnl_net: number;
    decisions: Record<string, number>;
    no_trade_reasons: Record<string, number>;
    list: Obj[];
  };
  code_sim: { opportunities?: number; wins?: number; pnl_net?: number };
  model_calls?: number;
  cost_usd?: number;
}

function s(x: unknown): string {
  if (x === null || x === undefined) return "—";
  if (typeof x === "number")
    return Number.isInteger(x) ? String(x) : x.toFixed(2);
  if (typeof x === "string") return x;
  if (typeof x === "boolean") return x ? "yes" : "no";
  return JSON.stringify(x);
}
function inr(v: unknown): string {
  return typeof v === "number"
    ? `₹${Math.round(v).toLocaleString("en-IN")}`
    : "—";
}
function cls(d: unknown): string {
  const t = typeof d === "string" ? d : "";
  return t === "LONG" ||
    t.startsWith("BULL") ||
    t === "APPROVE" ||
    t === "FILLED"
    ? "pos"
    : t === "SHORT" || t.startsWith("BEAR") || t === "REJECT"
      ? "neg"
      : "";
}
function list(x: unknown): string[] {
  return Array.isArray(x)
    ? x.map((v) => (typeof v === "string" ? v : JSON.stringify(v)))
    : [];
}

function usePoll(url: string, every: number): unknown {
  const [v, setV] = useState<unknown>(null);
  useEffect(() => {
    let alive = true;
    const load = async (): Promise<void> => {
      try {
        const r = await fetch(url, {
          cache: "no-store",
          credentials: "same-origin",
        });
        if (r.ok && alive) setV(await r.json());
      } catch {
        /* next poll */
      }
    };
    void load();
    const id = setInterval(() => void load(), every);
    return () => {
      alive = false;
      clearInterval(id);
    };
  }, [url, every]);
  return v;
}

function Card({
  title,
  children,
}: {
  title: string;
  children: React.ReactNode;
}): React.JSX.Element {
  return (
    <div className="card sys-card">
      <h3>{title}</h3>
      {children}
    </div>
  );
}

function Report({
  name,
  r,
  failed,
}: {
  name: string;
  r: Obj | undefined;
  failed: string | null;
}): React.JSX.Element {
  return (
    <Card title={name}>
      {failed ? (
        <div className="data-failed-msg">
          DATA UPDATE FAILED <span>· {failed}</span>
        </div>
      ) : null}
      {r ? (
        <>
          <div>
            <b className={cls(r.direction)}>{s(r.direction)}</b>{" "}
            {s(r.confidence)} · quality {s(r.data_quality)} ·{" "}
            <span className={r.status === "SUCCESS" ? "" : "neg"}>
              {s(r.status)}
            </span>
          </div>
          <div className="muted">snapshot {s(r.market_snapshot_id)}</div>
          {list(r.evidence).map((e, i) => (
            <div key={`e${String(i)}`}>• {e}</div>
          ))}
          {list(r.contradictory_evidence).map((e, i) => (
            <div key={`c${String(i)}`} className="neg">
              ✕ {e}
            </div>
          ))}
          {list(r.invalidation_conditions).map((e, i) => (
            <div key={`i${String(i)}`} className="muted">
              invalid if: {e}
            </div>
          ))}
        </>
      ) : (
        <div className="muted">
          no report yet (trading stopped or outside market hours)
        </div>
      )}
    </Card>
  );
}

/** The Dynamic Trade Management Engine's read: continuation score, its six components, warnings, events. */
function DtmeBlock({ d }: { d: Obj }): React.JSX.Element {
  const comps = (d.components ?? {}) as Record<string, Obj>;
  const evs = (Array.isArray(d.events) ? d.events : []) as Obj[];
  const score = typeof d.score === "number" ? d.score : null;
  const ee = (d["exit_engine"] ?? null) as Obj | null;
  const s5 = (d["structure5"] ?? {}) as Obj;
  return (
    <div className="sys-dtme">
      {ee ? (
        <div>
          5-min structure <b>{s(ee["structure_state"])}</b>
          {s5["pattern"] ? ` (${s(s5["pattern"])})` : ""} · exit level{" "}
          {s(s5["exit_level"])} · stage <b>{s(ee["stage"])}</b> · verdict{" "}
          <b>{s(ee.verdict)}</b> · confirmation {s(ee["confirmation"])} · 15-min{" "}
          {s(ee["ctx15"])} · gamma {s(ee["gamma"])}
        </div>
      ) : null}
      <div>
        Continuation{" "}
        <b
          className={
            score === null
              ? ""
              : score >= 25
                ? "pos"
                : score <= -25
                  ? "neg"
                  : ""
          }
        >
          {score === null ? "—" : `${score > 0 ? "+" : ""}${score.toFixed(0)}`}
        </b>{" "}
        {s(d.band)} · structure {s(d.structure)} · coverage {s(d.coverage)} (
        {s(d.quality)}){d.breakout_mode ? " · breakout continuation mode" : ""}
      </div>
      <div className="muted">
        {Object.entries(comps)
          .map(
            ([k, c]) =>
              `${k} ${c.score === null || c.score === undefined ? "missing" : s(c.score)} ${s(c.label)}`,
          )
          .join(" · ")}
      </div>
      {list(d.warnings).length > 0 ? (
        <div className="neg">warnings: {list(d.warnings).join(", ")}</div>
      ) : null}
      {evs.map((e, i) => (
        <div key={i} className="muted">
          {s(e.ts).slice(11, 19)} {s(e["event"])} {e.reason ? s(e.reason) : ""}
        </div>
      ))}
    </div>
  );
}

function Zones({ zones }: { zones: readonly KeyLevel[] }): React.JSX.Element {
  const sorted = [...zones].sort((a, b) => b.price - a.price);
  return (
    <table className="sys-table">
      <thead>
        <tr>
          <th>Zone</th>
          <th>Price</th>
          <th>Band</th>
          <th>Strength</th>
          <th>Score</th>
          <th>State</th>
          <th>Tests / held</th>
          <th>OI wall</th>
          <th>Last test</th>
          <th>Sources</th>
        </tr>
      </thead>
      <tbody>
        {sorted.map((z) => (
          <tr
            key={z.id ?? `${z.role}${String(z.rank)}`}
            className={z.role === "RESISTANCE" ? "neg" : "pos"}
          >
            <td>
              {z.label ??
                `${z.role === "RESISTANCE" ? "R" : "S"}${String(z.rank)}`}
            </td>
            <td>
              {z.price.toLocaleString("en-IN", { maximumFractionDigits: 0 })}
            </td>
            <td className="muted">
              {z.low.toFixed(0)}–{z.high.toFixed(0)}
            </td>
            <td>{z.strength ?? "—"}</td>
            <td>{z.score.toFixed(2)}</td>
            <td title={(z.events ?? []).join("\n")}>
              {z.state ?? z.confirmation?.state ?? "—"}
              {z.flips ? ` (flipped ${String(z.flips)}×)` : ""}
            </td>
            <td>
              {z.tests === undefined
                ? "—"
                : `${String(z.tests)} / ${String(z.holds ?? 0)}`}
            </td>
            <td>
              {z.wall
                ? `${z.wall.kind} ${String(z.wall.strike)} · ${z.wall.state}`
                : "—"}
            </td>
            <td className="muted">
              {z.confirmation && z.confirmation.events.length > 0
                ? z.confirmation.events.join("; ")
                : "—"}
            </td>
            <td className="muted">{z.sources.slice(0, 5).join(", ")}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** One poll of /api/agents shared by the dashboard's position card and the trading-system panel. */
export function useAgents(): { ag: AgentsView | null; stale: boolean } {
  const body = usePoll("/api/agents", 3000) as {
    agents: AgentsView | null;
    stale?: boolean;
  } | null;
  return { ag: body?.agents ?? null, stale: body?.stale ?? true };
}

/** Each desk's own input check (owner 2026-12-04), shown on its card whatever START / STOP says. */
function dataFailed(data: DataStatus | null, desk: string): string | null {
  const h = data?.desks[desk];
  if (!h || h.ok || data.phase !== "OPEN") return null;
  return h.reason || "input not updating";
}

/** The one position card (dashboard, right column): the supervisor's plan and the trade-management engine. */
export function PositionCard({
  ag,
}: {
  ag: AgentsView | null;
}): React.JSX.Element {
  const pm = ag?.orchestrator?.position_management;
  return (
    <div className="card position sys-card">
      <h3>Position · supervisor &amp; trade-management engine</h3>
      {pm ? (
        <>
          <div>
            <b>{s(pm.position)}</b> · thesis <b>{s(pm.thesis)}</b> · action{" "}
            <b>{s(pm.action)}</b> · exit condition <b>{s(pm.exit_condition)}</b>
          </div>
          <div className="muted">
            entry {s(pm.entry)} · mark {s(pm.mark)} ·{" "}
            <span
              className={cls((pm.unrealized as number) >= 0 ? "LONG" : "SHORT")}
            >
              {inr(pm.unrealized)}
            </span>{" "}
            · {s(pm.state)}
          </div>
          {pm.structure ? (
            <div>
              stop {s(pm.stop_premium)} · target {s(pm.target_premium)} ·
              breakeven {s(pm.breakeven)} · legs{" "}
              {(Array.isArray(pm.legs) ? (pm.legs as Obj[]) : [])
                .map((l) => `${s(l.side)} ${s(l.entry)}×${s(l.units)}`)
                .join(" + ")}{" "}
              · capital split {s(pm.capital_split)}
            </div>
          ) : (
            <div>
              index stop {s(pm.stop_fut)} (initial {s(pm.stop_fut0)})
              {pm.breakeven ? " · breakeven" : ""} · T1 {s(pm.t1_fut)}
              {pm.t1_done ? " ✓" : ""} · T2 {s(pm.t2_fut)}
              {pm.trail_k ? ` · trail ${s(pm.trail_k)}×ATR` : ""} · MAE{" "}
              {s(pm.mae_pts)} / MFE {s(pm.mfe_pts)} pts
            </div>
          )}
          {pm.dtme ? <DtmeBlock d={pm.dtme as Obj} /> : null}
        </>
      ) : (
        <div className="muted">flat</div>
      )}
    </div>
  );
}

export function TradingSystemPanel({
  eod,
  ag,
  stale,
  data,
}: {
  eod: Eod | null;
  ag: AgentsView | null;
  stale: boolean;
  data: DataStatus | null;
}): React.JSX.Element {
  const rp = (
    (usePoll("/api/replays", 60000) as { replays: Replay[] } | null)?.replays ??
    []
  ).filter((r) => r && r.agents && Array.isArray(r.agents.list)); // a non-summary file must never blank the page
  const o = ag?.orchestrator;
  const dec = o?.decision;
  const st = o?.strategies;
  const fb = o?.buildup?.futures;
  const cb = o?.buildup?.chain;
  return (
    <div className="sys sys-embedded">
      <div className="sys-head card">
        <b>Trading system</b> <ModeSwitch /> ·{" "}
        {ag && !ag.configured ? (
          <span className="neg">AI API key missing · </span>
        ) : null}
        {stale && ag ? <span className="neg">stale · </span> : null}
        {ag?.spend
          ? `AI $${ag.spend.spent_day.toFixed(2)}/${ag.spend.daily_budget.toFixed(0)} today, $${ag.spend.spent_month.toFixed(2)}/${ag.spend.monthly_budget.toFixed(0)} month · `
          : ""}
        Market bias{" "}
        <b className={cls(o?.market_bias)}>{o?.market_bias ?? "—"}</b> ·
        Decision status <b>{o?.decision_status ?? "—"}</b> · Trading{" "}
        <b>{ag ? (ag.armed ? "ARMED (START)" : "STOPPED") : "—"}</b> · trades{" "}
        {ag?.trades_entered ?? 0}/{ag?.max_trades_day ?? 6} · capital{" "}
        {inr(ag?.capital)} · day{" "}
        <span className={(ag?.pnl_day ?? 0) >= 0 ? "pos" : "neg"}>
          {inr(ag?.pnl_day)}
        </span>
        {o?.supervisor_error ? (
          <span className="neg"> · RECONCILE: {o.supervisor_error}</span>
        ) : null}
        {o?.trend ? (
          <div>
            Trend regime{" "}
            <b
              className={cls(
                String(o.trend.regime)
                  .replace("TREND_UP", "LONG")
                  .replace("TREND_DOWN", "SHORT"),
              )}
            >
              {s(o.trend.regime)}
            </b>{" "}
            score {s(o.trend.score)} ({s(o.trend.strength)}) · ER{" "}
            {s((o.trend.parts as Obj | undefined)?.er)} · t{" "}
            {s((o.trend.parts as Obj | undefined)?.t)} ·{" "}
            {s((o.trend.parts as Obj | undefined)?.above_vwap)} of bars above
            VWAP
            {o.entry_gate && !o.entry_gate.entry_due ? (
              <span className="muted">
                {" "}
                · no entry cycle:{" "}
                {s(
                  o.entry_gate.block ??
                    (o.entry_gate.live_plans
                      ? "waiting for a new plan"
                      : "no live plan"),
                )}
              </span>
            ) : null}
          </div>
        ) : null}
        {o?.router ? <RouterLine r={o.router} /> : null}
        {o?.market_state || o?.trend_lifecycle ? (
          <TrendDimensions t={(o.market_state ?? o.trend_lifecycle) as Obj} />
        ) : null}
        {o?.selection ? (
          <SelectionBlock
            sel={o.selection}
            reg={o.regime ?? null}
            dir={o.direction ?? null}
          />
        ) : null}
        {o?.trade_quality ? <TradeQuality q={o.trade_quality} /> : null}
        {o?.day_context ? <DayContext c={o.day_context} /> : null}
        {o?.orb_review ? <OrbReview r={o.orb_review} /> : null}
        {o?.learning ? <Learning l={o.learning} /> : null}
        <div className="muted">
          Data, charts and the code&apos;s analysis run whenever Fyers is signed
          in; START arms trading, STOP halts it and closes every open position
          for the day.
        </div>
      </div>
      <div className="sys-grid">
        <Report
          name="Orderbook agent"
          r={o?.reports.orderbook}
          failed={dataFailed(data, "orderbook")}
        />
        <Report
          name="Options agent"
          r={o?.reports.options}
          failed={dataFailed(data, "options")}
        />
        <Report
          name="Indicators agent"
          r={o?.reports.indicators}
          failed={dataFailed(data, "indicators")}
        />
        <Card title="Memory agent (context, no vote)">
          <div>
            <b>{o?.memory.status ?? "—"}</b> · {o?.memory.items ?? 0} items ·
            database{" "}
            {o?.memory.database === null || o?.memory.database === undefined
              ? "—"
              : o.memory.database
                ? "ok"
                : "unreachable"}
          </div>
          {(o?.memory.curated ?? []).map((c, i) => (
            <div key={i}>
              • {s(c.text)}{" "}
              <span className="muted">
                ({s(c.source)}, {s(c.date)}, {s(c.relevance)})
              </span>
            </div>
          ))}
        </Card>
        <Card title="Strategies agent (setup)">
          {st ? (
            <>
              <div>
                <b className={st.setup_valid ? "pos" : ""}>
                  {st.setup_valid ? "SETUP VALID" : "NO SETUP"}
                </b>{" "}
                {s(st.strategy)} · {s(st.direction)} · confidence{" "}
                {s(st.confidence)} · quality {s(st.quality)}
              </div>
              <div>{s(st.thesis)}</div>
              {(Array.isArray(st.mandatory_conditions)
                ? (st.mandatory_conditions as Obj[])
                : []
              ).map((c, i) => (
                <div key={i} className={c.met ? "pos" : "neg"}>
                  {c.met ? "✓" : "✕"} {s(c.condition)}
                </div>
              ))}
              {list(st.contradictory_evidence).map((e, i) => (
                <div key={`x${String(i)}`} className="neg">
                  ✕ {e}
                </div>
              ))}
            </>
          ) : (
            <div className="muted">no setup evaluated yet</div>
          )}
        </Card>
        <Card title="Central decision engine">
          {dec ? (
            <>
              <div>
                <b className={cls(dec.decision)}>{s(dec.decision)}</b>{" "}
                {s(dec.strategy)} · consensus {s(dec.consensus_score)} ·{" "}
                {s(dec.ts).slice(11, 19)}
              </div>
              <div className="muted">
                supporting {list(dec.supporting_agents).join(", ") || "—"} ·
                against {list(dec.contradicting_agents).join(", ") || "—"} ·
                neutral {list(dec.neutral_agents).join(", ") || "—"}
              </div>
              {list(dec.reasoning).map((r, i) => (
                <div key={i}>{r}</div>
              ))}
            </>
          ) : (
            <div className="muted">no decision yet</div>
          )}
        </Card>
        <Card title="Risk approval → Execution">
          <div>
            Risk{" "}
            <b className={cls(o?.risk?.verdict)}>
              {s(o?.risk?.verdict ?? "PENDING")}
            </b>{" "}
            {s(o?.risk?.reason)}
            {o?.risk?.lots ? ` · ${s(o.risk.lots)} lots` : ""}
          </div>
          <div>
            Execution{" "}
            <b className={cls(o?.execution.status)}>
              {s(o?.execution.status ?? "IDLE")}
            </b>{" "}
            {o?.execution.reason ? s(o.execution.reason) : ""}
          </div>
          <div className="muted">
            journal → Supabase: {s(o?.journal?.flushed)} rows
            {o?.journal?.refused ? `, ${s(o.journal.refused)} refused` : ""}
          </div>
        </Card>
      </div>
      <div className="card sys-card">
        <h3>Plans on the table (code) — incl. the hedged straddle</h3>
        <table className="sys-table">
          <thead>
            <tr>
              <th>Strategy</th>
              <th>Side</th>
              <th>Strike</th>
              <th>Premium</th>
              <th>R:R</th>
              <th>At / catalyst</th>
              <th>Blocked by</th>
            </tr>
          </thead>
          <tbody>
            {(o?.plans ?? []).map((p, i) => (
              <tr key={i}>
                <td>{s(p.strategy)}</td>
                <td>{s(p.side)}</td>
                <td>{s(p.strike)}</td>
                <td>{s(p.entry_premium)}</td>
                <td>{s(p.reward_risk)}</td>
                <td>{s(p.at_level)}</td>
                <td className={p.blocked ? "neg" : "pos"}>
                  {p.blocked ? s(p.blocked) : "—"}
                  {p.conditions ? (
                    <span className="muted">
                      {" "}
                      ·{" "}
                      {Object.entries(p.conditions as Obj)
                        .map(([k, v]) => `${k} ${v ? "✓" : "✕"}`)
                        .join(" ")}
                    </span>
                  ) : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="sys-grid">
        <Card title="Price × OI buildup (inferred)">
          <div>
            Futures:{" "}
            {fb && fb.status !== "NO_OI"
              ? ["15m", "60m", "day"]
                  .map((k) => {
                    const w = fb[k] as Obj | undefined;
                    return w
                      ? `${k} ${s(w.class)} (${s(w.price_change)} pts, OI ${s(w.oi_change_pct)} %)`
                      : "";
                  })
                  .filter(Boolean)
                  .join(" · ")
              : s(fb?.note ?? "no futures OI yet")}
          </div>
          <div>
            Option chain: <b className={cls(cb?.bias)}>{s(cb?.bias)}</b> lean{" "}
            {s(cb?.lean)}
          </div>
          {(Array.isArray(cb?.top) ? (cb.top as Obj[]) : []).map((l, i) => (
            <div key={i} className="muted">
              {s(l.strike)} {s(l.type)}: {s(l.reading)} (ΔOI {s(l.oi_change)},
              LTP {s(l.ltp_change)})
            </div>
          ))}
        </Card>
        <Card title="Recent decisions">
          {(o?.recent_decisions ?? []).length === 0 ? (
            <div className="muted">none yet today</div>
          ) : null}
          {[...(o?.recent_decisions ?? [])].reverse().map((d, i) => (
            <div key={i}>
              {s(d.ts).slice(11, 19)}{" "}
              <b className={cls(d.decision)}>{s(d.decision)}</b> {s(d.strategy)}{" "}
              · consensus {s(d.consensus_score)}
            </div>
          ))}
        </Card>
        <Card title="Permanent trading rules">
          {(o?.rules ?? []).map((r, i) => (
            <div key={i}>• {r}</div>
          ))}
        </Card>
      </div>
      <div className="card sys-card">
        <h3>
          Support & resistance — session level map (the 3 strongest a side near
          price; prices frozen, roles flip only on acceptance)
        </h3>
        {eod?.sr_zones && eod.sr_zones.length > 0 ? (
          <Zones zones={eod.sr_zones} />
        ) : (
          <div className="muted">no zones yet</div>
        )}
        {eod?.level_map ? (
          <div className="muted">
            {String(eod.level_map.levels)} live levels
            {eod.level_map.retired
              ? `, ${String(eod.level_map.retired)} retired`
              : ""}
            {eod.level_map.walls.map(
              (w) =>
                ` · ${w.kind === "CE" ? "call" : "put"} wall ${String(w.strike)} (fut ${w.futures_price.toFixed(0)}) ${w.state} since ${w.since}${w.from ? `, migrated from ${String(w.from)}` : ""}`,
            )}
          </div>
        ) : null}
      </div>
      <div className="card sys-card">
        <h3>
          Whole-system replays of the last recorded sessions (latest
          architecture, real models, PAPER)
        </h3>
        <table className="sys-table">
          <thead>
            <tr>
              <th>Session</th>
              <th>Agents: trades / won</th>
              <th>Agents net</th>
              <th>Decisions</th>
              <th>Top NO_TRADE reasons</th>
              <th>Code-only SIM</th>
              <th>Model calls / cost</th>
            </tr>
          </thead>
          <tbody>
            {rp.map((r) => (
              <tr key={r.day}>
                <td>
                  {r.day} {r.session_type === "EXPIRY" ? "(expiry)" : ""}
                  <div className="muted">
                    {r.commit} · {s(r.ran_at).slice(0, 16)}
                  </div>
                </td>
                <td>
                  {r.agents.trades} / {r.agents.wins}
                  {r.agents.list.map((t, i) => (
                    <div key={i} className="muted">
                      {s(t.ts).slice(11, 16)} {s(t.strategy)} {s(t.side)}{" "}
                      {s(t.strike)} ×{s(t.lots)} {s(t.entry_premium)}→
                      {s(t.exit_premium)} {s(t.status)} {inr(t.pnl)}
                    </div>
                  ))}
                </td>
                <td className={r.agents.pnl_net >= 0 ? "pos" : "neg"}>
                  {inr(r.agents.pnl_net)}
                </td>
                <td>
                  {Object.entries(r.agents.decisions)
                    .map(([k, v]) => `${k} ${String(v)}`)
                    .join(" · ")}
                </td>
                <td className="muted">
                  {Object.entries(r.agents.no_trade_reasons)
                    .slice(0, 4)
                    .map(([k, v]) => `${k} (${String(v)})`)
                    .join(" | ")}
                </td>
                <td>
                  {s(r.code_sim.opportunities)} trades, {s(r.code_sim.wins)}{" "}
                  won, {inr(r.code_sim.pnl_net)}
                </td>
                <td>
                  {s(r.model_calls)} / ${s(r.cost_usd)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {rp.length === 0 ? <div className="muted">no replays yet</div> : null}
      </div>
    </div>
  );
}

/** Day-type router, 5-minute direction and the confirmed ORB (agents/daytype.py, agents/orb.py). */
interface RouterCheck {
  check: string;
  desk?: string;
  value?: unknown;
  ok: boolean;
  on?: boolean;
}
interface RouterView {
  day_type?: {
    type?: string;
    prior?: string;
    or_low?: number;
    or_high?: number;
    er5?: number;
  };
  dir5?: { dir?: number };
  ctx_error?: string | null;
  orb?: {
    side?: string;
    bar_t?: string;
    blocked?: string | null;
    orb?: { checks?: RouterCheck[] };
    desk_checks?: RouterCheck[];
  } | null;
}

function RouterLine({ r }: { r: Obj }) {
  const v = r as unknown as RouterView;
  const dt = v.day_type ?? {};
  const dir = v.dir5?.dir ?? 0;
  const orb = v.orb ?? null;
  const checks: RouterCheck[] = [
    ...(orb?.orb?.checks ?? []).filter((c) => c.on),
    ...(orb?.desk_checks ?? []),
  ];
  const t = dt.type ?? "—";
  return (
    <div>
      Day type{" "}
      <b
        className={cls(
          t.replace("TREND_UP", "LONG").replace("TREND_DOWN", "SHORT"),
        )}
      >
        {t}
      </b>
      {dt.prior === "WIDE_OPEN" ? (
        <span className="neg"> (wide open)</span>
      ) : null}{" "}
      · opening range {s(dt.or_low)}–{s(dt.or_high)} · ER₅ {s(dt.er5)} · 5-min
      direction{" "}
      <b className={dir > 0 ? "pos" : dir < 0 ? "neg" : ""}>
        {dir > 0 ? "UP" : dir < 0 ? "DOWN" : "NONE"}
      </b>
      {v.ctx_error ? (
        <span className="neg"> · context: {v.ctx_error}</span>
      ) : null}
      {orb ? (
        <div>
          ORB {s(orb.side)} at {s(orb.bar_t)}:{" "}
          {orb.blocked ? (
            <span className={orb.blocked === "SHADOW_MODE" ? "muted" : "neg"}>
              {orb.blocked}
            </span>
          ) : (
            <b className="pos">LIVE</b>
          )}
          <div className="muted">
            {checks.map((c, i) => (
              <span key={i} className={c.ok ? "pos" : "neg"}>
                {c.ok ? "✓" : "✗"} {c.desk ? `${c.desk}: ` : ""}
                {c.check}
                {c.value !== undefined && c.value !== null
                  ? ` ${JSON.stringify(c.value)}`
                  : ""}
                {i < checks.length - 1 ? " · " : ""}
              </span>
            ))}
          </div>
        </div>
      ) : (
        <span className="muted"> · ORB: no breakout close yet</span>
      )}
    </div>
  );
}

/** Strategy selection monitor (owner 2026-12-12 16:56: "a live strategy dashboard so you can understand exactly why
 * a particular strategy was selected or rejected"): the detected regime and its probability, the market direction,
 * every strategy of this cycle with its score and status (Selected / Supporting / Eligible / Ineligible + reason),
 * the components behind each score, and the final decision with its risk fraction. Shadow mode: what the engine
 * would choose; the central decision and risk approval are unchanged. */
interface LeaderRow {
  strategy: string;
  side: string;
  score: number | null;
  status: "SELECTED" | "SUPPORTING" | "ELIGIBLE" | "INELIGIBLE";
  coverage?: number;
  soft?: string[];
  missing?: string[];
  reason?: string;
  components?: Record<string, number | null>;
}
interface SelView {
  mode?: string;
  result?: string;
  no_trade_reason?: string | null;
  selected?: {
    strategy: string;
    direction: string;
    score: number;
    supporting?: string[];
    reward_risk?: number | null;
    invalidation?: number | null;
    holding_horizon_min?: number | null;
  } | null;
  leaderboard?: LeaderRow[];
  allocation?: { risk_fraction: number; max_open_positions: number } | null;
  alternatives?: {
    strategy: string;
    side: string;
    final: number;
    status: string;
  }[];
}
interface RegView {
  regime?: string;
  held_regime?: string;
  mixed?: boolean;
  confidence?: number;
  probabilities?: Record<string, number>;
  volatility_state?: string;
  trend_strength?: number | null;
  data_quality?: string;
}
interface DirView {
  score?: number | null;
  direction?: string;
  groups?: Record<string, { weight: number; value: number | null }>;
  missing?: string[];
}
const REGIME_NAME: Record<string, string> = {
  STRONG_BULL: "Strong bullish trend",
  STRONG_BEAR: "Strong bearish trend",
  RANGE: "Sideways / ranging",
  VOL_EXPANSION: "Volatility expansion",
  COMPRESSION: "Low-volatility compression",
  TRANSITION: "Transition / uncertain",
};
const COMP_NAME: Record<string, string> = {
  compat: "regime fit",
  signal: "signal",
  performance: "performance",
  orderflow: "order flow",
  profit: "net edge",
  quality: "data",
};

function SelectionBlock({
  sel,
  reg,
  dir,
}: {
  sel: Obj;
  reg: Obj | null;
  dir: Obj | null;
}) {
  const v = sel as unknown as SelView;
  const r = (reg ?? {}) as unknown as RegView;
  const d = (dir ?? {}) as unknown as DirView;
  const probs = Object.entries(r.probabilities ?? {}).sort(
    (a, b) => b[1] - a[1],
  );
  const top = r.regime ?? "—";
  const pTop = r.probabilities?.[r.held_regime ?? top] ?? r.confidence ?? null;
  const rows = v.leaderboard ?? [];
  const dirCls =
    d.direction === "UP" ? "pos" : d.direction === "DOWN" ? "neg" : "";
  const sel1 = v.result === "SELECTED" ? v.selected : null;
  return (
    <div className="selmon">
      <div className="selmon-head">
        <div>
          <div className="muted small">DETECTED MARKET REGIME</div>
          <div className="selmon-regime">
            {REGIME_NAME[top] ?? top}
            {r.mixed ? <span className="muted small"> (mixed)</span> : null}
          </div>
          <div className="selmon-prob">
            {pTop === null ? "—" : `${String(Math.round(100 * pTop))}%`}
            <span className="muted small"> regime probability</span>
          </div>
        </div>
        <span className="badge">{v.mode ?? "SHADOW"}</span>
      </div>
      <div className="muted small">
        {probs
          .map(
            ([k, p]) =>
              `${REGIME_NAME[k] ?? k} ${String(Math.round(100 * p))}%`,
          )
          .join(" · ")}{" "}
        · volatility {r.volatility_state ?? "—"} · trend {s(r.trend_strength)} ·
        data {r.data_quality ?? "—"}
      </div>
      <div>
        Market direction <b className={dirCls}>{d.direction ?? "—"}</b> (score{" "}
        {s(d.score)}) ·{" "}
        {Object.entries(d.groups ?? {})
          .map(([g, x]) => `${g.replace("_", "-")} ${s(x.value)}`)
          .join(" · ")}
        {d.missing?.length ? (
          <span className="muted small">
            {" "}
            · not available: {d.missing.join(", ")}
          </span>
        ) : null}
      </div>
      <table className="selmon-table">
        <thead>
          <tr>
            <th>Strategy</th>
            <th>Side</th>
            <th className="num">Score</th>
            <th>Status</th>
            <th>Why</th>
          </tr>
        </thead>
        <tbody>
          {rows.length === 0 ? (
            <tr>
              <td colSpan={5} className="muted">
                No strategy has fired this cycle.
              </td>
            </tr>
          ) : (
            rows.map((x, i) => (
              <tr key={`${x.strategy}-${x.side}-${String(i)}`}>
                <td>{x.strategy}</td>
                <td>{x.side}</td>
                <td className="num">
                  {x.score ?? "—"}
                  {x.score !== null ? (
                    <div className="selmon-bar">
                      <span
                        className={x.status === "SELECTED" ? "sel" : ""}
                        style={{
                          width: `${String(Math.max(0, Math.min(100, x.score)))}%`,
                        }}
                      />
                    </div>
                  ) : null}
                </td>
                <td>
                  <span className={`badge st-${x.status.toLowerCase()}`}>
                    {x.status.toLowerCase()}
                  </span>
                </td>
                <td className="muted small">
                  {x.status === "INELIGIBLE"
                    ? x.reason
                    : Object.entries(x.components ?? {})
                        .map(
                          ([k, c]) =>
                            `${COMP_NAME[k] ?? k} ${c === null ? "n/a" : String(Math.round(c))}`,
                        )
                        .join(" · ") +
                      (x.soft?.length
                        ? ` · soft disagreement: ${x.soft.join(", ")}`
                        : "") +
                      (x.coverage !== undefined
                        ? ` · coverage ${String(x.coverage)}`
                        : "")}
                </td>
              </tr>
            ))
          )}
        </tbody>
      </table>
      <div className="selmon-final">
        <span className="muted small">FINAL (engine)</span>{" "}
        {sel1 ? (
          <>
            <span
              className={`badge ${sel1.direction === "LONG" ? "st-selected" : "st-short"}`}
            >
              {sel1.direction}
            </span>{" "}
            <b>{sel1.strategy}</b> · score {sel1.score}
            {v.allocation
              ? ` · risk fraction ${String(v.allocation.risk_fraction)}`
              : ""}
            {sel1.reward_risk ? ` · R:R ${String(sel1.reward_risk)}` : ""}
            {sel1.invalidation
              ? ` · invalidation ${String(sel1.invalidation)}`
              : ""}
            {sel1.supporting?.length
              ? ` · supported by ${sel1.supporting.join(", ")}`
              : ""}
            <div className="muted small">
              Risk approval still required before execution
              {v.alternatives?.length
                ? ` · queued (one open position): ${v.alternatives.map((a) => `${a.strategy} ${a.side}`).join(", ")}`
                : ""}
              .
            </div>
          </>
        ) : (
          <>
            <span className="badge">NO TRADE</span>{" "}
            <span className="muted">{v.no_trade_reason ?? "—"}</span>
          </>
        )}
      </div>
    </div>
  );
}

/** The day's trend in three independent dimensions (5-/15-minute structure) and the immediate 1-minute pressure,
 * shown apart so a fast counter-move reads as a pullback, not a new trend (agents/trend_lifecycle.py). */
interface LifeView {
  day?: {
    direction?: string;
    strength?: string;
    health?: string;
    score?: number | null;
    er5?: number;
    coverage?: number;
    confirmed?: boolean;
    unconfirmed_lean?: string | false | null;
    conflicts?: string[];
    price_only_health?: string;
    levels?: {
      last_5m_swing_low?: number | null;
      last_5m_swing_high?: number | null;
    };
  };
  immediate?: {
    pressure?: string;
    score?: number | null;
    relation_to_day?: string;
  };
  summary?: string;
  fusion?: {
    n_eff?: number;
    agreement?: number | null;
    contributions?: {
      family: string;
      value: number;
      weight: number;
      contribution: number;
    }[];
  };
  uncertainty?: { value?: number };
  explanation?: string[];
  excluded?: { desk: string; item: string; why: string }[];
}
const STRENGTHS = ["VERY_STRONG", "STRONG", "MODERATE", "WEAK", "NONE"];
const HEALTHS = [
  "ACCELERATING",
  "CONTINUING",
  "SLOWING",
  "FADING",
  "EXHAUSTED",
  "REVERSING",
  "CONSOLIDATING",
];
const nice = (x: string) =>
  x.charAt(0) + x.slice(1).toLowerCase().replace(/_/g, " ");

// Trade-quality evaluator (owner 2026-12-12 21:05): the EV verdict of each live candidate, the Strategies agent's
// calibration and the Veto Opportunity Cost (+ = vetoes missed net profit, − = they avoided net losses)
const show = (x: unknown): string =>
  typeof x === "number" || typeof x === "string" || typeof x === "boolean"
    ? String(x)
    : "—";

function Learning({ l }: { l: Obj }) {
  const f = Object.entries(
    (l["factors"] as Record<string, Obj> | undefined) ?? {},
  );
  const rg = (l["range"] as Obj | undefined) ?? {};
  const dk = (l["desks"] as Obj | null) ?? null;
  const w = Object.entries(
    (dk?.["weights"] as Record<string, number> | undefined) ?? {},
  );
  return (
    <div className="muted">
      <div>
        <b>Learning</b> (calibrated every session from paper / live outcomes) ·
        expected-range multiplier ×{show(rg["multiplier"] ?? 1)} (n{" "}
        {show(rg["n"] ?? 0)})
      </div>
      {f.map(([k, v]) => (
        <div key={k}>
          {k}: ×{show(v["value"])} · {show(v.status ?? "—")}
        </div>
      ))}
      {w.length > 0 ? (
        <div>
          desk weights: {w.map(([a, x]) => `${a} ${x.toFixed(3)}`).join(" · ")}
        </div>
      ) : null}
    </div>
  );
}

function OrbReview({ r }: { r: Obj }) {
  const st = ((r["stats_now"] ?? r["stats"]) as Obj | undefined) ?? {};
  const wr = typeof st["win_rate"] === "number" ? st["win_rate"] : null;
  return (
    <div className="muted">
      <b>ORB paper statistics</b> (kept by the owner; history 48.9 % wins, PF
      1.30) · {show(st["wins"] ?? 0)}/{show(st["trades"] ?? 0)} won
      {wr === null ? "" : ` = ${(wr * 100).toFixed(1)} %`} · net ₹
      {show(st["net_pnl"] ?? 0)} · PF {show(st["profit_factor"] ?? "—")}
    </div>
  );
}

function DayContext({ c }: { c: Obj }) {
  const er = (c["expected_range"] as Obj | null) ?? null;
  const gate = (c["opening_gate"] as Obj | undefined) ?? {};
  const g = (c["gamma"] as Obj | undefined) ?? {};
  const sz = (c["size"] as Obj | null) ?? null;
  return (
    <div className="muted">
      <div>
        <b>Day context</b> ·{" "}
        {er
          ? `India VIX ${show(er["vix"])} ÷ 19 = ${show(er["pct"])} % → expected range ${show(er["range_pts"])} pts (effective ${show(er["range_eff_pts"])}) · used ${show(er["consumed"])} · up to ${show(er["up_to"])} / down to ${show(er["down_to"])} · gap ${show(er["gap_pts"] ?? "—")}`
          : "expected range: no VIX / bars yet"}
      </div>
      <div>
        Opening range: <b>{show(gate.state)}</b> · {show(gate["why"])}
      </div>
      <div>
        Gamma regime: <b>{show(g.regime)}</b> g {show(g["g"] ?? "—")} · flip{" "}
        {show(g["flip"] ?? "—")} · walls {show(g["put_wall"] ?? "—")} /{" "}
        {show(g["call_wall"] ?? "—")} ·{" "}
        {list(g["flags"]).join(", ") || "validated"}
        {sz
          ? ` · last entry size ×${show(sz["factor"])} (gamma fit ×${show(sz["gamma_fit"])}, range room ×${show(sz["range_room"])})`
          : ""}
      </div>
    </div>
  );
}

function TradeQuality({ q }: { q: Obj }) {
  const last = (q["last"] as Obj | undefined) ?? {};
  const cands = Object.entries(
    (last["candidates"] as Record<string, Obj> | undefined) ?? {},
  );
  const cal = (q["agent_calibration"] as Obj | undefined) ?? {};
  const voc = (q["voc"] as Obj | undefined) ?? {};
  const rupee = (x: unknown) =>
    typeof x === "number" ? `₹${Math.round(x).toLocaleString("en-IN")}` : "—";
  return (
    <div className="muted">
      <div>
        <b>Trade quality</b> · model {show(q["outcomes"] ?? 0)} outcomes /{" "}
        {show(q["sessions"] ?? 0)} sessions · agent calibration n{" "}
        {show(cal["n"] ?? 0)}, Brier {show(cal["brier"] ?? "—")}, weight{" "}
        {show(cal["weight"] ?? 0)} · VOC {rupee(voc["total"])} (
        {show(voc["n"] ?? 0)})
      </div>
      {cands.map(([sid, v]) => (
        <div key={sid} className="muted">
          {sid}: <b>{show(v.verdict)}</b> · EV {rupee(v["ev"])}/lot ±{" "}
          {rupee(v["ev_sd"])} · P(EV&lt;0) {show(v["p_ev_negative"])} · n_eq{" "}
          {show(v["n_equivalent"])}
          {v.reason ? ` · agent's advisory reason ${show(v.reason)}` : ""} ·
          size ×{show(v["size_factor"])}
        </div>
      ))}
    </div>
  );
}

interface Lifecycle {
  current_lifecycle_phase?: string;
  previous_lifecycle_phase?: string | null;
  confirmed_direction?: string | null;
  developing_direction?: string | null;
  trend_maturity?: string;
  legs?: number;
  transition_reason?: string | null;
  transition_confidence?: number | null;
  phase_duration_min?: number | null;
  supporting_desks?: string[];
  contradicting_desks?: string[];
  timeframes?: Record<string, string | null>;
  history?: { ts?: string; phase?: string; reason?: string }[];
  smc?: {
    trend?: string | null;
    last_bos?: { direction?: string; level?: number; t?: string } | null;
    last_choch?: { direction?: string; level?: number; t?: string } | null;
    last_mss?: { direction?: string; level?: number; t?: string } | null;
    fvg?: { kind?: string; low?: number; high?: number; state?: string }[];
    order_blocks?: { kind?: string; low?: number; high?: number }[];
    price_in?: string[];
  };
}

function smcEv(
  e: { direction?: string; level?: number; t?: string } | null | undefined,
): string {
  return e
    ? `${nice(e.direction ?? "")} ${s(e.level)} @ ${(e.t ?? "").slice(11, 16)}`
    : "—";
}

/** MRTIE's trend lifecycle (owner 2026-12-14 16:57): how the trend got here, the phase now, and what changed. */
interface TrendReadView {
  status?: string;
  why?: string | string[];
  direction?: string;
  conviction?: string | null;
  p_up?: number;
  p_balance?: number;
  p_down?: number;
  late?: boolean;
  fading?: boolean;
  move?: {
    origin_px?: number;
    origin_t?: string;
    age_min?: number;
    extension_atr?: number;
    legs?: number;
  };
  prior?: { location?: string; p?: number[] };
  opening?: Record<string, { type?: string | null; direction?: number }>;
  evidence?: Record<
    string,
    {
      score?: number | null;
      kappa?: number;
      measured?: { hit_rate_15?: number | null; sessions?: number } | null;
    }
  >;
}

/** The fast trend read (agents/trend_read.py, owner 2026-12-15): P(up / balance / down) every minute. */
function TrendReadBlock({ tr, gate }: { tr: TrendReadView; gate: string }) {
  if (tr.status !== "OK") {
    return (
      <div className="td-lifecycle small muted">
        TREND READ — {tr.status ?? "—"}
        {typeof tr.why === "string" ? `: ${tr.why}` : ""}
      </div>
    );
  }
  const tone =
    tr.direction === "UP" ? "pos" : tr.direction === "DOWN" ? "neg" : "muted";
  const pct = (x?: number) =>
    x === undefined ? "—" : `${String(Math.round(x * 100))}%`;
  const mv = tr.move ?? {};
  return (
    <div className="td-lifecycle">
      <div className="muted small">
        TREND READ (fast, probabilistic){" "}
        {gate === "ACTIVE"
          ? "— decides the market direction"
          : "— recorded beside MRTIE, not yet deciding"}
      </div>
      <div>
        <b className={tone}>{tr.direction ?? "—"}</b>
        {tr.conviction ? ` ${tr.conviction.toLowerCase()}` : ""} · up{" "}
        {pct(tr.p_up)} · balance {pct(tr.p_balance)} · down {pct(tr.p_down)}
        {tr.late ? <b className="neg"> · LATE</b> : null}
        {tr.fading ? <span className="muted"> · fading</span> : null}
      </div>
      {mv.origin_px !== undefined ? (
        <div className="small muted">
          Move from {s(mv.origin_px)} at {(mv.origin_t ?? "").slice(11, 16)}:{" "}
          {s(mv.extension_atr)} ATR · {s(mv.legs)} legs · {s(mv.age_min)} min
        </div>
      ) : null}
      <div className="small muted">
        Open {nice(tr.prior?.location ?? "—")}
        {tr.opening?.["30"]?.type
          ? ` · ${nice(tr.opening["30"].type)}`
          : tr.opening?.["15"]?.type
            ? ` · ${nice(tr.opening["15"].type)}`
            : ""}
      </div>
      {Object.entries(tr.evidence ?? {}).map(([k, e]) => (
        <div key={k} className="small">
          {k === "chain" ? "Full option chain (since open)" : "Order flow"}:{" "}
          <b
            className={
              (e.score ?? 0) > 0.15
                ? "pos"
                : (e.score ?? 0) < -0.15
                  ? "neg"
                  : "muted"
            }
          >
            {e.score === null || e.score === undefined ? "—" : s(e.score)}
          </b>{" "}
          · weight {s(e.kappa)}
          {e.measured?.hit_rate_15 !== undefined &&
          e.measured.hit_rate_15 !== null
            ? ` (right ${s(Math.round(e.measured.hit_rate_15 * 100))}% over ${s(e.measured.sessions)} sessions)`
            : " (being measured)"}
        </div>
      ))}
    </div>
  );
}

function LifecycleBlock({ lc }: { lc: Lifecycle }) {
  const ph = lc.current_lifecycle_phase ?? "—";
  const tone = ph.startsWith("BULLISH")
    ? "pos"
    : ph.startsWith("BEARISH")
      ? "neg"
      : "muted";
  return (
    <div className="td-lifecycle">
      <div className="muted small">
        TREND LIFECYCLE (MRTIE) — confirmed direction trades; developing
        direction is a warning only
      </div>
      <div>
        Phase <b className={tone}>{nice(ph)}</b>
        {lc.previous_lifecycle_phase
          ? ` (from ${nice(lc.previous_lifecycle_phase)})`
          : ""}{" "}
        · {s(lc.phase_duration_min)} min · maturity{" "}
        <b>{nice(lc.trend_maturity ?? "—")}</b> · legs {s(lc.legs)} · confidence{" "}
        {s(lc.transition_confidence)}
      </div>
      <div className="small">
        Confirmed{" "}
        <b>{lc.confirmed_direction ? nice(lc.confirmed_direction) : "none"}</b>{" "}
        · developing{" "}
        <b className="muted">
          {lc.developing_direction ? nice(lc.developing_direction) : "none"}
        </b>{" "}
        · 15-min {lc.timeframes?.["15m"] ?? "—"} · 1-min{" "}
        {lc.timeframes?.["1m"] ? nice(lc.timeframes["1m"] ?? "") : "—"}
      </div>
      <div className="small muted">
        {lc.transition_reason ?? ""}
        {lc.supporting_desks?.length
          ? ` · with it: ${lc.supporting_desks.join(", ")}`
          : ""}
        {lc.contradicting_desks?.length
          ? ` · against: ${lc.contradicting_desks.join(", ")}`
          : ""}
      </div>
      {lc.smc ? (
        <div className="small">
          Structure {lc.smc.trend ? nice(lc.smc.trend) : "—"} · BOS{" "}
          {smcEv(lc.smc.last_bos)} · CHoCH {smcEv(lc.smc.last_choch)} · MSS{" "}
          {smcEv(lc.smc.last_mss)}
          {lc.smc.fvg?.length
            ? ` · FVG ${lc.smc.fvg
                .slice(0, 2)
                .map(
                  (g) =>
                    `${(g.kind ?? "").slice(0, 4).toLowerCase()} ${s(g.low)}–${s(g.high)} ${(g.state ?? "").toLowerCase()}`,
                )
                .join(", ")}`
            : ""}
          {lc.smc.order_blocks?.length
            ? ` · OB ${lc.smc.order_blocks
                .slice(0, 2)
                .map(
                  (z) =>
                    `${(z.kind ?? "").toLowerCase()} ${s(z.low)}–${s(z.high)}`,
                )
                .join(", ")}`
            : ""}
          {lc.smc.price_in?.length ? (
            <b> · price in {lc.smc.price_in.join(", ")}</b>
          ) : null}
        </div>
      ) : null}
      {lc.history?.length ? (
        <div className="small">
          {lc.history.slice(-8).map((h, i) => (
            <span key={`${h.ts ?? ""}${String(i)}`} title={h.reason ?? ""}>
              {i > 0 ? " → " : ""}
              {(h.ts ?? "").slice(11, 16)} {nice(h.phase ?? "")}
            </span>
          ))}
        </div>
      ) : null}
    </div>
  );
}

function TrendDimensions({ t }: { t: Obj }) {
  const v = t as unknown as LifeView;
  const d = v.day ?? {};
  const im = v.immediate ?? {};
  const rel = im.relation_to_day ?? "";
  const fu = v.fusion;
  return (
    <div className="trenddim">
      <div className="muted small">
        {fu
          ? "DAY TREND — all desks fused (MRTIE)"
          : "DAY TREND (5- and 15-minute structure)"}
        {d.unconfirmed_lean ? (
          <span className="neg">
            {" "}
            · {nice(String(d.unconfirmed_lean))} lean NOT confirmed by order
            flow / options
          </span>
        ) : null}
      </div>
      <div className="td-dir">
        {(["BULLISH", "NEUTRAL", "BEARISH"] as const).map((x) => (
          <span
            key={x}
            className={`td-cell ${x.toLowerCase()} ${d.direction === x ? "on" : ""}`}
          >
            {x === "BULLISH" ? "↗" : x === "BEARISH" ? "↘" : "⇆"} {nice(x)}
          </span>
        ))}
      </div>
      <div className="td-row">
        <span className="muted small">Strength</span>
        {STRENGTHS.map((x) => (
          <span key={x} className={`td-chip ${d.strength === x ? "on" : ""}`}>
            {x === "NONE" ? "No directional strength" : nice(x)}
          </span>
        ))}
      </div>
      <div className="td-row">
        <span className="muted small">Health</span>
        {HEALTHS.map((x) => (
          <span
            key={x}
            className={`td-chip h-${x.toLowerCase()} ${d.health === x ? "on" : ""}`}
          >
            {nice(x)}
          </span>
        ))}
      </div>
      <div className="muted small">
        score {s(d.score)} · efficiency {s(d.er5)} · coverage {s(d.coverage)} ·
        5-min swing low {s(d.levels?.last_5m_swing_low)} / high{" "}
        {s(d.levels?.last_5m_swing_high)}
      </div>
      <div>
        Immediate (1-minute order flow):{" "}
        <b
          className={
            im.pressure === "BUYING"
              ? "pos"
              : im.pressure === "SELLING"
                ? "neg"
                : ""
          }
        >
          {im.pressure ?? "—"}
        </b>{" "}
        (score {s(im.score)}) ·{" "}
        <span
          className={
            rel === "COUNTER_TREND_THREAT"
              ? "neg"
              : rel === "PULLBACK"
                ? "muted"
                : ""
          }
        >
          {rel ? nice(rel) : "—"}
        </span>
        {rel === "PULLBACK" ? (
          <span className="muted small">
            {" "}
            — against the day trend, 5-/15-minute structure intact
          </span>
        ) : null}
      </div>
      {(t as { trend_read?: TrendReadView }).trend_read ? (
        <TrendReadBlock
          tr={(t as { trend_read: TrendReadView }).trend_read}
          gate={(t as { trend_gate?: string }).trend_gate ?? "RECORD"}
        />
      ) : null}
      {(t as { trend_nowcast?: TrendNowcastView }).trend_nowcast ? (
        <TrendNowcastBlock
          nc={(t as { trend_nowcast: TrendNowcastView }).trend_nowcast}
        />
      ) : null}
      {(t as { early?: EarlyTransitionView }).early ? (
        <EarlyTransitionBlock
          et={(t as { early: EarlyTransitionView }).early}
        />
      ) : null}
      {(t as { lifecycle?: Lifecycle }).lifecycle ? (
        <LifecycleBlock lc={(t as { lifecycle: Lifecycle }).lifecycle} />
      ) : null}
      {fu ? (
        <div className="td-fusion">
          <div className="muted small">
            Desk contributions (weight × value; correlated desks share a vote) ·
            independent desks {s(fu.n_eff)} · agreement {s(fu.agreement)} ·
            uncertainty {s(v.uncertainty?.value)}
            {d.price_only_health
              ? ` · price-only health ${nice(d.price_only_health)}`
              : ""}
          </div>
          {(fu.contributions ?? []).map((c) => (
            <div key={c.family} className="td-contrib">
              <span className="td-fam">{nice(c.family)}</span>
              <span className="td-bar">
                <span
                  className={c.contribution >= 0 ? "pos-bg" : "neg-bg"}
                  style={{
                    width: `${Math.min(100, Math.abs(c.contribution) * 200)}%`,
                  }}
                />
              </span>
              <span className={c.contribution >= 0 ? "pos" : "neg"}>
                {c.contribution >= 0 ? "+" : ""}
                {c.contribution.toFixed(2)}
              </span>
              <span className="muted small">
                w {c.weight.toFixed(2)} · v {c.value.toFixed(2)}
              </span>
            </div>
          ))}
          {d.conflicts && d.conflicts.length ? (
            <div className="neg small">
              Conflict: {d.conflicts.map(nice).join(", ")} against the price
            </div>
          ) : null}
          <ul className="td-why small">
            {(v.explanation ?? []).map((x, i) => (
              <li key={i}>{x}</li>
            ))}
          </ul>
        </div>
      ) : null}
    </div>
  );
}
