import { useEffect, useRef, useState } from "react";
import {
  big,
  fmt,
  useSwingPoll,
  type ChainStrike,
  type SwingOptionsBody,
} from "./useSwing";

/** A watchlist stock's option chains (owner 2026-12-21 19:42 / 20:57): the current month, the next and the month
 *  after, and the three combined for the 3-week swing horizon — the chain the swing levels read. Tracked live in the
 *  session (each expiry polled every 10 s; OI change since the previous session and in the last 15 minutes), else
 *  the latest stored snapshot. Calls left, puts right. */
export function SwingOptions({ name }: { name: string }): React.JSX.Element {
  const [b, err] = useSwingPoll<SwingOptionsBody>(
    `/api/swing/options?u=${encodeURIComponent(name)}`,
    10_000,
  );
  const [tab, setTab] = useState<string>("ALL");
  const exps = b?.expiries ?? [];
  const sel = exps.find((e) => e.expiry === tab) ?? null;
  const combined = tab === "ALL" || sel === null;
  const strikes: readonly ChainStrike[] = combined
    ? (b?.combined?.strikes ?? [])
    : sel.strikes;
  const spot = combined ? (b?.combined?.spot ?? null) : sel.spot;
  const atm = strikes.reduce<number | null>(
    (best, k) =>
      spot === null
        ? best
        : best === null || Math.abs(k.strike - spot) < Math.abs(best - spot)
          ? k.strike
          : best,
    null,
  );
  // the full chain (50 strikes a side, owner 2026-12-22 13:03) opens on the at-the-money strike, once per tab
  const tableRef = useRef<HTMLDivElement>(null);
  const centred = useRef<string>("");
  useEffect(() => {
    const el = tableRef.current;
    if (!el || atm === null || centred.current === tab) return;
    const row = el.querySelector<HTMLTableRowElement>("tr.atm");
    if (!row) return;
    centred.current = tab;
    el.scrollTop = Math.max(0, row.offsetTop - el.clientHeight / 2);
  }, [atm, tab, strikes.length]);
  const ceTot = strikes.reduce((a, k) => a + (k.ce_oi ?? 0), 0);
  const peTot = strikes.reduce((a, k) => a + (k.pe_oi ?? 0), 0);
  const topCe = [...strikes]
    .filter((k) => spot === null || k.strike >= spot)
    .sort((a, c) => (c.ce_oi ?? 0) - (a.ce_oi ?? 0))[0]?.strike;
  const topPe = [...strikes]
    .filter((k) => spot === null || k.strike <= spot)
    .sort((a, c) => (c.pe_oi ?? 0) - (a.pe_oi ?? 0))[0]?.strike;
  const maxOi = Math.max(
    1,
    ...strikes.flatMap((k) => [k.ce_oi ?? 0, k.pe_oi ?? 0]),
  );
  const ch = (v: number | undefined): string =>
    v === undefined ? "" : v > 0 ? "up" : v < 0 ? "down" : "";
  const ts = sel?.ts ?? exps[0]?.ts ?? null;
  const wt = (exp: string): string => {
    const w = b?.combined?.weights[exp];
    return w === undefined ? "" : ` ·${(w * 100).toFixed(0)}%`;
  };
  return (
    <div className="swing-opt">
      <div className="so-head">
        <b>{name} options</b>
        <span className="so-tabs">
          <button
            type="button"
            className={combined ? "on" : ""}
            onClick={() => {
              setTab("ALL");
            }}
            title="The three expiries combined for the 3-week swing horizon: each expiry's OI weighted by how much of the horizon it is alive for (the chain the swing levels read)"
          >
            3 expiries
          </button>
          {exps.map((e) => (
            <button
              type="button"
              key={e.expiry}
              className={!combined && sel.expiry === e.expiry ? "on" : ""}
              onClick={() => {
                setTab(e.expiry);
              }}
            >
              {e.expiry.slice(5)}
              {wt(e.expiry)}
            </button>
          ))}
        </span>
        {b?.source ? (
          <span className="muted">
            {b.source === "LIVE" ? "live" : "stored"}{" "}
            {ts
              ? new Date(new Date(ts).getTime() + 330 * 60_000)
                  .toISOString()
                  .slice(5, 16)
                  .replace("T", " ")
              : ""}
          </span>
        ) : null}
        <span>
          spot {fmt(spot)} · PCR {ceTot ? fmt(peTot / ceTot) : "—"}
          {combined
            ? ` · 3-week IV ${fmt(b?.combined?.horizon_iv ?? null)}`
            : ` · ATM IV ${fmt(sel.summary?.atm_iv ?? null)} · max pain ${fmt(sel.summary?.max_pain ?? null, 0)}`}{" "}
          · biggest call OI {topCe ?? "—"} · biggest put OI {topPe ?? "—"}
        </span>
      </div>
      {err ? <div className="so-msg">options: {err}</div> : null}
      {b && exps.length === 0 ? (
        <div className="so-msg">
          No option chain yet for {name}: the recorder polls its three monthly
          expiries from the next session.
        </div>
      ) : null}
      <div className="so-table" ref={tableRef}>
        <table>
          <thead>
            <tr>
              <th>CE OI</th>
              <th title="Call OI change since the previous session">Δ day</th>
              <th title="Call OI change in the last 15 minutes (live)">Δ15m</th>
              {combined ? null : (
                <>
                  <th>Vol</th>
                  <th>IV</th>
                  <th title="call delta (Fyers greeks)">Δ</th>
                  <th>LTP</th>
                </>
              )}
              <th className="k">Strike</th>
              {combined ? null : (
                <>
                  <th>LTP</th>
                  <th title="put delta (Fyers greeks)">Δ</th>
                  <th>IV</th>
                  <th>Vol</th>
                </>
              )}
              <th title="Put OI change in the last 15 minutes (live)">Δ15m</th>
              <th title="Put OI change since the previous session">Δ day</th>
              <th>PE OI</th>
            </tr>
          </thead>
          <tbody>
            {strikes.map((k) => (
              <tr
                key={k.strike}
                className={k.strike === atm ? "atm" : undefined}
              >
                <td className="oi ce">
                  <i
                    style={{
                      width: `${String(((k.ce_oi ?? 0) / maxOi) * 100)}%`,
                    }}
                  />
                  <span className={k.strike === topCe ? "wall" : undefined}>
                    {big(k.ce_oi)}
                  </span>
                </td>
                <td className={ch(k.ce_oich)}>{big(k.ce_oich)}</td>
                <td className={ch(k.ce_15m)}>{big(k.ce_15m)}</td>
                {combined ? null : (
                  <>
                    <td>{big(k.ce_vol)}</td>
                    <td>{fmt(k.ce_iv, 1)}</td>
                    <td>{fmt(k.ce_delta)}</td>
                    <td>{fmt(k.ce_ltp)}</td>
                  </>
                )}
                <td className="k">{fmt(k.strike, k.strike % 1 ? 1 : 0)}</td>
                {combined ? null : (
                  <>
                    <td>{fmt(k.pe_ltp)}</td>
                    <td>{fmt(k.pe_delta)}</td>
                    <td>{fmt(k.pe_iv, 1)}</td>
                    <td>{big(k.pe_vol)}</td>
                  </>
                )}
                <td className={ch(k.pe_15m)}>{big(k.pe_15m)}</td>
                <td className={ch(k.pe_oich)}>{big(k.pe_oich)}</td>
                <td className="oi pe">
                  <i
                    style={{
                      width: `${String(((k.pe_oi ?? 0) / maxOi) * 100)}%`,
                    }}
                  />
                  <span className={k.strike === topPe ? "wall" : undefined}>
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
