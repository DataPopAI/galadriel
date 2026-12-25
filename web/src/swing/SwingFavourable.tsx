import { FavourableTable, type FavRow2 } from "../components/Battle";
import { useSwingPoll, type SwingFav, type SwingPicksBody } from "./useSwing";

function toRow(f: SwingFav, suits: boolean): FavRow2 {
  const bid = f.bid ?? 0;
  const ask = f.ask ?? f.entry ?? 0;
  const plan = f.basis === "plan";
  const loss = plan && f.risk !== undefined ? -f.risk : f.loss;
  return {
    ...(f.return_pct !== undefined ? { return_pct: f.return_pct } : {}),
    ...(loss !== undefined ? { loss } : {}),
    type: f.type,
    strike: f.strike,
    expiry: f.expiry ?? null,
    ltp: f.ltp,
    bid,
    ask,
    spread: Math.round((ask - bid) * 100) / 100,
    spread_pct: f.spread_pct,
    delta: f.delta,
    gamma: f.gamma,
    theta: f.theta,
    vega: f.vega,
    iv: f.iv,
    oi: f.oi,
    oi_change: f.oi_change,
    volume: f.volume,
    positioning_today: f.positioning_today,
    liquidity: f.liquidity,
    suits,
    reason: f.reason,
    // the plan's numbers (to the level, Black-76) or the scorer's (a 1σ move)
    payoff: plan ? (f.rr ?? null) : (f.payoff ?? null),
  };
}

/** The selected stock's best call and best put for its active S/R setup (owner 2026-12-25 12:08): chosen from the
 *  option chain and its greeks together, never one side at random (engine/opt/swing_picks.favourable). */
export function SwingFavourableCard({
  name,
}: {
  name: string;
}): React.JSX.Element {
  const [b, err] = useSwingPoll<SwingPicksBody>(
    `/api/swing/picks?u=${encodeURIComponent(name)}`,
    30_000,
  );
  const fav = b?.favourable ?? {};
  const rows = (["CE", "PE"] as const)
    .map((s) => fav[s])
    .filter((x): x is SwingFav => x !== undefined)
    .map((x) => toRow(x, b?.bias === x.type));
  return (
    <div className="card lt-card">
      <b>Favourable options for the active S/R setup — {name}</b>
      <div className="lt-scroll lt-wide">
        {err ? <div className="so-msg">favourable: {err}</div> : null}
        {!b ? (
          <div className="muted">loading…</div>
        ) : rows.length === 0 ? (
          <div className="muted">
            No contract passes the filters yet (nearest expiry, |Δ| 0.45–0.85, a
            two-sided quote, spread ≤ 8 %, open interest).
          </div>
        ) : (
          <>
            <div
              className={
                b.bias === "CE" ? "up" : b.bias === "PE" ? "down" : "muted"
              }
            >
              {b.bias === "WAIT"
                ? "No side set up yet: the best call and the best put for reference"
                : `Setup: BUY ${b.bias}`}
              {b.why.length ? ` · ${b.why.join(" · ")}` : ""}
              {rows[0]?.expiry
                ? ` · nearest expiry ${rows[0].expiry} (${String(fav.CE?.dte ?? fav.PE?.dte ?? "")} d): liquid contracts that follow the move, ranked by effective delta, volume, time decay and spread`
                : ""}{" "}
              · analysis only, no order is placed
            </div>
            <FavourableTable rows={rows} />
          </>
        )}
      </div>
    </div>
  );
}
