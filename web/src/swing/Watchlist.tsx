import { useSwingPoll, type WatchStock } from "./useSwing";

/** The swing watchlist (owner 2026-12-21 13:55): one row per stock with only its liquidity meter (High / Medium /
 *  Low, graded daily after the session from futures turnover, spread and top-5 depth); hover for the reason.
 *  "NIFTY (intraday)" opens the previous intraday view. Clicking a row loads its chart, options and order book. */
export function Watchlist({
  selected,
  onSelect,
}: {
  selected: string;
  onSelect: (name: string) => void;
}): React.JSX.Element {
  const [body, err] = useSwingPoll<{ stocks: WatchStock[] }>(
    "/api/swing/watchlist",
    300_000,
  );
  const stocks = body?.stocks ?? [];
  return (
    <div className="watchlist">
      <div className="wl-head">
        <span>Watchlist</span>
        <span className="muted">liquidity</span>
      </div>
      <button
        type="button"
        className={`wl-row nifty${selected === "NIFTY" ? " sel" : ""}`}
        onClick={() => {
          onSelect("NIFTY");
        }}
      >
        <span className="wl-name">NIFTY (intraday)</span>
        <span className="muted">index view</span>
      </button>
      {err ? <div className="wl-err">watchlist: {err}</div> : null}
      {body === null && !err ? (
        <div className="muted wl-err">loading…</div>
      ) : null}
      {stocks.map((s) => {
        const g = s.liquidity;
        const lvl = g === "HIGH" ? 3 : g === "MEDIUM" ? 2 : g === "LOW" ? 1 : 0;
        return (
          <button
            type="button"
            key={s.name}
            className={`wl-row${selected === s.name ? " sel" : ""}`}
            onClick={() => {
              onSelect(s.name);
            }}
            title={
              g
                ? `Liquidity ${g} (${s.liquidity_date ?? ""}): ${s.liquidity_why ?? ""}`
                : "Liquidity not graded yet: the first grade is written after the session's store"
            }
          >
            <span className="wl-name">{s.name}</span>
            <span
              className={`liq-meter l${String(lvl)}`}
              aria-label={`liquidity ${g ?? "unknown"}`}
            >
              <i />
              <i />
              <i />
              <b>{g ? `${g.slice(0, 1)}${g.slice(1).toLowerCase()}` : "—"}</b>
            </span>
          </button>
        );
      })}
    </div>
  );
}
