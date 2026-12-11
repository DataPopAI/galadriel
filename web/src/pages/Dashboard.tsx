import type { DeskHealth, Frame } from "../types";
import { AgentNetwork } from "../components/AgentNetwork";
import { AgentsPanel } from "../components/AgentsPanel";
import { useEffect, useRef, useState } from "react";
import { EodLadder } from "../eod/EodLadder";
import { EodChart } from "../eod/EodChart";
import { OrderbookLadder } from "../eod/OrderbookLadder";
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
  if (typeof v === "number")
    return Math.abs(v) >= 1000
      ? v.toLocaleString("en-IN", { maximumFractionDigits: 2 })
      : v.toFixed(2);
  return v;
}

function tone(v: number | string | null | undefined): string {
  if (typeof v !== "number") return "";
  return v > 0 ? "up" : v < 0 ? "down" : "";
}

/** In session the stats strip reads the Orderbook desk's own §12.1 snapshot from the live view (§11). */
function liveStats(
  eod: Eod | null,
): Record<string, number | string | null> | null {
  const ob = eod?.orderbook;
  if (!ob) return null;
  const im = ob.imbalance;
  const pp = ob.profile_passthrough;
  const last = ob.last_price;
  const va =
    last === null || pp.vah === null || pp.val === null
      ? null
      : last > pp.vah
        ? "ABOVE_VA"
        : last < pp.val
          ? "BELOW_VA"
          : "INSIDE_VA";
  const div = ob.cvd?.divergence;
  return {
    I1: im?.I1 ?? null,
    I5: im?.I5 ?? null,
    I10: im?.I10 ?? null,
    flow_FI_60s: im?.flow_FI_60s ?? null,
    cvd_session: ob.cvd?.session ?? null,
    cvd_rolling: ob.cvd?.rolling ?? null,
    cvd_slope: ob.cvd?.slope ?? null,
    divergence:
      div === null || div === undefined
        ? null
        : typeof div === "string"
          ? div
          : JSON.stringify(div),
    poc: pp.poc,
    vah: pp.vah,
    val: pp.val,
    price_vs_va: va,
    buy_magnet: ob.magnets?.buy
      ? `${ob.magnets.buy.price.toLocaleString("en-IN")} · ${ob.magnets.buy.score.toFixed(2)}`
      : null,
    sell_magnet: ob.magnets?.sell
      ? `${ob.magnets.sell.price.toLocaleString("en-IN")} · ${ob.magnets.sell.score.toFixed(2)}`
      : null,
  };
}

/** CVD_QUALITY_LOW greys the CVD cells; POC/VAH/VAL are hollow while the profile is still developing (UI_SPEC §1.0). */
function statClass(eod: Eod | null, key: string): string {
  const ob = eod?.orderbook;
  if (!ob) return "";
  if (key.startsWith("cvd") && ob.cvd?.quality === "LOW") return " dim";
  if (
    ["poc", "vah", "val"].includes(key) &&
    (ob.data_quality_flags ?? []).includes("PROFILE_DEVELOPING")
  )
    return " hollow";
  if (["poc", "vah", "val"].includes(key) && !ob.profile_passthrough.available)
    return " dim";
  return "";
}

/** One thin dashed line from the chart's current-price tag to the ladder's last-price row (Orderbook §10). */
function LinkLine({ dep }: { dep: unknown }): React.JSX.Element | null {
  const ref = useRef<SVGSVGElement>(null);
  const [seg, setSeg] = useState<[number, number, number, number] | null>(null);
  useEffect(() => {
    const measure = (): void => {
      const svg = ref.current;
      const box = svg?.parentElement;
      const a = box?.querySelector('[data-link="chart-price"]');
      const b = box?.querySelector('[data-link="ladder-price"]');
      if (!box || !a || !b) {
        setSeg(null);
        return;
      }
      const o = box.getBoundingClientRect();
      const ra = a.getBoundingClientRect();
      const rb = b.getBoundingClientRect();
      setSeg([
        ra.right - o.left,
        ra.top + ra.height / 2 - o.top,
        rb.left - o.left,
        rb.top + rb.height / 2 - o.top,
      ]);
    };
    const id = window.setInterval(measure, 1000);
    measure();
    return () => {
      window.clearInterval(id);
    };
  }, [dep]);
  return (
    <svg ref={ref} className="link-line">
      {seg ? <line x1={seg[0]} y1={seg[1]} x2={seg[2]} y2={seg[3]} /> : null}
    </svg>
  );
}

/** With the engine stopped, the stats strip shows the archived session's own levels (labelled EOD). */
function eodStats(eod: Eod | null): Record<string, number | string | null> {
  const i = eod?.indicators;
  const last = eod?.bars.at(-1);
  if (!i && !last) return {};
  const vaPos =
    i?.close === null ||
    i?.close === undefined ||
    i.vah === null ||
    i.val === null
      ? null
      : i.close > i.vah
        ? "ABOVE_VA"
        : i.close < i.val
          ? "BELOW_VA"
          : "INSIDE_VA";
  const delta = eod?.bars.some((b) => b.delta !== null)
    ? eod.bars.reduce((s, b) => s + (b.delta ?? 0), 0)
    : null;
  return {
    poc: i?.poc ?? null,
    vah: i?.vah ?? null,
    val: i?.val ?? null,
    price_vs_va: vaPos,
    cvd_session: delta,
  };
}

/** Session context beside the position: today's levels, previous sessions, naked POCs, major S/R. */
function SessionCard({ eod }: { eod: Eod | null }): React.JSX.Element {
  const i = eod?.indicators;
  const pp = eod?.orderbook?.profile_passthrough;
  return (
    <div className="card sess-card">
      <b>
        Session {eod?.session?.date ?? "—"}{" "}
        {eod?.session?.type ? `· ${eod.session.type}` : ""}
      </b>
      <div>
        VWAP {num(i?.vwap)} · POC {num(pp?.poc ?? i?.poc)} · VAH{" "}
        {num(pp?.vah ?? i?.vah)} · VAL {num(pp?.val ?? i?.val)}
      </div>
      <div>
        High {num(i?.high)} · Low {num(i?.low)} · shape{" "}
        {pp?.shape ?? i?.shape ?? "—"} · tier {i?.tier ?? "—"}
      </div>
      {(eod?.previous ?? []).slice(0, 3).map((p) => (
        <div key={p.session_date} className="muted">
          {p.session_date}: H {num(p.high, 0)} L {num(p.low, 0)} C{" "}
          {num(p.close, 0)} · POC {num(p.poc, 0)} · VA {num(p.val, 0)}–
          {num(p.vah, 0)}
        </div>
      ))}
      <div>
        Major S/R:{" "}
        {(eod?.sr ?? []).length === 0
          ? "—"
          : (eod?.sr ?? [])
              .map(
                (z) =>
                  `${z.role === "RESISTANCE" ? "R" : "S"} ${num(z.price, 0)} (×${String(z.touches)})`,
              )
              .join(" · ")}
      </div>
      {eod?.ind_live ? (
        <>
          <div>
            Profile vs prior: <b>{eod.ind_live.profile_vs_prior ?? "—"}</b> ·
            auction {num(eod.ind_live.auction?.["auction_state"])} · maturity{" "}
            {num(eod.ind_live.auction?.["maturity"])}
          </div>
          <div>
            ER {num(eod.ind_live.auction?.["er"])} · opening{" "}
            {num(eod.ind_live.auction?.["opening_type"])} · IB{" "}
            {num(eod.ind_live.registry?.["ib_low"], 0)}–
            {num(eod.ind_live.registry?.["ib_high"], 0)} · value migration{" "}
            {num(eod.ind_live.auction?.["value_migration_pts"], 1)} pts
          </div>
          <div>
            VWAP band {num(eod.ind_live.vwap?.["band_state"])} · z{" "}
            {num(eod.ind_live.vwap?.["z_at_snapshot"])} · σ{" "}
            {num(eod.ind_live.vwap?.["stddev"])} · slope{" "}
            {num(eod.ind_live.vwap?.["slope"], 3)} · rolling POC{" "}
            {num(eod.ind_live.rolling?.poc, 0)}
          </div>
        </>
      ) : null}
      <div>
        Naked POCs:{" "}
        {(eod?.naked_pocs ?? []).length === 0
          ? "none"
          : (eod?.naked_pocs ?? [])
              .map((n) => `${num(n.price, 0)} (${n.origin})`)
              .join(" · ")}
      </div>
    </div>
  );
}

/** A desk's own input check failed in market hours (owner 2026-12-04). */
function DeskFail({
  frame,
  desk,
}: {
  frame: Frame | null;
  desk: string;
}): React.JSX.Element | null {
  const d = frame?.data;
  const h = d?.desks[desk];
  if (!h || h.ok || d.phase !== "OPEN") return null;
  return (
    <div className="desk-fail">
      {desk}: DATA UPDATE FAILED · {h.reason}
    </div>
  );
}

/** Ring colours for the desk circles from each desk's data check (red when DATA UPDATE FAILED). */
function dataRings(
  frame: Frame | null,
): Readonly<Record<string, DeskHealth>> | undefined {
  const d = frame?.data;
  if (d?.phase !== "OPEN") return undefined;
  const name: Readonly<Record<string, string>> = {
    orderbook: "Orderbook",
    indicators: "Indicators",
    options: "Options",
    strategies: "Strategies",
    memory: "Memory",
  };
  const out: Record<string, DeskHealth> = {};
  for (const [k, h] of Object.entries(d.desks)) {
    const n = name[k];
    if (n)
      out[n] =
        h.age_sec === null
          ? { status: h.ok ? "OK" : "FAULT" }
          : { status: h.ok ? "OK" : "FAULT", age_sec: h.age_sec };
  }
  out["IT"] = { status: d.lagging ? "FAULT" : "OK" };
  return out;
}

/** The six confluence zones (owner brief 2026-12-12): 3 resistances above, 3 supports below the price. */
function SrZones({ eod }: { eod: Eod | null }): React.JSX.Element | null {
  const zs = eod?.sr_zones ?? [];
  if (zs.length === 0) return null;
  const res = zs.filter((z) => z.role === "RESISTANCE").sort((a, b) => a.rank - b.rank);
  const sup = zs.filter((z) => z.role === "SUPPORT").sort((a, b) => a.rank - b.rank);
  const row = (z: (typeof zs)[number]): string =>
    `${z.label ?? ""}: ${z.price.toLocaleString("en-IN", { maximumFractionDigits: 0 })} · ${z.strength ?? ""} confluence${z.confirmation && z.confirmation.state !== "UNTESTED" ? ` · ${z.confirmation.state}` : ""}`;
  return (
    <div className="sr-zones">
      <div>
        <b>RESISTANCE</b>
        {res.map((z) => (
          <div key={`r${String(z.rank)}`} className="res" title={z.sources.join(", ")}>
            {row(z)}
          </div>
        ))}
      </div>
      <div>
        <b>SUPPORT</b>
        {sup.map((z) => (
          <div key={`s${String(z.rank)}`} className="sup" title={z.sources.join(", ")}>
            {row(z)}
          </div>
        ))}
      </div>
    </div>
  );
}

export function Dashboard({
  frame,
  eod,
  eodError,
}: {
  frame: Frame | null;
  eod: Eod | null;
  eodError: string | null;
}): React.JSX.Element {
  const eng = frame?.engine ?? null;
  const stats = eng?.stats ?? liveStats(eod) ?? eodStats(eod);
  const live = eod?.orderbook !== undefined;
  const pos = eng?.positions ?? [];
  const lines = eng?.terminal ?? eod?.terminal ?? [];
  return (
    <div className="dash">
      <div className="legend">
        <span>
          <i className="c-buy" /> buyers waiting · bought
        </span>
        <span>
          <i className="c-sell" /> sellers waiting · sold
        </span>
        <span>
          <i className="c-pull" /> pulled (cancelled)
        </span>
        <span>♛ probable iceberg</span>
        <span>
          <i className="c-acc" /> POC · VAH · VAL
        </span>
        <span>
          <i className="c-buy" /> buy magnet
        </span>
        <span>
          <i className="c-sell" /> sell magnet
        </span>
      </div>
      <div className="stats">
        {STATS.map(([label, key]) => (
          <div
            key={key}
            className={`stat${statClass(eod, key)}`}
            title={
              eng
                ? ""
                : live
                  ? "Orderbook desk, live view"
                  : "engine not running: archived session"
            }
          >
            <div className="k">{label}</div>
            <div className={`v ${tone(stats[key])}`}>{fmt(stats[key])}</div>
          </div>
        ))}
      </div>
      <div className="main-grid">
        <LinkLine dep={eod?.live?.ts} />
        <div className="chart card">
          {eng ? (
            <div className="placeholder">
              Footprint chart — renders from the engine snapshot
            </div>
          ) : (
            <>
              <EodBanner eod={eod} error={eodError} />
              <DeskFail frame={frame} desk="indicators" />
              {eod?.session ? (
                <EodChart key={eod.session.date} eod={eod} />
              ) : null}
            </>
          )}
        </div>
        <div className="right-col">
          <div className="card position">
            {pos.length === 0 && !eng && frame?.agents ? (
              // owner 2026-12-07: the AI agents trade (paper); the legacy code engine is not running, so the
              // card shows the agents' own position and status instead of "engine not running"
              <div>
                {frame.agents.position ? (
                  <>
                    <b>{frame.agents.mode}</b> · {frame.agents.position}
                  </>
                ) : (
                  <>
                    Flat — AI agents {frame.agents.rung.toLowerCase()}
                    {frame.agents.decision
                      ? ` · last: ${frame.agents.decision}`
                      : ""}
                  </>
                )}
                <br />
                Trades today {frame.agents.trades_today}
              </div>
            ) : pos.length === 0 ? (
              <div>
                Flat
                {eng?.blocking
                  ? ` — ${eng.blocking}`
                  : eng
                    ? ""
                    : " — agents status unavailable"}
              </div>
            ) : (
              pos.map((p) => (
                <div key={p.group_id ?? p.symbol}>
                  <b>{p.mode}</b> · BUY {p.symbol} ×{p.lots} · entry ₹
                  {fmt(p.entry)} · now ₹{fmt(p.mark)} · {fmt(p.open_r)}R
                  <br />
                  Stop {fmt(p.stop_underlying)} (₹{fmt(p.stop_premium)}) ·{" "}
                  {p.strategy_id}
                </div>
              ))
            )}
          </div>
          <div className="card ladder">
            <DeskFail frame={frame} desk="orderbook" />
            {eod?.orderbook ? (
              <OrderbookLadder eod={eod} />
            ) : (
              <div className="eod-side">
                <b>Session {eod?.session?.date ?? "—"}</b>
                <div>
                  VWAP {num(eod?.indicators?.vwap)} · σ{" "}
                  {num(eod?.indicators?.vwap_stddev)}
                </div>
                <div>
                  High {num(eod?.indicators?.high)} · Low{" "}
                  {num(eod?.indicators?.low)} · Close{" "}
                  {num(eod?.indicators?.close)}
                </div>
                <div>
                  Volume {num(eod?.indicators?.total_volume, 0)} · tier{" "}
                  {eod?.indicators?.tier ?? "—"}
                </div>
                <EodLadder eod={eod} />
              </div>
            )}
          </div>
        </div>
        <div className="bottom-left">
          <div className="terminal card">
            {lines.length === 0 ? (
              <div className="t-line muted">
                {eng || eod?.live
                  ? "No events yet — only state changes print (UI_SPEC §1.4)."
                  : `Engine not running — the terminal fills when it starts. Recorder ${frame?.recorder.active ? "recording" : "idle"}.`}
              </div>
            ) : (
              // newest lines only, so the panel never needs a scrollbar; the full event log is on the
              // Journal and IT Desk pages
              lines.slice(-40).map((l, i) => (
                <div
                  key={`${l.ts}-${String(i)}`}
                  className={`t-line ${(l.severity ?? "INFO").toLowerCase()}`}
                >
                  {new Date(new Date(l.ts).getTime() + 330 * 60_000)
                    .toISOString()
                    .slice(11, 19)}{" "}
                  [{l.mode ?? "—"}] {l.category} {l.message}
                </div>
              ))
            )}
          </div>
          <SessionCard eod={eod} />
        </div>
        <div className="card network">
          <AgentNetwork
            rung={eng?.rung ?? frame?.agents?.rung ?? "STOPPED"}
            desks={eng?.desks ?? dataRings(frame)}
          />
        </div>
        <div className="card ag-card">
          <SrZones eod={eod} />
          <AgentsPanel data={frame?.data ?? null} />
        </div>
      </div>
    </div>
  );
}
