import type { Eod } from "./useEod";
import { num } from "./useEod";

/**
 * Orderflow ladder for the archived session: executed volume per 5-pt price row (bought at the ask / sold at
 * the bid / unclassified), from the footprint archive. Resting depth is live-only (Orderbook §6.2) and is not
 * archived, so this ladder shows traded volume, not the book. Rows inside a merged S/R zone are tinted; the
 * session POC is marked. Naked POCs from earlier sessions are listed under the ladder.
 */
export function EodLadder({ eod }: { eod: Eod | null }): React.JSX.Element {
  const rows = [...(eod?.ladder ?? [])].sort((a, b) => b.price - a.price);
  const zones = (eod?.levels ?? []).slice(0, 6);
  const poc = eod?.indicators?.poc ?? null;
  const vmax = Math.max(1, ...rows.map((r) => Math.max(r.bought, r.sold)));
  const zoneOf = (p: number): string => {
    const z = zones.find((zz) => p + 5 > zz.low - 0.01 && p < zz.high + 0.01);
    return z ? (z.role === "RESISTANCE" ? " in-res" : " in-sup") : "";
  };
  const bk = eod?.book;
  const qmax = Math.max(
    1,
    ...(bk ? [...bk.bids, ...bk.asks].map((x) => x.qty) : [1]),
  );
  return (
    <div className="eod-ladder">
      {bk ? (
        <div className="book">
          <b>Resting order book {bk.valid ? "" : "(resyncing)"}</b>
          {[...bk.asks].reverse().map((a) => (
            <div
              key={`a${String(a.price)}`}
              className="book-row"
              title={`${String(a.orders)} orders`}
            >
              <span />
              <span className="px">{num(a.price, 1)}</span>
              <span className="q ask">
                <i style={{ width: `${String((a.qty / qmax) * 100)}%` }} />
                {num(a.qty, 0)}
              </span>
            </div>
          ))}
          {bk.bids.map((b) => (
            <div
              key={`b${String(b.price)}`}
              className="book-row"
              title={`${String(b.orders)} orders`}
            >
              <span className="q bid">
                <i style={{ width: `${String((b.qty / qmax) * 100)}%` }} />
                {num(b.qty, 0)}
              </span>
              <span className="px">{num(b.price, 1)}</span>
              <span />
            </div>
          ))}
        </div>
      ) : null}
      <div className="ladder-head">
        <span>Sold (bid)</span>
        <span>Price</span>
        <span>Bought (ask)</span>
        <span>Δ</span>
      </div>
      {rows.length === 0 ? (
        <div className="muted">
          No footprint archived for {eod?.session?.date ?? "—"} (candle-only
          session) — ladder needs tick data.
        </div>
      ) : (
        <div className="ladder-rows">
          {rows.map((r) => {
            const d = r.bought - r.sold;
            const isPoc = poc !== null && poc >= r.price && poc < r.price + 5;
            return (
              <div
                key={r.price}
                className={`ladder-row${zoneOf(r.price)}${isPoc ? " poc" : ""}`}
                title={`${num(r.price, 1)}–${num(r.price + 5, 1)} · bought ${num(r.bought, 0)} · sold ${num(r.sold, 0)} · uncl ${num(r.uncl, 0)} · Δ ${num(d, 0)}`}
              >
                <span className="cell sell">
                  <i style={{ width: `${String((r.sold / vmax) * 100)}%` }} />
                  {num(r.sold, 0)}
                </span>
                <span className="cell px">{num(r.price, 0)}</span>
                <span className="cell buy">
                  <i style={{ width: `${String((r.bought / vmax) * 100)}%` }} />
                  {num(r.bought, 0)}
                </span>
                <span className={`cell d ${d >= 0 ? "up" : "down"}`}>
                  {d > 0 ? "+" : ""}
                  {num(d, 0)}
                </span>
              </div>
            );
          })}
        </div>
      )}
      <div className="muted ladder-foot">
        Executed volume per 5 pts
        {bk ? " · resting book above is live" : " · resting depth is live-only"}
      </div>
      <b>Naked POCs</b>
      {(eod?.naked_pocs ?? []).length === 0 ? (
        <div className="muted">none</div>
      ) : (
        eod?.naked_pocs.map((n) => (
          <div key={n.origin}>
            {num(n.price)} <span className="muted">({n.origin})</span>
          </div>
        ))
      )}
    </div>
  );
}
