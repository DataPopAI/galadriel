import { OptionsPanel } from "../components/OptionsPanel";
import type { DeskHealth, Frame } from "../types";
import { AgentNetwork } from "../components/AgentNetwork";
import { TradingSystemPanel, useAgents } from "../components/TradingSystem";
import { useEffect, useRef, useState } from "react";
import { EodLadder } from "../eod/EodLadder";
import { EodChart } from "../eod/EodChart";
import { OrderbookLadder } from "../eod/OrderbookLadder";
import { num, type Eod } from "../eod/useEod";
import { EodBanner } from "./EodPages";
import { BattleFavourableCard, BattleLevelsCard } from "../components/Battle";
import { FavourableCard, LevelsCard } from "../components/LevelTouch";
import { SrCommentary } from "../components/SrCommentary";

/**
 * UI_SPEC §1: legend + stats strip, footprint chart, position card, ladder strip, terminal and the agent
 * network. Every cell shows "—" with a reason when its value is null; nothing is simulated (M11).
 * The footprint chart and ladder render from the engine snapshot once Phase 10's engine publishes it.
 */

function fmt(v: number | string | null | undefined): string {
  if (v === null || v === undefined) return "—";
  if (typeof v === "number")
    return Math.abs(v) >= 1000
      ? v.toLocaleString("en-IN", { maximumFractionDigits: 2 })
      : v.toFixed(2);
  return v;
}

/** CVD_QUALITY_LOW greys the CVD cells; POC/VAH/VAL are hollow while the profile is still developing (UI_SPEC §1.0). */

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
  const agents = useAgents();
  const pos = eng?.positions ?? [];
  const lines = eng?.terminal ?? eod?.terminal ?? [];
  // the terminal has a fixed height (owner 2026-12-12 10:18) and scrolls inside: it follows the newest line
  // unless the owner has scrolled up to read
  const termRef = useRef<HTMLDivElement>(null);
  const lastLine = lines.at(-1)?.ts;
  useEffect(() => {
    const el = termRef.current;
    if (!el) return;
    if (el.scrollHeight - el.scrollTop - el.clientHeight < 60)
      el.scrollTop = el.scrollHeight;
  }, [lastLine, lines.length]);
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
      {/* owner 2026-12-17: the Imb / Flow / CVD / POC / VA / magnet strip is replaced by the support / resistance
          touch cards (engine/ind/touch_analysis.py): every level's touches and winner, and the favourable options */}
      <div className="lt-cards">
        {eod?.battle ? (
          <>
            <BattleLevelsCard b={eod.battle} tc={eod.touches} />
            <BattleFavourableCard b={eod.battle} />
          </>
        ) : (
          <>
            <LevelsCard tc={eod?.touches} />
            <FavourableCard tc={eod?.touches} />
          </>
        )}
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
        <div className="card opt-card">
          {eod?.session ? (
            <OptionsPanel
              key={`opt-${eod.session.date}`}
              date={eod.session.date}
            />
          ) : null}
        </div>
        <div className="right-col">
          {eng && pos.length > 0 ? (
            <div className="card position">
              {pos.map((p) => (
                <div key={p.group_id ?? p.symbol}>
                  <b>{p.mode}</b> · BUY {p.symbol} ×{p.lots} · entry ₹
                  {fmt(p.entry)} · now ₹{fmt(p.mark)} · {fmt(p.open_r)}R
                  <br />
                  Stop {fmt(p.stop_underlying)} (₹{fmt(p.stop_premium)}) ·{" "}
                  {p.strategy_id}
                </div>
              ))}
            </div>
          ) : null}
          {/* owner 2026-12-17 13:12: the position card's box shows the S/R levels commentary */}
          <SrCommentary eod={eod} />
          <div className="card ladder">
            <DeskFail frame={frame} desk="orderbook" />
            {eod?.orderbook ? (
              <OrderbookLadder eod={eod} />
            ) : (
              <div className="eod-side">
                {/* the session's numbers are on the session card below; here only the archived ladder */}
                <EodLadder eod={eod} />
              </div>
            )}
          </div>
        </div>
        <div className="bottom-left">
          <div className="terminal card" ref={termRef}>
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
            marketOpen={frame?.data?.phase === "OPEN"}
            desks={
              eng?.desks ?? {
                ...dataRings(frame),
                ...(agents.ag?.orchestrator
                  ? {
                      Supervisor: {
                        status: agents.ag.orchestrator.supervisor_error
                          ? "FAULT"
                          : "OK",
                      },
                    }
                  : {}),
              }
            }
          />
        </div>
        <div className="card ag-card">
          <TradingSystemPanel
            eod={eod}
            ag={agents.ag}
            stale={agents.stale}
            data={frame?.data ?? null}
          />
        </div>
      </div>
    </div>
  );
}
