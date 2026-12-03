import type { ChainRow, Eod } from "../eod/useEod";
import { num } from "../eod/useEod";

/** Shared banner: what the page is showing and why (the engine is not running, so the archive is). */
export function EodBanner({ eod, error }: { eod: Eod | null; error: string | null }): React.JSX.Element {
  if (error) return <div className="eod-banner warn">End-of-day archive unavailable: {error}</div>;
  if (!eod) return <div className="eod-banner">Loading the end-of-day archive…</div>;
  if (!eod.session) return <div className="eod-banner">No archived session yet — {eod.reason}</div>;
  if (eod.live) {
    const lag = eod.live.lag_sec;
    return (
      <div className={`eod-banner live${lag !== null && lag > 10 ? " warn" : ""}`}>
        <span className="live-dot" /> LIVE {eod.session.date} · data to {eod.live.data_ts?.slice(11, 19) ?? "—"} IST
        {lag !== null ? ` · ${lag > 10 ? "catching up, " : ""}${String(Math.round(lag))} s behind` : ""} · collected
        automatically from your Fyers sign-in to the close; START/STOP only control trading
        {eod.live.flags.length ? <span className="muted"> · {eod.live.flags.join(", ")}</span> : null}
      </div>
    );
  }
  return (
    <div className="eod-banner">
      Engine not running — showing the archived session <b>{eod.session.date}</b> ({eod.session.type ?? "—"}). Live values
      replace this when the engine starts.
    </div>
  );
}

export function OptionsEod({ eod, error }: { eod: Eod | null; error: string | null }): React.JSX.Element {
  const rows = eod?.options.rows ?? [];
  const strikes = [...new Set(rows.map((r) => r.strike))].sort((a, b) => a - b);
  const pick = (k: number, t: string): ChainRow | undefined =>
    rows.find((r) => r.strike === k && r.type === t);
  return (
    <div className="card padded">
      <h2>Options</h2>
      <EodBanner eod={eod} error={error} />
      {eod?.options.snapshot_ts ? (
        <>
          <p className="muted">Last stored chain snapshot: {eod.options.snapshot_ts}</p>
          <div className="table-wrap">
            <table className="tbl">
              <thead>
                <tr>
                  <th>CE OI</th><th>CE ΔOI</th><th>CE IV</th><th>CE δ</th><th>CE LTP</th>
                  <th className="strike">Strike</th>
                  <th>PE LTP</th><th>PE δ</th><th>PE IV</th><th>PE ΔOI</th><th>PE OI</th>
                </tr>
              </thead>
              <tbody>
                {strikes.map((k) => {
                  const c = pick(k, "CE");
                  const p = pick(k, "PE");
                  return (
                    <tr key={k}>
                      <td>{num(c?.oi, 0)}</td><td>{num(c?.oi_change, 0)}</td><td>{num(c?.iv)}</td><td>{num(c?.delta)}</td><td>{num(c?.ltp)}</td>
                      <td className="strike">{num(k, 0)}</td>
                      <td>{num(p?.ltp)}</td><td>{num(p?.delta)}</td><td>{num(p?.iv)}</td><td>{num(p?.oi_change, 0)}</td><td>{num(p?.oi, 0)}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </>
      ) : (
        <p>
          No option-chain snapshot is stored for this session. The chain recorder polls every 6 s during market hours; the
          Phase 8 check verifies it on the next recorded session.
        </p>
      )}
    </div>
  );
}

export function JournalEod({ eod, error }: { eod: Eod | null; error: string | null }): React.JSX.Element {
  const j = eod?.journal ?? [];
  return (
    <div className="card padded">
      <h2>Trading Journal</h2>
      <EodBanner eod={eod} error={error} />
      <h3>Trades on {eod?.session?.date ?? "—"}</h3>
      {j.length === 0 ? (
        <p className="muted">No trades — paper trading starts when the decision engine (Phase 10) ships. PAPER and LIVE are never summed.</p>
      ) : (
        <table className="tbl">
          <thead><tr><th>Time</th><th>Mode</th><th>Trade</th><th>Event</th><th>Price</th><th>Lots</th><th>Stop</th><th>Target</th><th>Why</th></tr></thead>
          <tbody>
            {j.map((e) => (
              <tr key={`${e.trade_id}-${e.mode}-${String(e.seq)}`}>
                <td>{e.ts.slice(11, 19)}</td><td>{e.mode}</td><td>{e.trade_id}</td><td>{e.event}</td>
                <td>{num(e.price)}</td><td>{num(e.lots, 0)}</td><td>{num(e.stop)}</td><td>{num(e.target)}</td><td>{e.description}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <h3>Strategy research verdicts</h3>
      {(eod?.research ?? []).length === 0 ? (
        <p className="muted">No archive tests recorded yet.</p>
      ) : (
        <table className="tbl">
          <thead><tr><th>Test</th><th>Verdict</th><th>Sessions</th><th>Window</th><th>Run</th></tr></thead>
          <tbody>
            {eod?.research.map((r) => (
              <tr key={r.test}><td>{r.test}</td><td className={r.verdict.includes("DISQUALIFIED") ? "down" : ""}>{r.verdict}</td><td>{r.sessions}</td><td>{r.window.join(" → ")}</td><td>{r.run_at.slice(0, 16)}</td></tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

export function SettingsEod({ eod, error }: { eod: Eod | null; error: string | null }): React.JSX.Element {
  return (
    <div className="card padded">
      <h2>Risk &amp; Settings</h2>
      <EodBanner eod={eod} error={error} />
      <p className="muted">Read-only. Values are changed in config and deployed outside market hours, never from this page.</p>
      {Object.entries(eod?.settings ?? {}).map(([group, items]) => (
        <div key={group}>
          <h3>{group}</h3>
          <table className="tbl kv">
            <tbody>
              {items.map((i) => (
                <tr key={i.key}><td>{i.key}</td><td>{num(i.value)}</td></tr>
              ))}
            </tbody>
          </table>
        </div>
      ))}
      <h3>Previous sessions</h3>
      <table className="tbl">
        <thead><tr><th>Date</th><th>VWAP</th><th>POC</th><th>VAH</th><th>VAL</th><th>High</th><th>Low</th><th>Close</th><th>Tier</th></tr></thead>
        <tbody>
          {[...(eod?.indicators ? [eod.indicators] : []), ...(eod?.previous ?? [])].map((p) => (
            <tr key={p.session_date}>
              <td>{p.session_date}</td><td>{num(p.vwap)}</td><td>{num(p.poc)}</td><td>{num(p.vah)}</td><td>{num(p.val)}</td>
              <td>{num(p.high)}</td><td>{num(p.low)}</td><td>{num(p.close)}</td><td>{p.tier ?? "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
