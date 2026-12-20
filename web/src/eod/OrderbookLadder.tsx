import { fx } from "../components/Battle";
import { useMemo, useState } from "react";
import { DEPTH_STEPS, FullDepth, type DepthStep } from "./FullDepth";
import type { Eod, ObRow } from "./useEod";

/**
 * The live Orderbook ladder, Orderbook §4 / §9 / §11 (owner request 2026-12-03: "as the orderflow desk UI").
 *
 * Static rows   ROWS_PER_SIDE (11) 5-pt rows above and below an anchor. The anchor moves only when the last
 *               price enters the outer RECENTER_EDGE_PCT (20 %) of the ladder, or on Center — the ladder never
 *               scrolls with price; candles move, the ladder does not (§10).
 * Bars          bids grow left, asks grow right from the price column: the RESTING lots in the side colour,
 *               √ scale against the largest visible resting row (switchable to linear / log). Pulled
 *               (cancelled, *estimated*) lots of the row window are a thin yellow strip under the bar on their
 *               own scale, with a gold bubble sized by pulled lots (owner 2026-12-07: pulled lots, many times
 *               the resting size, filled every bar). ♛ inside the bar when the iceberg score ≥ ICE_CONF_MIN.
 * Tag columns   Big Buyers / Big Sellers · "N sold" (bid rows) / "N bought" (ask rows) in lots executed over
 *               the row window · "N pulled" (orders, from the feed's order count; estimated).
 * Markers       last-price band and arrow; POC / VAH / VAL accent dots; buy / sell magnet dots; stacked-
 *               imbalance stripe; absorption ⛨ (ABSORBED_AT_<price>). Rows outside the visible depth are
 *               hatched "no depth data", never zero. Pulled activity is display only — never a signal.
 */

type Scale = "SQRT" | "LINEAR" | "LOG";

const fmtL = (v: number | null | undefined, dp = 0): string =>
  v === null || v === undefined
    ? "—"
    : v.toLocaleString("en-IN", {
        maximumFractionDigits: dp,
        minimumFractionDigits: 0,
      });

/** Rows at another price step: ≥ B by merging the desk's B-point rows (every metric kept); < B from the
 *  native 50-level book (resting lots and orders only — the §9.1 window metrics exist per B-point row). */
function rowsAt(eod: Eod, step: number, B: number, lot: number): ObRow[] {
  const ob = eod.orderbook;
  if (!ob) return [];
  if (ob.per_level && ob.per_level.length > 0)
    return levelsAt(ob.per_level, ob.per_row ?? [], step, B);
  if (step === B) return [...(ob.per_row ?? [])];
  const m = new Map<string, ObRow>();
  const key = (side: string, p: number): string =>
    `${side}:${String(Math.round(p * 100))}`;
  const put = (
    side: "BID" | "ASK",
    p: number,
    f: (r: ObRow) => ObRow,
  ): void => {
    const k = key(side, p);
    const base: ObRow = m.get(k) ?? {
      price: p,
      side,
      resting_lots: 0,
      orders: 0,
      added: step > B ? 0 : null,
      executed: 0,
      cancelled_lots: step > B ? 0 : null,
      pulled_est: step > B ? 0 : null,
      big_tag: false,
      iceberg_score: null,
      absorbed: false,
      stacking: false,
      levels: 0,
    };
    m.set(k, f(base));
  };
  if (step > B) {
    for (const r of ob.per_row ?? []) {
      const p =
        r.side === "BID"
          ? Math.floor(r.price / step) * step
          : Math.ceil(r.price / step) * step;
      put(r.side, p, (a) => ({
        ...a,
        resting_lots: a.resting_lots + r.resting_lots,
        orders: a.orders + r.orders,
        added: (a.added ?? 0) + (r.added ?? 0),
        executed: a.executed + r.executed,
        cancelled_lots: (a.cancelled_lots ?? 0) + (r.cancelled_lots ?? 0),
        pulled_est: (a.pulled_est ?? 0) + (r.pulled_est ?? 0),
        big_tag: a.big_tag || r.big_tag,
        iceberg_score:
          Math.max(a.iceberg_score ?? -1, r.iceberg_score ?? -1) < 0
            ? null
            : Math.max(a.iceberg_score ?? 0, r.iceberg_score ?? 0),
        absorbed: Boolean(a.absorbed) || Boolean(r.absorbed),
        stacking: Boolean(a.stacking) || Boolean(r.stacking),
        levels: (a.levels ?? 0) + (r.levels ?? 0),
      }));
    }
  } else {
    for (const [side, lv] of [
      ["BID", eod.book?.bids ?? []],
      ["ASK", eod.book?.asks ?? []],
    ] as const) {
      for (const q of lv) {
        const p =
          side === "BID"
            ? Math.floor(q.price / step + 1e-9) * step
            : Math.ceil(q.price / step - 1e-9) * step;
        put(side, p, (a) => ({
          ...a,
          resting_lots: a.resting_lots + q.qty / lot,
          orders: a.orders + q.orders,
          levels: (a.levels ?? 0) + 1,
        }));
      }
    }
  }
  return [...m.values()];
}

/** Every native level of the full 50-deep book, bucketed at ``step`` (bid floor, ask ceil — §3), with all
 *  §9.1 metrics; Big / absorbed / stacking come from the desk's B-point row that contains the row. */
function levelsAt(
  lv: readonly import("./useEod").ObLevel[],
  rows: readonly ObRow[],
  step: number,
  B: number,
): ObRow[] {
  const deskRow = new Map(
    rows.map((r) => [`${r.side}:${String(Math.round(r.price * 100))}`, r]),
  );
  const m = new Map<string, ObRow>();
  for (const q of lv) {
    const p =
      q.side === "BID"
        ? Math.floor(q.price / step + 1e-9) * step
        : Math.ceil(q.price / step - 1e-9) * step;
    const k = `${q.side}:${String(Math.round(p * 100))}`;
    const a: ObRow = m.get(k) ?? {
      price: p,
      side: q.side,
      resting_lots: 0,
      orders: 0,
      added: 0,
      executed: 0,
      cancelled_lots: 0,
      pulled_est: 0,
      big_tag: false,
      iceberg_score: null,
      absorbed: false,
      stacking: false,
      levels: 0,
    };
    const rb =
      q.side === "BID"
        ? Math.floor(q.price / B + 1e-9) * B
        : Math.ceil(q.price / B - 1e-9) * B;
    const dr = deskRow.get(`${q.side}:${String(Math.round(rb * 100))}`);
    m.set(k, {
      ...a,
      resting_lots: a.resting_lots + q.lots,
      orders: a.orders + q.orders,
      added: (a.added ?? 0) + q.added,
      executed: a.executed + q.executed,
      cancelled_lots: (a.cancelled_lots ?? 0) + q.cancelled_lots,
      pulled_est: (a.pulled_est ?? 0) + q.pulled,
      iceberg_score:
        q.iceberg_score === null
          ? a.iceberg_score
          : Math.max(a.iceberg_score ?? 0, q.iceberg_score),
      big_tag: a.big_tag || Boolean(dr?.big_tag),
      absorbed: Boolean(a.absorbed) || Boolean(dr?.absorbed),
      stacking: Boolean(a.stacking) || Boolean(dr?.stacking),
      levels: (a.levels ?? 0) + 1,
    });
  }
  // executions / pulls at prices that are no longer resting still belong on the ladder
  for (const r of rows) {
    const k = `${r.side}:${String(Math.round((r.side === "BID" ? Math.floor(r.price / step) * step : Math.ceil(r.price / step) * step) * 100))}`;
    if (!m.has(k) && step >= B)
      m.set(k, {
        ...r,
        price:
          r.side === "BID"
            ? Math.floor(r.price / step) * step
            : Math.ceil(r.price / step) * step,
      });
  }
  return [...m.values()];
}

export function OrderbookLadder({
  eod: liveEod,
}: {
  eod: Eod;
}): React.JSX.Element {
  const [frozen, setFrozen] = useState<Eod | null>(null);
  // owner 2026-12-04: "display the full orderbook" — every one of the 50 + 50 native levels, one row each;
  // the 5-pt rows view (owner 2026-12-03) stays one click away. The choice is remembered per browser.
  const [view, setViewState] = useState<"LEVELS" | "ROWS">(() => {
    try {
      return localStorage.getItem("obl-view") === "ROWS" ? "ROWS" : "LEVELS";
    } catch {
      return "LEVELS";
    }
  });
  const setView = (v: "LEVELS" | "ROWS"): void => {
    setViewState(v);
    try {
      localStorage.setItem("obl-view", v);
    } catch {
      /* per-browser convenience only */
    }
  };
  const [centerTick, setCenterTick] = useState(0);
  // Nifty futures: tick 0.10, so 50 levels span ~6-30 pts; 1-pt rows read best (owner 2026-12-04)
  const [dstep, setDstepState] = useState<DepthStep>(() => {
    try {
      const v = Number(localStorage.getItem("obl-step"));
      return (DEPTH_STEPS as readonly number[]).includes(v)
        ? (v as DepthStep)
        : 1;
    } catch {
      return 1;
    }
  });
  const setDstep = (v: DepthStep): void => {
    setDstepState(v);
    try {
      localStorage.setItem("obl-step", String(v));
    } catch {
      /* per-browser convenience only */
    }
  };
  const eod = frozen ?? liveEod;
  const ob = eod.orderbook;
  const deskB = ob?.bucket ?? 5;
  // owner 2026-12-03: fixed 5-point rows (25,450 · 25,455 · …), ROWS_PER_SIDE each side, static and anchored.
  // Every one of the 50 bid / 50 ask TBT levels is folded into its 5-point row (bid floor, ask ceil — §3).
  const step = deskB;
  const N = ob?.rows_per_side ?? 11;
  const lvAll = ob?.per_level ?? [];
  const bidPx = lvAll.filter((q) => q.side === "BID").map((q) => q.price);
  const askPx = lvAll.filter((q) => q.side === "ASK").map((q) => q.price);
  const lastPx =
    ob?.last_price ?? eod.live?.price ?? eod.bars.at(-1)?.c ?? null;
  const B = step;
  const edge = ob?.recenter_edge_pct ?? 0.2;
  const last = lastPx;
  const lastRow = last === null ? null : Math.floor(last / B) * B;
  const [anchor, setAnchor] = useState<number | null>(null);
  const [scale, setScale] = useState<Scale>(
    (ob?.bar_scale as Scale | undefined) ?? "SQRT",
  );
  // §4: recenter only at the outer edge. Derived during render (no effect): the anchor is replaced only
  // when the last-price row leaves the inner (1 − edge) of the ladder.
  let center = anchor;
  if (
    lastRow !== null &&
    (center === null ||
      Math.abs(lastRow - center) > (1 - edge) * N * B ||
      Math.round(center * 1e4) % Math.round(B * 1e4) !== 0)
  ) {
    center = lastRow;
    setAnchor(lastRow);
  }

  const lot = ob?.lot_size ?? 65;
  const byKey = useMemo(() => {
    const m = new Map<string, ObRow>();
    for (const r of rowsAt(eod, step, deskB, lot))
      m.set(`${r.side}:${String(Math.round(r.price * 100))}`, r);
    return m;
  }, [eod, step, deskB, lot]);
  const get = (side: "BID" | "ASK", p: number): ObRow | undefined =>
    byKey.get(`${side}:${String(Math.round(p * 100))}`);

  if (!ob || center === null) {
    return (
      <div className="placeholder">
        Orderbook ladder — waiting for the live depth feed
      </div>
    );
  }
  const prices: number[] = [];
  for (let k = N; k >= -N; k -= 1) prices.push(center + k * B);
  const lo = center - N * B;
  const hi = center + (N + 1) * B;
  const shownBid = bidPx.filter((p) => p >= lo && p < hi).length;
  const shownAsk = askPx.filter((p) => p > lo - B && p <= hi).length;
  const vis = prices
    .flatMap((p) => [get("BID", p), get("ASK", p)])
    .filter((r): r is ObRow => r !== undefined);
  // owner 2026-12-07: the bars are the RESTING book (buyers / sellers waiting), scaled on resting lots only.
  // Pulled lots over the row window are usually many times the resting size on Nifty, so drawing them in the
  // same bar filled every row with pulled orders and hid the book; they are a thin strip of their own now.
  const tot = (r: ObRow | undefined): number => (r ? r.resting_lots : 0);
  const vmax = Math.max(1, ...vis.map(tot));
  const sc = (q: number): number => {
    if (q <= 0) return 0;
    if (scale === "LINEAR") return q / vmax;
    if (scale === "LOG") return Math.log1p(q) / Math.log1p(vmax);
    return Math.sqrt(q / vmax);
  };
  const pulledMax = Math.max(1, ...vis.map((r) => r.cancelled_lots ?? 0));
  const iceMin = ob.ice_conf_min;
  const cov = ob.coverage;
  const prof = ob.profile_passthrough;
  const inRow = (v: number | null | undefined, p: number): boolean =>
    v !== null && v !== undefined && v >= p && v < p + B;
  const buyMag = ob.magnets?.buy?.price ?? null;
  const sellMag = ob.magnets?.sell?.price ?? null;
  const absorbed = new Set(
    (ob.absorption ?? []).map((a) => Math.round(a.price * 100)),
  );

  const bar = (
    r: ObRow | undefined,
    side: "BID" | "ASK",
  ): React.JSX.Element => {
    if (!r) return <div className={`lb ${side === "BID" ? "bid" : "ask"}`} />;
    const rest = r.resting_lots;
    const pull = r.cancelled_lots ?? 0;
    const wRest = sc(rest) * 100;
    const wPull = pull > 0 ? Math.sqrt(pull / pulledMax) * 100 : 0;
    const ice = r.iceberg_score !== null && r.iceberg_score >= iceMin;
    const bub = pull > 0 ? 6 + 12 * Math.sqrt(pull / pulledMax) : 0;
    const tip = [
      `${side === "BID" ? "Bid" : "Ask"} row ${fmtL(r.price, 1)} · ${String(r.levels ?? "?")} native levels`,
      `resting ${fmtL(rest, 1)} lots in ${fmtL(r.orders)} orders`,
      `added ${fmtL(r.added, 1)} · ${side === "BID" ? "sold" : "bought"} ${fmtL(r.executed, 1)} · pulled ≈${fmtL(pull, 1)} lots (${fmtL(r.pulled_est)} orders, estimated) over ${fmtL(ob.row_window_sec)} s`,
      r.iceberg_score !== null
        ? `probable iceberg score ${fx(r.iceberg_score, 2)}`
        : "",
      r.absorbed
        ? "absorption: executed ≥ ABSORB_MULT× its mean, held, replenished"
        : "",
      r.stacking ? "inside a stacked imbalance" : "",
    ]
      .filter(Boolean)
      .join("\n");
    return (
      <div className={`lb ${side === "BID" ? "bid" : "ask"}`} title={tip}>
        <div className="lb-fill" style={{ width: `${String(wRest)}%` }}>
          <span className="seg rest" style={{ width: "100%" }}>
            {ice ? <i className="crown">♛</i> : null}
          </span>
        </div>
        {/* pulled (cancelled, estimated) over the row window: a thin strip on its own scale, with its bubble */}
        {wPull > 0 ? (
          <span className="lb-pull" style={{ width: `${String(wPull)}%` }}>
            {bub > 0 ? (
              <i className="pbub" style={{ width: bub, height: bub }} />
            ) : null}
          </span>
        ) : null}
        <span className="lb-q">{fmtL(rest, rest < 10 ? 1 : 0)}</span>
      </div>
    );
  };

  return (
    <div className="obl">
      <div className="obl-head">
        <b>
          {view === "LEVELS"
            ? `TBT ${String(bidPx.length)}+${String(askPx.length)} · ${String(dstep)} pt`
            : `TBT ${String(shownBid)}/${String(bidPx.length)} · ${String(shownAsk)}/${String(askPx.length)} · ${String(B)} pt`}
          {frozen ? " · PAUSED" : ""}
        </b>
        <span className="obl-ctl">
          {DEPTH_STEPS.map((st) => (
            <button
              key={st}
              type="button"
              className={view === "LEVELS" && dstep === st ? "on" : ""}
              title={
                st === 0.1
                  ? "Every native TBT level (tick 0.10)"
                  : `All 50 + 50 levels summed into ${String(st)}-point rows`
              }
              onClick={() => {
                setView("LEVELS");
                setDstep(st);
              }}
            >
              {st}
            </button>
          ))}
          <button
            type="button"
            className={view === "ROWS" ? "on" : ""}
            title="5-point rows with the desk's window metrics (big, executed, pulled, magnets, profile marks)"
            onClick={() => {
              setView("ROWS");
            }}
          >
            Detail
          </button>
          {(["SQRT", "LINEAR", "LOG"] as const).map((s) => (
            <button
              key={s}
              type="button"
              className={scale === s ? "on" : ""}
              onClick={() => {
                setScale(s);
              }}
              title={`Bar scale: ${s.toLowerCase()}`}
            >
              {s === "SQRT" ? "√" : s === "LINEAR" ? "lin" : "log"}
            </button>
          ))}
          <button
            type="button"
            title="Center the ladder on the last price"
            onClick={() => {
              setAnchor(lastRow);
              setCenterTick((t) => t + 1);
            }}
          >
            ⌖ Center
          </button>
          <button
            type="button"
            className={frozen ? "on" : ""}
            title="Pause the ladder display (data keeps arriving; trading is unaffected)"
            onClick={() => {
              setFrozen(frozen ? null : liveEod);
            }}
          >
            {frozen ? "▶ Resume" : "⏸ Pause"}
          </button>
        </span>
      </div>
      {view === "LEVELS" ? (
        <FullDepth ob={ob} last={lastPx} centerTick={centerTick} step={dstep} />
      ) : (
        <>
          <div className="obl-cols">
            <span>Bids · resting / pulled</span>
            <span>Price</span>
            <span>Asks · resting / pulled</span>
            <span>Big</span>
            <span>Exec</span>
            <span>Pulled</span>
          </div>
          <div className="obl-rows">
            {prices.map((p) => {
              const bid = get("BID", p);
              const ask = get("ASK", p);
              const noData =
                cov.depth_low === null ||
                cov.depth_high === null ||
                p + B <= cov.depth_low ||
                p > cov.depth_high;
              const partial =
                !noData &&
                cov.depth_low !== null &&
                cov.depth_high !== null &&
                (p < cov.depth_low || p + B > cov.depth_high);
              const isLast = p === lastRow;
              const inVA =
                prof.vah !== null &&
                prof.val !== null &&
                p + B > prof.val &&
                p <= prof.vah;
              const isPoc = inRow(prof.poc, p);
              const above = lastRow !== null && p > lastRow;
              const main =
                bid && ask
                  ? bid.resting_lots >= ask.resting_lots
                    ? bid
                    : ask
                  : (bid ?? ask);
              const big = [
                bid?.big_tag ? "Big Buyers" : "",
                ask?.big_tag ? "Big Sellers" : "",
              ]
                .filter(Boolean)
                .join(" · ");
              const exec = [
                bid && bid.executed > 0
                  ? `${fmtL(bid.executed, bid.executed < 10 ? 1 : 0)} sold`
                  : "",
                ask && ask.executed > 0
                  ? `${fmtL(ask.executed, ask.executed < 10 ? 1 : 0)} bought`
                  : "",
              ]
                .filter(Boolean)
                .join(" · ");
              const pulled = (bid?.pulled_est ?? 0) + (ask?.pulled_est ?? 0);
              const marks = [
                inRow(prof.poc, p) ? (
                  <i
                    key="poc"
                    className="mk acc"
                    title={`POC ${fmtL(prof.poc, 2)}`}
                  />
                ) : null,
                inRow(prof.vah, p) ? (
                  <i
                    key="vah"
                    className="mk acc ring"
                    title={`VAH ${fmtL(prof.vah, 2)}`}
                  />
                ) : null,
                inRow(prof.val, p) ? (
                  <i
                    key="val"
                    className="mk acc ring"
                    title={`VAL ${fmtL(prof.val, 2)}`}
                  />
                ) : null,
                inRow(buyMag, p) ? (
                  <i
                    key="bm"
                    className="mk buy"
                    title={`buy magnet ${fmtL(buyMag, 2)}`}
                  />
                ) : null,
                inRow(sellMag, p) ? (
                  <i
                    key="sm"
                    className="mk sell"
                    title={`sell magnet ${fmtL(sellMag, 2)}`}
                  />
                ) : null,
              ];
              return (
                <div
                  key={p}
                  className={`obl-row${isLast ? " last" : ""}${inVA ? " va" : ""}${isPoc ? " poc" : ""}${above ? " above" : " below"}${noData ? " nodata" : ""}${partial ? " partial" : ""}${
                    main?.stacking ? " stacked" : ""
                  }`}
                  data-link={isLast ? "ladder-price" : undefined}
                >
                  {noData ? (
                    <div className="obl-nodata">no depth data</div>
                  ) : (
                    <>
                      {bar(bid, "BID")}
                      <div className="obl-px">
                        {isLast ? <span className="arrow">▶</span> : null}
                        {partial ? "≈" : ""}
                        {fmtL(p, 0)}
                        {absorbed.has(Math.round(p * 100)) ||
                        bid?.absorbed ||
                        ask?.absorbed ? (
                          <span
                            className="absorb"
                            title={`ABSORBED_AT_${String(p)}`}
                          >
                            ⛨
                          </span>
                        ) : null}
                        <span className="mks">{marks}</span>
                      </div>
                      {bar(ask, "ASK")}
                    </>
                  )}
                  <div
                    className={`obl-tag big ${bid?.big_tag ? "buy" : ask?.big_tag ? "sell" : ""}`}
                  >
                    {big}
                  </div>
                  <div className="obl-tag exec">{exec}</div>
                  <div
                    className="obl-tag pulled"
                    title="estimated from the feed's order count; display only, never a signal"
                  >
                    {pulled > 0 ? `${fmtL(pulled)} pulled` : ""}
                  </div>
                </div>
              );
            })}
          </div>
        </>
      )}
      <div className="obl-foot">
        <span>
          Bid {fmtL(ob.best_bid, 2)} · Ask {fmtL(ob.best_ask, 2)} · spread{" "}
          {fmtL(ob.spread, 2)} · micro {fmtL(ob.microprice, 2)}
        </span>
        <span>
          Last <b>{fmtL(last, 2)}</b> · depth {fmtL(cov.depth_low, 1)}–
          {fmtL(cov.depth_high, 1)} · {ob.data_state ?? "—"}
        </span>
        <span>
          OFI {fmtL(ob.imbalance?.ofi_window, 0)} / d2{" "}
          {fmtL(ob.imbalance?.ofi_depth2, 0)} / d3{" "}
          {fmtL(ob.imbalance?.ofi_depth3, 0)} · I20 {fmtL(ob.imbalance?.I20, 2)}{" "}
          · I50 {fmtL(ob.imbalance?.I50, 2)}
        </span>
        {(ob.signals ?? []).length > 0 ? (
          <span>
            Signals:{" "}
            {(ob.signals ?? [])
              .map(
                (s) =>
                  `${s.name} ${fmtL(s.price_range[0], 0)}–${fmtL(s.price_range[1], 0)}`,
              )
              .join(" · ")}
          </span>
        ) : null}
        {(ob.absorption ?? []).length > 0 ? (
          <span>
            Absorption:{" "}
            {(ob.absorption ?? [])
              .slice(-4)
              .map((a) => a.label)
              .join(" · ")}
          </span>
        ) : null}
        {(ob.trap_zones ?? []).length > 0 ? (
          <span>
            Trap zones:{" "}
            {(ob.trap_zones ?? [])
              .map(
                (z) =>
                  `${z.side} ${fmtL(z.low, 0)}–${fmtL(z.high, 0)} (${z.state})`,
              )
              .join(" · ")}
          </span>
        ) : null}
        <span className="muted">
          Pulled = resting lots that left without executing (estimated; display
          only, never a trade signal). ♛ = probable iceberg, never confirmed.
        </span>
      </div>
    </div>
  );
}
