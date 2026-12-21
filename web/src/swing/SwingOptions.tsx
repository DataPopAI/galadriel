import { big, fmt, useSwingPoll, type SwingOptionsBody } from "./useSwing";

/** A watchlist stock's option chain (owner 2026-12-21 13:55): the recorder's latest poll during the session
 *  (refreshed every minute), else the last stored snapshot. Calls left, puts right; OI change coloured; the ATM row
 *  and the biggest call / put walls marked; PCR, max pain and ATM IV on top. */
export function SwingOptions({ name }: { name: string }): React.JSX.Element {
  const [b, err] = useSwingPoll<SwingOptionsBody>(
    `/api/swing/options?u=${encodeURIComponent(name)}`,
    60_000,
  );
  const s = b?.summary ?? null;
  const cw = new Set(s?.call_walls.slice(0, 1) ?? []);
  const pw = new Set(s?.put_walls.slice(0, 1) ?? []);
  const maxOi = Math.max(
    1,
    ...(b?.strikes ?? []).flatMap((k) => [k.ce_oi ?? 0, k.pe_oi ?? 0]),
  );
  const ch = (v: number | undefined): string =>
    v === undefined ? "" : v > 0 ? "up" : v < 0 ? "down" : "";
  return (
    <div className="swing-opt">
      <div className="so-head">
        <b>{name} options</b>
        {b?.expiry ? <span>expiry {b.expiry}</span> : null}
        {b?.source ? (
          <span className="muted">
            {b.source === "LIVE" ? "live" : "stored"}{" "}
            {b.ts
              ? new Date(new Date(b.ts).getTime() + 330 * 60_000)
                  .toISOString()
                  .slice(5, 16)
                  .replace("T", " ")
              : ""}
          </span>
        ) : null}
        {s ? (
          <span>
            spot {fmt(b?.spot)} · PCR {fmt(s.pcr)} · max pain{" "}
            {fmt(s.max_pain, 0)} · ATM IV {fmt(s.atm_iv)} · call wall{" "}
            {s.call_walls.join(", ") || "—"} · put wall{" "}
            {s.put_walls.join(", ") || "—"}
          </span>
        ) : null}
      </div>
      {err ? <div className="so-msg">options: {err}</div> : null}
      {b?.strikes.length === 0 ? (
        <div className="so-msg">
          No option chain yet for {name}: the recorder polls each stock&apos;s
          chain once a minute from the next session.
        </div>
      ) : null}
      <div className="so-table">
        <table>
          <thead>
            <tr>
              <th>CE OI</th>
              <th>Chg</th>
              <th>Vol</th>
              <th>IV</th>
              <th>LTP</th>
              <th className="k">Strike</th>
              <th>LTP</th>
              <th>IV</th>
              <th>Vol</th>
              <th>Chg</th>
              <th>PE OI</th>
            </tr>
          </thead>
          <tbody>
            {(b?.strikes ?? []).map((k) => (
              <tr
                key={k.strike}
                className={k.strike === s?.atm ? "atm" : undefined}
              >
                <td className="oi ce">
                  <i
                    style={{
                      width: `${String(((k.ce_oi ?? 0) / maxOi) * 100)}%`,
                    }}
                  />
                  <span className={cw.has(k.strike) ? "wall" : undefined}>
                    {big(k.ce_oi)}
                  </span>
                </td>
                <td className={ch(k.ce_oich)}>{big(k.ce_oich)}</td>
                <td>{big(k.ce_vol)}</td>
                <td>{fmt(k.ce_iv, 1)}</td>
                <td>{fmt(k.ce_ltp)}</td>
                <td className="k">{fmt(k.strike, k.strike % 1 ? 1 : 0)}</td>
                <td>{fmt(k.pe_ltp)}</td>
                <td>{fmt(k.pe_iv, 1)}</td>
                <td>{big(k.pe_vol)}</td>
                <td className={ch(k.pe_oich)}>{big(k.pe_oich)}</td>
                <td className="oi pe">
                  <i
                    style={{
                      width: `${String(((k.pe_oi ?? 0) / maxOi) * 100)}%`,
                    }}
                  />
                  <span className={pw.has(k.strike) ? "wall" : undefined}>
                    {big(k.pe_oi)}
                  </span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
