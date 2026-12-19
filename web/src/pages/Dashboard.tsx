import { OptionsPanel } from "../components/OptionsPanel";
import type { Frame } from "../types";
import { PositionCard, useAgents } from "../components/TradingSystem";
import { useEffect, useRef, useState } from "react";
import { EodLadder } from "../eod/EodLadder";
import { EodChart } from "../eod/EodChart";
import { OrderbookLadder } from "../eod/OrderbookLadder";
import type { Eod } from "../eod/useEod";
import { EodBanner } from "./EodPages";
import { BattleFavourableCard, BattleLevelsCard } from "../components/Battle";
import { FavourableCard, LevelsCard } from "../components/LevelTouch";

/**
 * UI_SPEC §1: legend + stats strip, footprint chart, position card, ladder strip, terminal and the agent
 * network. Every cell shows "—" with a reason when its value is null; nothing is simulated (M11).
 * The footprint chart and ladder render from the engine snapshot once Phase 10's engine publishes it.
 */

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
      {/* owner 2026-12-17: the Imb / Flow / CVD / POC / VA / magnet strip is replaced by the support / resistance
          touch cards (engine/ind/touch_analysis.py): every level's touches and winner, and the favourable options */}
      {/* owner 2026-12-19 23:13: the legend, session card, agent network, trading-system panel and S/R
          commentary were removed; the dashboard keeps the S/R touch and favourable-options cards, the chart,
          the options chain, the open position, the order book and the terminal */}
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
          {/* the open paper position (S/R battle signals, owner 2026-12-19 23:13): the supervisor's plan */}
          <PositionCard ag={agents.ag} />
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
        </div>
      </div>
    </div>
  );
}
