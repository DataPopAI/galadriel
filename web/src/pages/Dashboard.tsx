import type { Frame } from "../types";
import { AgentNetwork } from "../components/AgentNetwork";
import { EodChart } from "../eod/EodChart";
import { num, type Eod } from "../eod/useEod";
import { EodBanner } from "./EodPages";

/**
 * UI_SPEC §1: legend + stats strip, footprint chart, position card, ladder strip, terminal and the agent
 * network. Every cell shows "—" with a reason when its value is null; nothing is simulated (M11).
 * The footprint chart and ladder render from the engine snapshot once Phase 10's engine publishes it.
 */

const STATS: readonly [string, string][] = [
  ["Imb L1", "I1"],
  ["Imb L5", "I5"],
  ["Imb L10", "I10"],
  ["Flow FI 60s", "flow_FI_60s"],
  ["CVD session", "cvd_session"],
  ["CVD 5m", "cvd_rolling"],
  ["CVD slope", "cvd_slope"],
  ["Divergence", "divergence"],
  ["POC", "poc"],
  ["VAH", "vah"],
  ["VAL", "val"],
  ["Price vs VA", "price_vs_va"],
  ["Buy magnet", "buy_magnet"],
  ["Sell magnet", "sell_magnet"],
];

function fmt(v: number | string | null | undefined): string {
  if (v === null || v === undefined) return "—";
  if (typeof v === "number") return Math.abs(v) >= 1000 ? v.toLocaleString("en-IN", { maximumFractionDigits: 2 }) : v.toFixed(2);
  return v;
}

function tone(v: number | string | null | undefined): string {
  if (typeof v !== "number") return "";
  return v > 0 ? "up" : v < 0 ? "down" : "";
}

/** With the engine stopped, the stats strip shows the archived session's own levels (labelled EOD). */
function eodStats(eod: Eod | null): Record<string, number | string | null> {
  const i = eod?.indicators;
  const last = eod?.bars.at(-1);
  if (!i && !last) return {};
  const vaPos =
    i?.close === null || i?.close === undefined || i.vah === null || i.val === null ? null : i.close > i.vah ? "ABOVE_VA" : i.close < i.val ? "BELOW_VA" : "INSIDE_VA";
  const delta = eod?.bars.some((b) => b.delta !== null) ? eod.bars.reduce((s, b) => s + (b.delta ?? 0), 0) : null;
  return { poc: i?.poc ?? null, vah: i?.vah ?? null, val: i?.val ?? null, price_vs_va: vaPos, cvd_session: delta };
}

export function Dashboard({ frame, eod, eodError }: { frame: Frame | null; eod: Eod | null; eodError: string | null }): React.JSX.Element {
  const eng = frame?.engine ?? null;
  const stats = eng?.stats ?? eodStats(eod);
  const pos = eng?.positions ?? [];
  const lines = eng?.terminal ?? [];
  return (
    <div className="dash">
      <div className="legend">
        <span><i className="c-buy" /> buyers waiting · bought</span>
        <span><i className="c-sell" /> sellers waiting · sold</span>
        <span><i className="c-pull" /> pulled (cancelled)</span>
        <span>♛ probable iceberg</span>
        <span><i className="c-acc" /> POC · VAH · VAL</span>
        <span><i className="c-buy" /> buy magnet</span>
        <span><i className="c-sell" /> sell magnet</span>
      </div>
      <div className="stats">
        {STATS.map(([label, key]) => (
          <div key={key} className="stat" title={eng ? "" : "engine not running"}>
            <div className="k">{label}</div>
            <div className={`v ${tone(stats[key])}`}>{fmt(stats[key])}</div>
          </div>
        ))}
      </div>
      <div className="main-grid">
        <div className="chart card">
          {eng ? (
            <div className="placeholder">Footprint chart — renders from the engine snapshot</div>
          ) : (
            <>
              <EodBanner eod={eod} error={eodError} />
              {eod?.session ? <EodChart eod={eod} /> : null}
            </>
          )}
        </div>
        <div className="side">
          <div className="card position">
            {pos.length === 0 ? (
              <div>Flat{eng?.blocking ? ` — ${eng.blocking}` : eng ? "" : " — engine not running"}</div>
            ) : (
              pos.map((p) => (
                <div key={p.group_id ?? p.symbol}>
                  <b>{p.mode}</b> · BUY {p.symbol} ×{p.lots} · entry ₹{fmt(p.entry)} · now ₹{fmt(p.mark)} · {fmt(p.open_r)}R
                  <br />
                  Stop {fmt(p.stop_underlying)} (₹{fmt(p.stop_premium)}) · {p.strategy_id}
                </div>
              ))
            )}
          </div>
          <div className="card ladder">
            {eng ? (
              <div className="placeholder">Orderbook ladder</div>
            ) : (
              <div className="eod-side">
                <b>Session {eod?.session?.date ?? "—"}</b>
                <div>VWAP {num(eod?.indicators?.vwap)} · σ {num(eod?.indicators?.vwap_stddev)}</div>
                <div>High {num(eod?.indicators?.high)} · Low {num(eod?.indicators?.low)} · Close {num(eod?.indicators?.close)}</div>
                <div>Volume {num(eod?.indicators?.total_volume, 0)} · tier {eod?.indicators?.tier ?? "—"}</div>
                <b>Naked POCs</b>
                {(eod?.naked_pocs ?? []).length === 0 ? <div className="muted">none</div> : eod?.naked_pocs.map((n) => <div key={n.origin}>{num(n.price)} <span className="muted">({n.origin})</span></div>)}
              </div>
            )}
          </div>
        </div>
        <div className="terminal card">
          {lines.length === 0 ? (
            <div className="t-line muted">
              {eng ? "No events yet." : `Engine not running — the terminal fills when it starts. Recorder ${frame?.recorder.active ? "recording" : "idle"}.`}
            </div>
          ) : (
            lines.slice(-200).map((l, i) => (
              <div key={`${l.ts}-${String(i)}`} className={`t-line ${(l.severity ?? "INFO").toLowerCase()}`}>
                {l.ts.slice(11, 19)} [{l.mode ?? "—"}] {l.category} {l.message}
              </div>
            ))
          )}
        </div>
        <div className="card network">
          <AgentNetwork rung={eng?.rung ?? "STOPPED"} desks={eng?.desks} />
        </div>
      </div>
    </div>
  );
}
