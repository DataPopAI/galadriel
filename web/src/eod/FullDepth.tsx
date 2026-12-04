import { useEffect, useRef } from "react";
import type { ObLevel, ObSnap } from "./useEod";

/**
 * Every native level of the 50-deep TBT book, one row per price (owner 2026-12-04: "display the full
 * orderbook ladder"): 50 asks above the spread, 50 bids below, best prices meeting in the middle.
 * Columns: bid orders · bid lots (bar) · price · ask lots (bar) · ask orders · executed · pulled (est.).
 * ♛ iceberg score ≥ ICE_CONF_MIN; ⛨ absorbed; ▶ last price. Rows keep their price order, so the table
 * does not jump; it scrolls itself to the spread only when first shown or on Center.
 */

const f = (v: number | null | undefined, dp = 0): string =>
  v === null || v === undefined
    ? "—"
    : v.toLocaleString("en-IN", {
        maximumFractionDigits: dp,
        minimumFractionDigits: dp,
      });

export function FullDepth({
  ob,
  last,
  centerTick,
}: {
  ob: ObSnap;
  last: number | null;
  centerTick: number;
}): React.JSX.Element {
  const lv = ob.per_level ?? [];
  const asks = lv
    .filter((x) => x.side === "ASK")
    .sort((a, b) => b.price - a.price);
  const bids = lv
    .filter((x) => x.side === "BID")
    .sort((a, b) => b.price - a.price);
  const vmax = Math.max(1, ...lv.map((x) => x.lots));
  const absorbed = new Set(
    (ob.absorption ?? []).map((a) => Math.round(a.price * 100)),
  );
  const spreadRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    spreadRef.current?.scrollIntoView({ block: "center" });
  }, [centerTick]);
  const lastAt = (p: number): boolean =>
    last !== null && Math.abs(last - p) < 0.025;

  const row = (x: ObLevel): React.JSX.Element => {
    const w = `${String(Math.sqrt(x.lots / vmax) * 100)}%`;
    const ice = x.iceberg_score !== null && x.iceberg_score >= ob.ice_conf_min;
    const isBid = x.side === "BID";
    const tip = [
      `${isBid ? "Bid" : "Ask"} ${f(x.price, 2)}: ${f(x.lots, 1)} lots in ${f(x.orders)} orders`,
      `added ${f(x.added, 1)} · ${isBid ? "sold into" : "bought from"} ${f(x.executed, 1)} · pulled ≈${f(x.cancelled_lots, 1)} lots (${f(x.pulled)} orders, estimated) over ${f(ob.row_window_sec)} s`,
      x.iceberg_score !== null
        ? `probable iceberg score ${x.iceberg_score.toFixed(2)}`
        : "",
    ]
      .filter(Boolean)
      .join("\n");
    const bar = (
      <div className={`fd-bar ${isBid ? "bid" : "ask"}`}>
        <i style={{ width: w }} />
        <span>
          {ice ? "♛ " : ""}
          {f(x.lots, x.lots < 10 ? 1 : 0)}
        </span>
      </div>
    );
    return (
      <div
        key={`${x.side}${String(x.price)}`}
        className={`fd-row ${isBid ? "bid" : "ask"}${lastAt(x.price) ? " last" : ""}`}
        title={tip}
      >
        <span className="fd-o">{isBid ? f(x.orders) : ""}</span>
        {isBid ? bar : <div />}
        <span className="fd-px">
          {lastAt(x.price) ? "▶ " : ""}
          {f(x.price, 2)}
          {absorbed.has(Math.round(x.price * 100)) ? " ⛨" : ""}
        </span>
        {isBid ? <div /> : bar}
        <span className="fd-o">{isBid ? "" : f(x.orders)}</span>
        <span className="fd-x">{x.executed > 0 ? f(x.executed, 1) : ""}</span>
        <span className="fd-x pull">
          {x.cancelled_lots > 0 ? f(x.cancelled_lots, 1) : ""}
        </span>
      </div>
    );
  };
  const spread =
    ob.best_ask !== null && ob.best_bid !== null
      ? ob.best_ask - ob.best_bid
      : null;
  return (
    <div className="fd">
      <div className="fd-row fd-head">
        <span>Ord</span>
        <span>Bid lots</span>
        <span>Price</span>
        <span>Ask lots</span>
        <span>Ord</span>
        <span>Exec</span>
        <span>Pulled</span>
      </div>
      <div className="fd-body">
        {asks.map(row)}
        <div ref={spreadRef} className="fd-spread">
          spread {f(spread, 2)} · last {f(last, 2)} · {asks.length} asks /{" "}
          {bids.length} bids
        </div>
        {bids.map(row)}
      </div>
    </div>
  );
}
