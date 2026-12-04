import { useEffect, useRef } from "react";
import type { ObLevel, ObSnap } from "./useEod";

/**
 * Every native level of the 50-deep TBT book as a trading ladder (owner 2026-12-04, formatted "as per
 * Nifty": futures tick 0.10, lot 65). Rows at the chosen step (0.1 = native; 0.5 / 1 / 5 pts sum the
 * native levels inside them — bids floor, asks ceil, Orderbook §3); asks above the spread line, bids below.
 * Columns: bid Σlots (running total from the spread) · bid orders · bid lots bar · price · ask lots bar ·
 * ask orders · ask Σlots · executed · pulled (estimated). Prices to one decimal (Indian grouping), lots
 * whole from 10 up; the largest row per side is outlined. ♛ iceberg ≥ ICE_CONF_MIN, ⛨ absorbed,
 * ▶ last price. Rows keep price order (no jumping); the body scrolls to the spread when shown or on Center.
 */

export const DEPTH_STEPS = [0.1, 0.5, 1, 5] as const;
export type DepthStep = (typeof DEPTH_STEPS)[number];

interface Row {
  price: number;
  side: "BID" | "ASK";
  lots: number;
  orders: number;
  executed: number;
  pulled: number;
  ice: number | null;
  absorbed: boolean;
  n: number;
}

const px = (v: number | null | undefined): string =>
  v === null || v === undefined
    ? "—"
    : v.toLocaleString("en-IN", {
        minimumFractionDigits: 1,
        maximumFractionDigits: 1,
      });
const lots = (v: number): string =>
  v.toLocaleString("en-IN", { maximumFractionDigits: v < 10 ? 1 : 0 });

function fold(
  levels: readonly ObLevel[],
  step: number,
  absorbed: Set<number>,
): Row[] {
  const m = new Map<string, Row>();
  for (const x of levels) {
    const k =
      x.side === "BID"
        ? Math.floor(x.price / step + 1e-6)
        : Math.ceil(x.price / step - 1e-6);
    const price = Math.round(k * step * 100) / 100;
    const key = `${x.side}${String(price)}`;
    const r = m.get(key) ?? {
      price,
      side: x.side,
      lots: 0,
      orders: 0,
      executed: 0,
      pulled: 0,
      ice: null,
      absorbed: false,
      n: 0,
    };
    r.lots += x.lots;
    r.orders += x.orders;
    r.executed += x.executed;
    r.pulled += x.cancelled_lots;
    r.n += 1;
    if (x.iceberg_score !== null) r.ice = Math.max(r.ice ?? 0, x.iceberg_score);
    if (absorbed.has(Math.round(x.price * 100))) r.absorbed = true;
    m.set(key, r);
  }
  return [...m.values()];
}

export function FullDepth({
  ob,
  last,
  centerTick,
  step,
}: {
  ob: ObSnap;
  last: number | null;
  centerTick: number;
  step: DepthStep;
}): React.JSX.Element {
  const absorbed = new Set(
    (ob.absorption ?? []).map((a) => Math.round(a.price * 100)),
  );
  const rows = fold(ob.per_level ?? [], step, absorbed);
  const asks = rows
    .filter((x) => x.side === "ASK")
    .sort((a, b) => b.price - a.price);
  const bids = rows
    .filter((x) => x.side === "BID")
    .sort((a, b) => b.price - a.price);
  // running totals from the spread outwards
  const cum = new Map<Row, number>();
  let s = 0;
  for (const r of [...asks].reverse()) cum.set(r, (s += r.lots));
  s = 0;
  for (const r of bids) cum.set(r, (s += r.lots));
  const vmax = Math.max(1, ...rows.map((x) => x.lots));
  const askMax = Math.max(0, ...asks.map((x) => x.lots));
  const bidMax = Math.max(0, ...bids.map((x) => x.lots));
  const spreadRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    spreadRef.current?.scrollIntoView({ block: "center" });
  }, [centerTick, step]);
  // the last trade belongs to one side: at or below the best bid → bid rows, otherwise ask rows
  const lastSide: "BID" | "ASK" | null =
    last === null
      ? null
      : ob.best_bid !== null && last <= ob.best_bid + 1e-6
        ? "BID"
        : "ASK";
  const lastIn = (r: Row): boolean => {
    if (last === null || r.side !== lastSide) return false;
    if (step === 0.1) return Math.abs(last - r.price) < 0.025;
    return r.side === "BID"
      ? last >= r.price - 1e-6 && last < r.price + step - 1e-6
      : last > r.price - step + 1e-6 && last <= r.price + 1e-6;
  };

  const row = (r: Row): React.JSX.Element => {
    const isBid = r.side === "BID";
    const ice = r.ice !== null && r.ice >= ob.ice_conf_min;
    const wall = r.lots > 0 && r.lots === (isBid ? bidMax : askMax);
    const tip = [
      `${isBid ? "Bid" : "Ask"} ${px(r.price)}${step > 0.1 ? ` (${String(r.n)} native levels)` : ""}: ${lots(r.lots)} lots = ${(r.lots * (ob.lot_size || 65)).toLocaleString("en-IN", { maximumFractionDigits: 0 })} qty in ${String(r.orders)} orders`,
      `${isBid ? "sold into" : "bought from"} ${lots(r.executed)} · pulled ≈${lots(r.pulled)} lots (estimated) over ${String(ob.row_window_sec ?? "—")} s`,
      `Σ ${lots(cum.get(r) ?? 0)} lots from the spread to here`,
      r.ice !== null ? `probable iceberg score ${r.ice.toFixed(2)}` : "",
    ]
      .filter(Boolean)
      .join("\n");
    const bar = (
      <div className={`fd-bar ${isBid ? "bid" : "ask"}${wall ? " wall" : ""}`}>
        <i style={{ width: `${String(Math.sqrt(r.lots / vmax) * 100)}%` }} />
        <span>
          {ice ? "♛ " : ""}
          {lots(r.lots)}
        </span>
      </div>
    );
    const c = <span className="fd-c">{lots(cum.get(r) ?? 0)}</span>;
    return (
      <div
        key={`${r.side}${String(r.price)}`}
        className={`fd-row ${isBid ? "bid" : "ask"}${lastIn(r) ? " last" : ""}`}
        title={tip}
      >
        {isBid ? c : <span />}
        <span className="fd-o">{isBid ? r.orders : ""}</span>
        {isBid ? bar : <div />}
        <span className="fd-px">
          {lastIn(r) ? "▶ " : ""}
          {px(r.price)}
          {r.absorbed ? " ⛨" : ""}
        </span>
        {isBid ? <div /> : bar}
        <span className="fd-o">{isBid ? "" : r.orders}</span>
        {isBid ? <span /> : c}
        <span className="fd-x">{r.executed > 0 ? lots(r.executed) : ""}</span>
        <span className="fd-x pull">{r.pulled > 0 ? lots(r.pulled) : ""}</span>
      </div>
    );
  };
  const spread =
    ob.best_ask !== null && ob.best_bid !== null
      ? ob.best_ask - ob.best_bid
      : null;
  const reach = (xs: Row[]): string =>
    xs.length
      ? `${(Math.max(...xs.map((x) => x.price)) - Math.min(...xs.map((x) => x.price))).toFixed(1)} pts`
      : "—";
  return (
    <div className="fd">
      <div className="fd-row fd-head">
        <span>Σ</span>
        <span>Ord</span>
        <span>Bid lots</span>
        <span>Price</span>
        <span>Ask lots</span>
        <span>Ord</span>
        <span>Σ</span>
        <span>Exec</span>
        <span>Pulled</span>
      </div>
      <div className="fd-body">
        {asks.map(row)}
        <div ref={spreadRef} className="fd-spread">
          bid {px(ob.best_bid)} · ask {px(ob.best_ask)} · spread{" "}
          {spread === null ? "—" : spread.toFixed(2)} · last {px(last)} · asks
          reach {reach(asks)}, bids {reach(bids)}
        </div>
        {bids.map(row)}
      </div>
    </div>
  );
}
