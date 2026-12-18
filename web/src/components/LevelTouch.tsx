export type TouchFactors = Readonly<Record<string, number>>;
export interface Touch {
  readonly level_id: string;
  readonly level: number;
  readonly band: readonly [number, number];
  readonly role: string;
  readonly level_state?: string;
  readonly t: string;
  readonly start: number;
  readonly approach: string;
  /** WICK · BODY_ON_LEVEL · CROSS · NEAR (owner 2026-12-17 08:45: bodies lying on the level count too). */
  readonly touch_type?: string;
  readonly outcome: string;
  readonly rejected: boolean;
  readonly winner: "BUYERS" | "SELLERS";
  readonly marginal: boolean;
  /** Price action, order flow and positioning point opposite ways (owner 2026-12-17 13:29). */
  readonly contested?: boolean;
  readonly groups?: Readonly<Record<string, number | null>>;
  readonly score: number;
  readonly S: number;
  readonly coverage: number;
  readonly factors: TouchFactors;
  readonly weights: TouchFactors;
  readonly candle: {
    o: number;
    h: number;
    l: number;
    c: number;
    volume: number;
    delta: number | null;
    delta_pct: number | null;
    delta_z: number | null;
    relative_volume: number | null;
    volume_vs_previous_touch: string | null;
    previous_touch_volume?: number | null;
    wicks: { lower: number; upper: number };
  };
  readonly footprint: {
    sold_at_bid_in_band: number;
    bought_at_ask_in_band: number;
    aggression: number | null;
    absorption: boolean;
  };
  readonly orderbook: { imbalance_l5_mean: number | null; samples: number };
  readonly options: {
    buildup: readonly {
      strike: number;
      type: string;
      premium_change: number;
      oi_change: number;
      pattern: string;
      meaning: string;
    }[];
    writers: Writers | null;
  };
  readonly futures: {
    price_change: number;
    oi_change: number;
    pattern: string;
  } | null;
  readonly profile: {
    near: readonly string[];
    poc?: number | null;
    vah?: number | null;
    val?: number | null;
  };
  readonly notes: readonly string[];
}
export interface Writers {
  readonly strikes: readonly number[];
  readonly state: string;
  readonly lean: number;
  readonly put_oi_added_winning: number;
  readonly call_oi_added_winning: number;
  readonly gamma_oi: number;
  readonly delta_weighted_oi_change: number;
  readonly since?: string | null;
}
export interface LevelRow {
  readonly id: string;
  readonly label: string;
  readonly drawn?: boolean;
  readonly price: number;
  readonly low: number;
  readonly high: number;
  readonly role: string;
  readonly state?: string;
  readonly flips: number;
  readonly flipped: boolean;
  readonly touches: number;
  readonly buyers_won: number;
  readonly sellers_won: number;
  readonly dominant: string;
  readonly score: number | null;
  readonly last_winner: string | null;
  readonly last_rejected: boolean | null;
  readonly delta_since_first_touch: number | null;
  readonly first_touch?: string | null;
  readonly hold_probability: number;
  readonly live: { winner: string; score: number; outcome: string } | null;
  readonly writers: Writers | null;
  readonly current: boolean;
  readonly dist: number | null;
  /** Will it hold the next test (owner 2026-12-17 13:29): research priors, graded live. */
  readonly strength?: Strength;
}
export interface Strength {
  readonly label: "STRONG" | "WEAK" | "NEUTRAL";
  readonly p_hold: number;
  readonly score: number;
  readonly coverage: number;
  readonly factors: Readonly<Record<string, number>>;
  readonly reasons: readonly string[];
}
export interface FavRow {
  readonly strike: number;
  readonly symbol: string;
  readonly ltp: number | null;
  readonly bid: number | null;
  readonly ask: number | null;
  readonly spread_pct: number | null;
  readonly oi: number | null;
  readonly oi_change: number | null;
  readonly iv: number | null;
  readonly delta: number | null;
  readonly theta: number | null;
  readonly today: string;
  readonly today_meaning: string;
  readonly system_pick: boolean;
}
export interface Touches {
  readonly timeframe: string;
  readonly touches: readonly Touch[];
  readonly live: readonly Touch[];
  readonly levels: readonly LevelRow[];
  readonly current_level: string | null;
  readonly strength_record?: { graded: number; right: number };
  readonly favourable: {
    level: string;
    label?: string;
    side: string | null;
    why: string;
    delta_band?: readonly number[];
    rows: readonly FavRow[];
    note?: string;
  } | null;
}

const n = (v: number | null | undefined, d = 1): string =>
  v === null || v === undefined ? "—" : v.toFixed(d);
const big = (v: number | null | undefined): string =>
  v === null || v === undefined
    ? "—"
    : v.toLocaleString("en-IN", { maximumFractionDigits: 0 });
export function writersText(w: Writers | null | undefined): string {
  if (!w) return "—";
  if (w.state === "PUT_WRITERS_WINNING") return "Put writers winning";
  if (w.state === "CALL_WRITERS_WINNING") return "Call writers winning";
  if (w.state === "BOTH_WRITING") return "Both writing";
  if (w.state === "NO_BASELINE") return "Waiting for 09:15 chain";
  return "No writer winning";
}

/** Card 1: every level, its touches and who is winning there; the level price is at is highlighted. */
export function LevelsCard({
  tc,
}: {
  tc: Touches | undefined | null;
}): React.JSX.Element {
  const rows = tc?.levels ?? [];
  return (
    <div className="card lt-card">
      <b>Support / resistance touches (5-minute)</b>
      <div className="lt-scroll">
        {rows.length === 0 ? (
          <div className="muted">
            No levels yet — the level map builds at the first bar.
          </div>
        ) : (
          <table className="lt-table">
            <thead>
              <tr>
                <th>Level</th>
                <th>Role</th>
                <th>Touches</th>
                <th>B / S won</th>
                <th>Dominant</th>
                <th>Score</th>
                <th>Rejection</th>
                <th>Δ since 1st touch</th>
                <th title="At the level's strike since the first chain after 09:15: OI added while the premium fell more than time decay explains">
                  Writers (since 09:15)
                </th>
                <th>Hold p</th>
                <th>Now</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr
                  key={r.id}
                  className={`${r.current ? "cur" : ""} ${r.flipped ? "flip" : r.role === "SUPPORT" ? "sup" : "res"}`}
                  title={`${r.id} · ${r.low.toFixed(1)}–${r.high.toFixed(1)} · ${r.state ?? ""}${r.flipped ? ` · flipped ${String(r.flips)}×` : ""}`}
                >
                  <td
                    className={r.drawn === false ? "lt-off" : ""}
                    title={
                      r.drawn === false
                        ? "Not among the 3 levels per side drawn now; S1–S3 / R1–R3 rank only the drawn levels"
                        : undefined
                    }
                  >
                    {r.label} {r.price.toFixed(0)}
                  </td>
                  <td>
                    {r.role === "SUPPORT" ? "S" : "R"}
                    {r.flipped ? " (flipped)" : ""}
                  </td>
                  <td>{String(r.touches)}</td>
                  <td>
                    {String(r.buyers_won)} / {String(r.sellers_won)}
                  </td>
                  <td
                    className={
                      r.dominant === "BUYERS"
                        ? "up"
                        : r.dominant === "SELLERS"
                          ? "down"
                          : ""
                    }
                  >
                    {r.dominant === "—"
                      ? "—"
                      : `♛ ${r.dominant === "BUYERS" ? "Buyers" : "Sellers"}`}
                  </td>
                  <td>{r.score === null ? "—" : String(r.score)}</td>
                  <td>
                    {r.last_rejected === null
                      ? "—"
                      : r.last_rejected
                        ? "yes"
                        : "no"}
                  </td>
                  <td
                    className={
                      (r.delta_since_first_touch ?? 0) > 0
                        ? "up"
                        : (r.delta_since_first_touch ?? 0) < 0
                          ? "down"
                          : ""
                    }
                  >
                    {r.delta_since_first_touch === null
                      ? "—"
                      : `${r.delta_since_first_touch > 0 ? "+" : ""}${big(r.delta_since_first_touch)}${r.first_touch ? ` since ${r.first_touch}` : ""}`}
                  </td>
                  <td>{writersText(r.writers)}</td>
                  <td>{`${String(Math.round(r.hold_probability * 100))}%`}</td>
                  <td>
                    {r.live
                      ? `live: ${r.live.winner === "BUYERS" ? "buyers" : "sellers"} ${String(r.live.score)}`
                      : r.current
                        ? "at level"
                        : r.dist === null
                          ? ""
                          : `${r.dist > 0 ? "+" : ""}${r.dist.toFixed(0)}`}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}

/** Card 2: the options the trading system would use at the level price is playing at. */
export function FavourableCard({
  tc,
}: {
  tc: Touches | undefined | null;
}): React.JSX.Element {
  const f = tc?.favourable ?? null;
  return (
    <div className="card lt-card">
      <b>Favourable options at the current level</b>
      <div className="lt-scroll">
        {!f ? (
          <div className="muted">
            Price is not at or near a level, or the chain is not in yet.
          </div>
        ) : f.side === null ? (
          <div className="muted">
            {f.label ?? f.level}: {f.why}
          </div>
        ) : (
          <>
            <div className={f.side === "CE" ? "up" : "down"}>
              {f.side} at {f.label ?? f.level} — {f.why} · system pick: delta{" "}
              {(f.delta_band ?? []).join("–")}, tightest spread
            </div>
            <table className="lt-table">
              <thead>
                <tr>
                  <th>Strike</th>
                  <th>LTP</th>
                  <th>Bid / Ask</th>
                  <th>Spread</th>
                  <th>OI</th>
                  <th>OI chg</th>
                  <th>IV</th>
                  <th>Δ</th>
                  <th>θ</th>
                  <th>Today</th>
                </tr>
              </thead>
              <tbody>
                {f.rows.map((r) => (
                  <tr key={r.symbol} className={r.system_pick ? "cur" : ""}>
                    <td>
                      {String(r.strike)} {f.side}
                      {r.system_pick ? " ★" : ""}
                    </td>
                    <td>{n(r.ltp)}</td>
                    <td>
                      {n(r.bid)} / {n(r.ask)}
                    </td>
                    <td>
                      {r.spread_pct === null
                        ? "—"
                        : `${r.spread_pct.toFixed(2)}%`}
                    </td>
                    <td>{big(r.oi)}</td>
                    <td>{big(r.oi_change)}</td>
                    <td>{n(r.iv)}</td>
                    <td>{n(r.delta, 2)}</td>
                    <td>{n(r.theta, 1)}</td>
                    <td>{r.today_meaning}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <div className="muted">{f.note ?? ""}</div>
          </>
        )}
      </div>
    </div>
  );
}
