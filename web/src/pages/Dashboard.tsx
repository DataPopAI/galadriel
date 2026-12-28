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
import { Watchlist } from "../swing/Watchlist";
import { SwingChart } from "../swing/SwingChart";
import { SwingOptions } from "../swing/SwingOptions";
import { SwingOrderbook } from "../swing/SwingOrderbook";
import { SwingFavourableCard } from "../swing/SwingFavourable";
import { SwingPicks } from "../swing/SwingPicks";

const SEL_KEY = "galadriel.swing.selected";

function loadSel(): string {
  try {
    return window.localStorage.getItem(SEL_KEY) ?? "NIFTY";
  } catch {
    return "NIFTY";
  }
}

/**
 * UI_SPEC §1: legend + stats strip, footprint chart, position card, ladder strip, terminal and the agent
 * network. Every cell shows "—" with a reason when its value is null; nothing is simulated (M11).
 * The footprint chart and ladder render from the engine snapshot once Phase 10's engine publishes it.
 */

/** CVD_QUALITY_LOW greys the CVD cells; POC/VAH/VAL are hollow while the profile is still developing (UI_SPEC §1.0). */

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
  // owner 2026-12-21 13:55: a swing-trading watchlist; the selected stock drives the chart, options and order book
  // ("NIFTY" keeps the intraday Nifty view)
  const [sel, setSel] = useState<string>(loadSel);
  const pick = (n: string): void => {
    setSel(n);
    try {
      window.localStorage.setItem(SEL_KEY, n);
    } catch {
      /* a private window: the choice lasts this page only */
    }
  };
  const nifty = sel === "NIFTY";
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
      <div className="main-grid swing">
        <div className="chart card">
          {!nifty ? (
            <SwingChart key={sel} name={sel} />
          ) : eng ? (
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
        {/* owner 2026-12-25 13:20: the chart on top, the S/R setup cards directly below it */}
        {/* owner 2026-12-28: one block or the other, never both — `hidden` lost to .lt-cards' display: grid, so the
            Nifty cards were drawn over the stock's card in the same grid cell */}
        {!nifty ? (
          <div className="lt-cards grid-cards single">
            <SwingFavourableCard key={`sf-${sel}`} name={sel} />
          </div>
        ) : (
          <div className="lt-cards grid-cards">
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
        )}
        <div className="card opt-card">
          {!nifty ? (
            <>
              <SwingPicks key={`sp-${sel}`} name={sel} />
              <SwingOptions key={`so-${sel}`} name={sel} />
            </>
          ) : eod?.session ? (
            <OptionsPanel
              key={`opt-${eod.session.date}`}
              date={eod.session.date}
            />
          ) : null}
        </div>
        <div className="card wl-card">
          <Watchlist selected={sel} onSelect={pick} />
          {nifty ? <PositionCard ag={agents.ag} /> : null}
        </div>
        {/* owner 2026-12-21 13:55: the order book moved below the chart and options */}
        <div className="card ladder ob-row">
          {!nifty ? (
            <SwingOrderbook key={`sob-${sel}`} name={sel} />
          ) : (
            <>
              <DeskFail frame={frame} desk="orderbook" />
              {eod?.orderbook ? (
                <OrderbookLadder eod={eod} />
              ) : (
                <div className="eod-side">
                  <EodLadder eod={eod} />
                </div>
              )}
            </>
          )}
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
