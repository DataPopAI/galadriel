import { useEffect, useState } from "react";
import { ModeSwitch } from "./ModeSwitch";
import type { DataStatus } from "../types";

/**
 * The AI agent layer (owner design 2026-12-03): the five desk briefs, the Execution agent's decision with
 * the risk code's verdict, the PAPER position, today's trades and the AI spend. Polls /api/agents.
 */

interface Level {
  price: number;
  kind: string;
  why?: string;
}
interface Brief {
  desk: string;
  ts: string;
  bias: "LONG" | "SHORT" | "NEUTRAL";
  conviction: number;
  key_levels: Level[];
  changed?: string;
  warnings: string[];
  note?: string;
  valid: boolean;
  trigger?: string;
}
interface Decision {
  ts: string;
  action: string;
  side?: string | null;
  strike?: number | null;
  lots?: number | null;
  stop_premium?: number | null;
  target_premium?: number | null;
  confidence: number;
  thesis?: string;
  verdict?: string;
  trigger?: string;
}
interface Position {
  side: string;
  strike: number;
  lots: number;
  entry: number;
  stop: number;
  target: number;
  mark?: number;
  unrealized?: number;
  opened: string;
}
interface Trade {
  side: string;
  strike: number;
  lots: number;
  entry: number;
  exit: number;
  pnl: number;
  reason: string;
  closed: string;
}
interface Report {
  direction?: string;
  confidence?: number;
  data_quality?: string;
  status?: string;
  market_snapshot_id?: string;
  evidence?: string[];
}
interface Orchestrator {
  market_bias: string;
  decision_status: string;
  reports: Record<string, Report>;
  strategies: {
    setup_valid: boolean;
    strategy?: string | null;
    direction?: string;
    confidence?: number;
    thesis?: string;
    status?: string;
  } | null;
  memory: { status: string; items: number; database: boolean | null };
  decision: {
    ts: string;
    decision: string;
    strategy?: string | null;
    consensus_score: number;
    supporting_agents: string[];
    contradicting_agents: string[];
    reasoning: string[];
  } | null;
  risk: { verdict: string; reason: string; lots?: number } | null;
  execution: { status: string; reason?: string | null; avg_price?: number | null; filled?: number };
  position_management: {
    position: string;
    state?: string;
    thesis: string;
    action: string;
    exit_condition: string;
    stop_fut?: number;
    t1_fut?: number;
    t2_fut?: number;
    breakeven?: boolean;
    t1_done?: boolean;
  } | null;
  supervisor_error: string | null;
  journal: { flushed: number; refused: number; db: boolean; last_error: string | null } | null;
}
interface AgentsView {
  ts: string;
  armed: boolean;
  configured: boolean;
  last_error: string | null;
  models: { desks: string; execution: string };
  view_ok: boolean;
  briefs: Record<string, Brief>;
  decision: Decision | null;
  recent_decisions: Decision[];
  position: Position | null;
  trades_today: Trade[];
  capital: number;
  pnl_day: number;
  spend: {
    spent_day: number;
    spent_month: number;
    daily_budget: number;
    monthly_budget: number;
    calls_day: number;
  };
  exec_calls_today: number;
  trades_entered?: number;
  max_trades_day?: number;
  orchestrator?: Orchestrator;
}

function dirCls(d: string | undefined): string {
  return d === "LONG" || d?.startsWith("BULL")
    ? "pos"
    : d === "SHORT" || d?.startsWith("BEAR")
      ? "neg"
      : "muted";
}

/** The coordinated system at a glance (owner brief 2026-12-12 §5 of the dashboard): bias, decision status,
 *  each specialist, the setup, memory, risk, execution and the position supervisor. */
function OrchestratorBox({ o }: { o: Orchestrator }): React.JSX.Element {
  const pm = o.position_management;
  const st = o.strategies;
  return (
    <div className="ag-orch">
      <div>
        Market bias <b className={dirCls(o.market_bias)}>{o.market_bias}</b> ·
        Decision status <b>{o.decision_status}</b>
        {o.supervisor_error ? (
          <span className="neg"> · RECONCILE: {o.supervisor_error}</span>
        ) : null}
      </div>
      <div className="ag-orch-grid">
        {(["orderbook", "options", "indicators"] as const).map((k) => {
          const r = o.reports[k];
          return (
            <span key={k}>
              {k}:{" "}
              <b className={dirCls(r?.direction)}>
                {r ? `${r.direction ?? "—"} ${String(r.confidence ?? 0)}` : "—"}
              </b>
              {r && r.status !== "SUCCESS" ? (
                <span className="neg"> {r.status}</span>
              ) : null}
            </span>
          );
        })}
        <span>
          strategies:{" "}
          <b className={st?.setup_valid ? "pos" : "muted"}>
            {st ? (st.setup_valid ? `SETUP VALID ${st.strategy ?? ""}` : "NO SETUP") : "—"}
          </b>
        </span>
        <span>
          memory: <b>{o.memory.status}</b>
        </span>
        <span>
          risk: <b>{o.risk ? `${o.risk.verdict} (${o.risk.reason})` : "PENDING"}</b>
        </span>
        <span>
          execution: <b>{o.execution.status}</b>
        </span>
      </div>
      {o.decision ? (
        <div className="muted">
          {o.decision.ts.slice(11, 19)} {o.decision.decision}
          {o.decision.strategy ? ` ${o.decision.strategy}` : ""} · consensus{" "}
          {o.decision.consensus_score.toFixed(2)} ·{" "}
          {o.decision.reasoning[o.decision.reasoning.length - 1] ?? ""}
        </div>
      ) : null}
      {pm ? (
        <div>
          Position management: <b>{pm.position}</b> · thesis <b>{pm.thesis}</b> ·
          action <b>{pm.action}</b> · exit condition <b>{pm.exit_condition}</b>
          <span className="muted">
            {" "}
            · index stop {pm.stop_fut?.toFixed(1) ?? "—"}
            {pm.breakeven ? " (breakeven)" : ""} · T1 {pm.t1_fut?.toFixed(0) ?? "—"}
            {pm.t1_done ? " ✓" : ""} · T2 {pm.t2_fut?.toFixed(0) ?? "—"} · {pm.state}
          </span>
        </div>
      ) : null}
      {o.journal ? (
        <div className="muted">
          journal → Supabase: {o.journal.flushed} rows
          {o.journal.refused ? `, ${String(o.journal.refused)} refused` : ""}
          {o.journal.last_error ? ` · ${o.journal.last_error}` : ""}
          {!o.journal.db ? " · no database configured" : ""}
        </div>
      ) : null}
    </div>
  );
}

const DESKS = [
  "orderbook",
  "indicators",
  "options",
  "strategies",
  "memory",
] as const;

function t(ts: string | undefined): string {
  return ts ? ts.slice(11, 19) : "—";
}
function inr(v: number | undefined | null): string {
  return v === undefined || v === null
    ? "—"
    : `₹${Math.round(v).toLocaleString("en-IN")}`;
}

/** Each desk's own input check (owner 2026-12-04), shown on its card whatever START/STOP says. */
function dataFailed(data: DataStatus | null, desk: string): string | null {
  const h = data?.desks[desk];
  if (!h || h.ok || data.phase !== "OPEN") return null;
  return h.reason || "input not updating";
}

export function AgentsPanel({
  data,
}: {
  data: DataStatus | null;
}): React.JSX.Element {
  const [a, setA] = useState<AgentsView | null>(null);
  const [stale, setStale] = useState(true);
  useEffect(() => {
    let alive = true;
    const load = async (): Promise<void> => {
      try {
        const r = await fetch("/api/agents", {
          cache: "no-store",
          credentials: "same-origin",
        });
        if (!r.ok) return;
        const body = (await r.json()) as {
          agents: AgentsView | null;
          stale: boolean;
        };
        if (alive) {
          setA(body.agents);
          setStale(body.stale);
        }
      } catch {
        /* next poll */
      }
    };
    void load();
    const id = setInterval(() => void load(), 3000);
    return () => {
      alive = false;
      clearInterval(id);
    };
  }, []);
  if (!a) {
    const failed = data?.phase === "OPEN" ? data.failed : [];
    return (
      <div className="ag-panel muted">
        <b>AI agents</b> <ModeSwitch /> · not running yet today (starts 08:56
        IST).
        {failed.map((k) => (
          <div key={k} className="data-failed-msg">
            {k}: DATA UPDATE FAILED <span>· {dataFailed(data, k)}</span>
          </div>
        ))}
      </div>
    );
  }
  const d = a.decision;
  const p = a.position;
  return (
    <div className="ag-panel">
      <div className="ag-head">
        <b>AI agents</b> <ModeSwitch /> ·{" "}
        {a.armed ? (
          <span className="pos">ARMED (START)</span>
        ) : (
          <span className="muted">STOPPED</span>
        )}
        {stale ? <span className="neg"> · stale</span> : null}
        {!a.configured ? (
          <span className="neg"> · AI API key missing</span>
        ) : null}
        <span className="muted">
          {" "}
          · AI ${a.spend.spent_day.toFixed(2)}/{a.spend.daily_budget.toFixed(2)}{" "}
          today, ${a.spend.spent_month.toFixed(2)}/
          {a.spend.monthly_budget.toFixed(0)} month · {a.models.desks} /{" "}
          {a.models.execution}
        </span>
      </div>
      <div className="ag-briefs">
        {DESKS.map((k) => {
          const b = a.briefs[k];
          const failed = dataFailed(data, k);
          return (
            <div
              key={k}
              className={`ag-brief ${b ? b.bias.toLowerCase() : ""}${failed ? " data-failed" : ""}`}
            >
              {failed ? (
                <div className="data-failed-msg">
                  DATA UPDATE FAILED <span>· {failed}</span>
                </div>
              ) : null}
              <div>
                <b>{k}</b>{" "}
                {b
                  ? `${b.bias} ${String(Math.round(b.conviction * 100))}%`
                  : "—"}{" "}
                <span className="muted">{t(b?.ts)}</span>
              </div>
              {b?.note ? <div>{b.note}</div> : null}
              {b && b.key_levels.length > 0 ? (
                <div className="muted">
                  {b.key_levels
                    .map((l) => `${l.kind} ${String(l.price)}`)
                    .join(" · ")}
                </div>
              ) : null}
              {b?.warnings
                .filter((w) => !(failed && w.startsWith("DATA UPDATE FAILED")))
                .map((w, i) => (
                  <div key={i} className="neg">
                    ⚠ {w}
                  </div>
                ))}
            </div>
          );
        })}
      </div>
      {a.orchestrator ? <OrchestratorBox o={a.orchestrator} /> : null}
      <div className="ag-decision">
        <b>Decision</b> {t(d?.ts)}:{" "}
        {d ? (
          <>
            <b>{d.action}</b>
            {d.side ? ` ${String(d.strike ?? "")}${d.side}` : ""}
            {d.lots ? ` ×${String(d.lots)}` : ""}
            {d.stop_premium ? ` stop ${String(d.stop_premium)}` : ""}
            {d.target_premium ? ` target ${String(d.target_premium)}` : ""} ·
            conf {Math.round(d.confidence * 100)}% · risk{" "}
            <b>{d.verdict ?? "pending"}</b>
            {d.thesis ? <div className="muted">{d.thesis}</div> : null}
          </>
        ) : (
          "no decision yet"
        )}
      </div>
      <div className="ag-pos">
        {p ? (
          <>
            Position: {p.lots}×{p.strike}
            {p.side} @ {p.entry.toFixed(2)} · mark {p.mark?.toFixed(2) ?? "—"} ·
            stop {p.stop.toFixed(2)} · target {p.target.toFixed(2)} ·{" "}
            <span className={(p.unrealized ?? 0) >= 0 ? "pos" : "neg"}>
              {inr(p.unrealized)}
            </span>
          </>
        ) : (
          "Flat"
        )}{" "}
        · capital {inr(a.capital)} · day{" "}
        <span className={a.pnl_day >= 0 ? "pos" : "neg"}>{inr(a.pnl_day)}</span>{" "}
        · trades {a.trades_entered ?? a.trades_today.length}/
        {a.max_trades_day ?? 6}
      </div>
      {a.trades_today.slice(-5).map((tr, i) => (
        <div key={i} className="muted">
          {t(tr.closed)} {tr.lots}×{tr.strike}
          {tr.side} {tr.entry.toFixed(2)}→{tr.exit.toFixed(2)} {tr.reason}{" "}
          <span className={tr.pnl >= 0 ? "pos" : "neg"}>{inr(tr.pnl)}</span>
        </div>
      ))}
    </div>
  );
}
