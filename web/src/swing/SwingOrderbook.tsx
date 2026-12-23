import { big, fmt, useSwingPoll, type SwingObBody } from "./useSwing";

/** A watchlist stock's order-book picture for its latest stored session (owner 2026-12-21 13:55;
 *  tools/swing_archive.py): order flow (aggressive buy / sell, delta), book imbalance I1–I50 and OFI, spread and
 *  top-5 depth, the price rows with big orders, icebergs, absorption and cancellations, and the absorption events,
 *  stacked-imbalance clusters, trap zones and order-book signals of the day. */
export function SwingOrderbook({ name }: { name: string }): React.JSX.Element {
  const [b, err] = useSwingPoll<SwingObBody>(
    `/api/swing/orderbook?u=${encodeURIComponent(name)}`,
    300_000,
  );
  const s = b?.summary;
  const f = b?.flow;
  const list = (
    items: readonly Record<string, unknown>[] | undefined,
    title: string,
  ): React.JSX.Element => (
    <div className="sob-list">
      <h4>
        {title} ({String(items?.length ?? 0)})
      </h4>
      {(items ?? []).slice(0, 12).map((it, k) => (
        <div key={k} className="sob-item">
          {[
            "side",
            "price",
            "band",
            "low",
            "high",
            "concept",
            "primitive",
            "state",
            "confidence",
          ]
            .filter((x) => it[x] !== undefined && it[x] !== null)
            .map(
              (x) =>
                `${x} ${typeof it[x] === "number" ? fmt(it[x], 2) : JSON.stringify(it[x])}`,
            )
            .join(" · ") || JSON.stringify(it).slice(0, 140)}
        </div>
      ))}
    </div>
  );
  return (
    <div className="swing-ob">
      <div className="sob-head">
        <b>{name} order book</b>
        <span className="muted">
          {b?.session_date
            ? `session ${b.session_date} · ${b.symbol ?? ""} · ${
                (s as { data_tier?: string } | undefined)?.data_tier === "L1"
                  ? "Tier B: no TBT depth (Prime allows 15 symbols) — order flow from the data socket, level-1 spread and imbalance only"
                  : "50-level TBT replay"
              }`
            : "no stored session yet: the first order-book picture is written after the next session"}
        </span>
      </div>
      {err ? <div className="sob-msg">order book: {err}</div> : null}
      {s ? (
        <div className="sob-grid">
          <div className="sob-card">
            <h4>Order flow</h4>
            {f ? (
              <>
                <div>
                  Volume {big(f.volume)} · bought at ask {big(f.buy)} · sold at
                  bid {big(f.sell)} · unclassified {big(f.uncl)}
                </div>
                <div className={f.delta >= 0 ? "up" : "down"}>
                  Delta {big(f.delta)} (
                  {f.volume ? ((f.delta / f.volume) * 100).toFixed(1) : "—"}% of
                  volume)
                </div>
              </>
            ) : (
              <div className="muted">no classified prints</div>
            )}
            <div>
              Spread {fmt(s.spread_ticks_median, 0)} ticks · top-5 depth ₹
              {big(s.depth5_value_median)} · OFI (3 levels){" "}
              {s.ofi_depth3 ? big(s.ofi_depth3.sum) : "—"}
            </div>
          </div>
          <div className="sob-card">
            <h4>Book imbalance (day)</h4>
            <table>
              <thead>
                <tr>
                  <th />
                  <th>mean</th>
                  <th>bid-heavy</th>
                  <th>ask-heavy</th>
                </tr>
              </thead>
              <tbody>
                {["I1", "I5", "I10", "I20", "I50"].map((k) => {
                  const v = s.imbalance[k];
                  return (
                    <tr key={k}>
                      <td>{k}</td>
                      <td className={v && v.mean >= 0 ? "up" : "down"}>
                        {fmt(v?.mean, 3)}
                      </td>
                      <td>{v ? `${(v.buy_share * 100).toFixed(0)}%` : "—"}</td>
                      <td>{v ? `${(v.sell_share * 100).toFixed(0)}%` : "—"}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <div className="sob-card wide">
            <h4>Price rows: big orders, icebergs, absorption, cancellations</h4>
            <table>
              <thead>
                <tr>
                  <th>price</th>
                  <th>big</th>
                  <th>iceberg</th>
                  <th>absorbed</th>
                  <th>cancelled lots</th>
                  <th>pulled</th>
                  <th>max resting lots</th>
                </tr>
              </thead>
              <tbody>
                {s.rows.slice(0, 20).map((r) => (
                  <tr key={r.price}>
                    <td>{fmt(r.price)}</td>
                    <td>{r.big || ""}</td>
                    <td>{r.iceberg ? r.iceberg.toFixed(2) : ""}</td>
                    <td>{r.absorbed || ""}</td>
                    <td>{r.cancelled ? fmt(r.cancelled, 0) : ""}</td>
                    <td>{r.pulled ? fmt(r.pulled, 0) : ""}</td>
                    <td>{fmt(r.resting_max, 0)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {list(s.absorption, "Absorption events")}
          {list(s.clusters, "Stacked-imbalance clusters")}
          {list(s.trap_zones, "Trap zones")}
          {list(s.signals, "Order-book signals")}
        </div>
      ) : null}
    </div>
  );
}
