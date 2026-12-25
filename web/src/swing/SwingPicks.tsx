import {
  big,
  fmt,
  useSwingPoll,
  type SwingPick,
  type SwingPicksBody,
} from "./useSwing";

/** Which call or put to buy for the swing (owner 2026-12-22 12:44), from the swing levels, the option chain and its
 *  greeks together (engine/opt/swing_picks.py): the trade runs from the nearest support to the nearest resistance
 *  (a call) or the reverse (a put); the expiry has at least 21 days left; each strike is repriced with Black-76 at
 *  its own IV at the target and at the stop, so theta, IV and the spread are inside its reward / risk. Paper
 *  analysis only — no order is placed. */
export function SwingPicks({ name }: { name: string }): React.JSX.Element {
  const [b, err] = useSwingPoll<SwingPicksBody>(
    `/api/swing/picks?u=${encodeURIComponent(name)}`,
    30_000,
  );
  if (err) return <div className="sp-card so-msg">picks: {err}</div>;
  if (!b) return <div className="sp-card muted">picks: loading…</div>;
  // owner 2026-12-25: both sides always, the set-up side first
  const sides: readonly ("CE" | "PE")[] =
    b.bias === "PE" ? ["PE", "CE"] : ["CE", "PE"];
  const row = (p: SwingPick, best: boolean): React.JSX.Element => (
    <tr key={`${p.side}${String(p.strike)}`} className={best ? "best" : ""}>
      <td>
        <b>
          {name} {p.expiry.slice(5)} {fmt(p.strike, p.strike % 1 ? 1 : 0)}{" "}
          {p.side}
        </b>
        <span className="muted"> {p.dte}d</span>
      </td>
      <td title={`bid ${fmt(p.bid)} / ask ${fmt(p.ask)}`}>
        {fmt(p.entry)}
        {p.spread_pct !== null ? (
          <span className="muted"> ±{fmt(p.spread_pct, 1)}%</span>
        ) : null}
      </td>
      <td>{fmt(p.delta)}</td>
      <td>{p.gamma === null ? "—" : p.gamma.toFixed(4)}</td>
      <td title="theta per day; over the expected hold in brackets">
        {fmt(p.theta)}
        {p.theta_hold !== null ? (
          <span className="muted"> ({fmt(p.theta_hold)})</span>
        ) : null}
      </td>
      <td className={p.iv_rich ? "down" : ""} title={`ATM IV ${fmt(p.atm_iv)}`}>
        {fmt(p.iv, 1)}
      </td>
      <td>{big(p.oi)}</td>
      <td title="option value at the target (after the hold) / at the stop">
        <i className="up">{fmt(p.value_at_target)}</i> /{" "}
        <i className="down">{fmt(p.value_at_stop)}</i>
      </td>
      <td>
        <b>{fmt(p.rr, 1)}</b>
        <span className="muted"> +{fmt(p.return_pct, 0)}%</span>
      </td>
      <td>{fmt(p.breakeven)}</td>
    </tr>
  );
  return (
    <div className="sp-card">
      <div className="sp-head">
        <b>Swing pick</b>
        <span className={`sp-bias ${b.bias.toLowerCase()}`}>
          {b.bias === "WAIT" ? "WAIT" : `BUY ${b.bias}`}
        </span>
        <span>{b.why.join(" · ")}</span>
        <span className="muted">
          {b.expiry ? `expiry ${b.expiry}` : ""}
          {b.lot ? ` · lot ${String(b.lot)}` : ""} · {b.note}
        </span>
      </div>
      {sides.map((s) => {
        const pl = b.plan?.sides[s];
        const ps = b.picks[s] ?? [];
        return (
          <div key={s} className="sp-side">
            {pl ? (
              <div className="muted">
                {s === "CE" ? "Call" : "Put"} plan: target {fmt(pl.target)} ·
                stop {fmt(pl.stop)} (underlying close) · R:R {fmt(pl.rr, 1)} ·
                hold ~{pl.hold_days} sessions{pl.ok ? "" : " · not set up yet"}
              </div>
            ) : null}
            {ps.length ? (
              <table>
                <thead>
                  <tr>
                    <th>contract</th>
                    <th>buy @</th>
                    <th>Δ</th>
                    <th>Γ</th>
                    <th>θ/day</th>
                    <th>IV</th>
                    <th>OI</th>
                    <th>at target / stop</th>
                    <th>R:R</th>
                    <th>breakeven</th>
                  </tr>
                </thead>
                <tbody>
                  {ps.map((p, i) => row(p, i === 0 && b.bias === s))}
                </tbody>
              </table>
            ) : (
              <div className="muted">
                no {s} strike passes (Δ 0.35–0.70, spread ≤ 6 %, open interest,
                positive reward and risk)
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}
