import { useState } from "react";
import type { ChainRow, Eod } from "../eod/useEod";
import { num } from "../eod/useEod";

/** Shared banner: what the page is showing and why (the engine is not running, so the archive is). */
export function EodBanner({
  eod,
  error,
}: {
  eod: Eod | null;
  error: string | null;
}): React.JSX.Element {
  if (error)
    return (
      <div className="eod-banner warn">
        End-of-day archive unavailable: {error}
      </div>
    );
  if (!eod)
    return <div className="eod-banner">Loading the end-of-day archive…</div>;
  if (!eod.session)
    return (
      <div className="eod-banner">No archived session yet — {eod.reason}</div>
    );
  const st = eod.live?.status;
  if (eod.live && (st === "CATCHING_UP" || st === "STALLED")) {
    const why = Object.entries(eod.live.desks ?? {})
      .filter(([, h]) => !h.ok)
      .map(([, h]) => h.reason)[0];
    return (
      <div className="eod-banner data-failed">
        DATA UPDATE FAILED —{" "}
        {st === "CATCHING_UP"
          ? "catching up after a restart"
          : "market data stalled"}
        {why ? ` (${why})` : ""} · view frozen at{" "}
        {(eod.live.frozen_since ?? eod.live.ts).slice(11, 19)} IST, data to{" "}
        {eod.live.data_ts?.slice(11, 19) ?? "—"} · press REFRESH to continue
        fetching
      </div>
    );
  }
  if (eod.live && st === "CLOSED") {
    return (
      <div className="eod-banner">
        MARKET CLOSED — final view of {eod.session.date}, data to{" "}
        {eod.live.data_ts?.slice(11, 19) ?? "—"} IST · the archive replaces it
        after the post-session run
      </div>
    );
  }
  if (eod.live) {
    const lag = eod.live.lag_sec;
    return (
      <div
        className={`eod-banner live${lag !== null && lag > 10 ? " warn" : ""}`}
      >
        <span className="live-dot" /> LIVE {eod.session.date} · data to{" "}
        {eod.live.data_ts?.slice(11, 19) ?? "—"} IST
        {lag !== null
          ? ` · ${lag > 10 ? "catching up, " : ""}${String(Math.round(lag))} s behind`
          : ""}{" "}
        · collected automatically from your Fyers sign-in to the close;
        START/STOP only control trading
        {eod.live.flags.length ? (
          <span className="muted"> · {eod.live.flags.join(", ")}</span>
        ) : null}
      </div>
    );
  }
  return (
    <div className="eod-banner">
      Engine not running — showing the archived session{" "}
      <b>{eod.session.date}</b> ({eod.session.type ?? "—"}). Live values replace
      this when the engine starts.
    </div>
  );
}

function pct(v: number | null | undefined, dp = 1): string {
  return v === null || v === undefined ? "—" : `${(v * 100).toFixed(dp)}%`;
}

/** Spread as % of mid (Options §3 liquidity input). */
function spread(r: ChainRow | undefined): string {
  const b = r?.bid ?? null;
  const a = r?.ask ?? null;
  if (b === null || a === null || b <= 0 || a < b) return "—";
  return (((a - b) / ((a + b) / 2)) * 100).toFixed(1);
}
/** Price × OI buildup on the day: LB long buildup (↑↑), SB short buildup (↓↑), SC short covering (↑↓), LU long unwinding (↓↓). */
function buildup(r: ChainRow | undefined): string {
  const dp = r?.ltp_ch;
  const doi = r?.oi_change;
  if (
    dp === null ||
    dp === undefined ||
    doi === null ||
    doi === undefined ||
    dp === 0 ||
    doi === 0
  )
    return "";
  return dp > 0 ? (doi > 0 ? "LB" : "SC") : doi > 0 ? "SB" : "LU";
}

export function OptionsEod({
  eod,
  error,
}: {
  eod: Eod | null;
  error: string | null;
}): React.JSX.Element {
  // expiry selector (owner 2026-12-03): live = every recorded expiry's newest chain (trade weekly, this month,
  // next month); archive = the expiries stored in the day's last snapshot
  const live = eod?.options.expiries ?? [];
  const tradeExp = eod?.options.expiry ?? eod?.options.desk?.expiry ?? null;
  const archExp = [
    ...new Set((eod?.options.rows ?? []).map((r) => r.expiry)),
  ].sort();
  const tabs: { expiry: string; label: string; pending?: string }[] =
    live.length > 0
      ? live.map((t) => ({
          expiry: t.expiry,
          label: t.expiry === tradeExp ? `${t.label} · trade expiry` : t.label,
          pending: t.pending,
        }))
      : archExp.map((e) => ({
          expiry: e,
          label: e === tradeExp ? "trade expiry" : "",
        }));
  const [expSel, setExpSel] = useState<string | null>(null);
  const cur = expSel ?? tradeExp ?? tabs[0]?.expiry ?? null;
  const tab = live.find((t) => t.expiry === cur);
  const rows: readonly ChainRow[] = tab
    ? tab.rows.map((r) => ({ ...r, expiry: tab.expiry }))
    : (eod?.options.rows ?? []).filter((r) => cur === null || r.expiry === cur);
  const isTrade = cur === null || cur === tradeExp || live.length === 0;
  const d = isTrade ? eod?.options.desk : undefined;
  const oiC = rows
    .filter((r) => r.type === "CE")
    .reduce((a, r) => a + (r.oi ?? 0), 0);
  const oiP = rows
    .filter((r) => r.type === "PE")
    .reduce((a, r) => a + (r.oi ?? 0), 0);
  const spotNow = tab?.spot ?? eod?.options.spot ?? null;
  const strikes = [...new Set(rows.map((r) => r.strike))].sort((a, b) => a - b);
  const pick = (k: number, t: string): ChainRow | undefined =>
    rows.find((r) => r.strike === k && r.type === t);
  const removed = new Map(
    (d?.filter?.removed ?? []).map((x) => [
      `${String(x.strike)}${x.type}`,
      x.reason,
    ]),
  );
  const [sel, setSel] = useState<number | null>(null);
  const atmGuess =
    spotNow === null || strikes.length === 0
      ? null
      : strikes.reduce(
          (a, k) => (Math.abs(k - spotNow) < Math.abs(a - spotNow) ? k : a),
          strikes[0] ?? 0,
        );
  const atm = d?.atm_strike ?? atmGuess;
  const focus = sel ?? atm;
  const fc = focus === null ? undefined : pick(focus, "CE");
  const fpu = focus === null ? undefined : pick(focus, "PE");
  const box = (label: string, v: string): React.JSX.Element => (
    <div className="gbox" key={label}>
      <div className="muted">{label}</div>
      <div>{v}</div>
    </div>
  );
  const em = d?.straddle_em;
  return (
    <div className="card padded wide">
      <h2>Options</h2>
      <EodBanner eod={eod} error={error} />
      {tabs.length > 0 ? (
        <div className="exp-tabs" role="tablist" aria-label="Expiry">
          {tabs.map((t) => (
            <button
              key={t.expiry}
              type="button"
              role="tab"
              aria-selected={t.expiry === cur}
              className={t.expiry === cur ? "on" : ""}
              title={t.pending}
              onClick={() => {
                setExpSel(t.expiry);
                setSel(null);
              }}
            >
              {t.expiry}
              {t.label ? <span className="muted"> {t.label}</span> : null}
              {t.pending ? " ⏳" : ""}
            </button>
          ))}
        </div>
      ) : null}
      {eod?.options.stalled ? (
        <p
          className="options-stalled"
          title={eod.options.stalled_reason ?? undefined}
        >
          Options Data Error.Stalled.
        </p>
      ) : null}
      {tab?.pending ? (
        <p className="muted">
          {tab.expiry}: {tab.pending}.
        </p>
      ) : null}
      {eod?.options.snapshot_ts && rows.length > 0 ? (
        <>
          <p className="muted">
            Chain{" "}
            {(tab?.snapshot_ts ?? eod.options.snapshot_ts)
              .slice(0, 19)
              .replace("T", " ")}
            {cur ? ` · expiry ${cur}` : ""} · spot {num(spotNow)} · VIX{" "}
            {num(tab?.vix ?? eod.options.vix)} · PCR (OI){" "}
            {oiC > 0 ? num(oiP / oiC) : "—"} · CE OI {num(oiC, 0)} · PE OI{" "}
            {num(oiP, 0)}
            {isTrade
              ? " · refreshed every chain poll; greeks as the feed reports them"
              : " · display only: the Options desk analyses the trade expiry"}
          </p>
          <div className="gboxes">
            {box(`Strike ${focus === null ? "—" : num(focus, 0)}`, "CE | PE")}
            {box("Delta", `${num(fc?.delta)} | ${num(fpu?.delta)}`)}
            {box("Gamma", `${num(fc?.gamma, 4)} | ${num(fpu?.gamma, 4)}`)}
            {box("Theta ₹/day", `${num(fc?.theta)} | ${num(fpu?.theta)}`)}
            {box("Vega", `${num(fc?.vega)} | ${num(fpu?.vega)}`)}
            {box("IV", `${pct(fc?.iv)} | ${pct(fpu?.iv)}`)}
            {d ? (
              <>
                {box("ATM IV", pct(d.iv_atm))}
                {box("PCR (OI · vol)", `${num(d.pcr_oi)} · ${num(d.pcr_vol)}`)}
                {box(
                  "Max pain",
                  d.max_pain
                    ? `${num(d.max_pain.price, 0)}${d.max_pain.flat ? " (flat)" : ""}`
                    : "—",
                )}
                {box(
                  "Expected move",
                  typeof em === "number"
                    ? `±${num(em, 0)}`
                    : em && typeof em === "object"
                      ? JSON.stringify(em)
                      : "—",
                )}
                {box(
                  "Gamma regime",
                  d.gamma
                    ? `${d.gamma.validated ? "" : "UNVALIDATED · "}call wall ${num(d.gamma.call_wall, 0)} · put wall ${num(d.gamma.put_wall, 0)}`
                    : "—",
                )}
                {box(
                  "RR25 · BF25 (estimated)",
                  `${pct(d.writers?.rr25 ?? null, 2)} · ${pct(d.writers?.bf25 ?? null, 2)}`,
                )}
              </>
            ) : null}
          </div>
          {d?.filter ? (
            <p className="muted">
              Strikes {d.filter.strikes_requested} requested ·{" "}
              {d.filter.after_liquidity} after liquidity ·{" "}
              {d.filter.after_sanity} after sanity. Removed strikes stay
              visible, greyed, with the reason on hover.
            </p>
          ) : null}
          <div className="table-wrap">
            <table className="tbl chain">
              <thead>
                <tr>
                  <th>Buildup</th>
                  <th>OI</th>
                  <th>ΔOI</th>
                  <th>Vol</th>
                  <th>IV</th>
                  <th>δ</th>
                  <th>Γ</th>
                  <th>Θ</th>
                  <th>Vega</th>
                  <th>Bid</th>
                  <th>Ask</th>
                  <th>Spr%</th>
                  <th>LTP</th>
                  <th className="strike">Strike</th>
                  <th>LTP</th>
                  <th>Spr%</th>
                  <th>Bid</th>
                  <th>Ask</th>
                  <th>Vega</th>
                  <th>Θ</th>
                  <th>Γ</th>
                  <th>δ</th>
                  <th>IV</th>
                  <th>Vol</th>
                  <th>ΔOI</th>
                  <th>OI</th>
                  <th>Buildup</th>
                </tr>
                <tr className="side-head">
                  <th colSpan={13}>CALLS</th>
                  <th />
                  <th colSpan={13}>PUTS</th>
                </tr>
              </thead>
              <tbody>
                {strikes.map((k) => {
                  const c = pick(k, "CE");
                  const p = pick(k, "PE");
                  const rc = removed.get(`${String(k)}CE`);
                  const rp = removed.get(`${String(k)}PE`);
                  const wall = d?.oi_walls?.find((w) => w.strike === k);
                  return (
                    <tr
                      key={k}
                      className={`${k === atm ? "atm" : ""} ${k === sel ? "sel" : ""}`}
                      onClick={() => {
                        setSel(k);
                      }}
                    >
                      <td className={`bu ${buildup(c)}`}>{buildup(c)}</td>
                      <td className={rc ? "removed" : ""} title={rc}>
                        {num(c?.oi, 0)}
                      </td>
                      <td>{num(c?.oi_change, 0)}</td>
                      <td>{num(c?.volume, 0)}</td>
                      <td>{pct(c?.iv)}</td>
                      <td>{num(c?.delta)}</td>
                      <td>{num(c?.gamma, 4)}</td>
                      <td>{num(c?.theta)}</td>
                      <td>{num(c?.vega)}</td>
                      <td>{num(c?.bid)}</td>
                      <td>{num(c?.ask)}</td>
                      <td>{spread(c)}</td>
                      <td>{num(c?.ltp)}</td>
                      <td
                        className="strike"
                        title={
                          wall
                            ? `${wall.role} OI wall (${wall.state})`
                            : undefined
                        }
                      >
                        {num(k, 0)}
                        {wall ? (wall.role === "RESISTANCE" ? " ▲" : " ▼") : ""}
                      </td>
                      <td>{num(p?.ltp)}</td>
                      <td>{spread(p)}</td>
                      <td>{num(p?.bid)}</td>
                      <td>{num(p?.ask)}</td>
                      <td>{num(p?.vega)}</td>
                      <td>{num(p?.theta)}</td>
                      <td>{num(p?.gamma, 4)}</td>
                      <td>{num(p?.delta)}</td>
                      <td>{pct(p?.iv)}</td>
                      <td>{num(p?.volume, 0)}</td>
                      <td>{num(p?.oi_change, 0)}</td>
                      <td className={rp ? "removed" : ""} title={rp}>
                        {num(p?.oi, 0)}
                      </td>
                      <td className={`bu ${buildup(p)}`}>{buildup(p)}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          {d?.quality_flags?.length ? (
            <p className="muted">Flags: {d.quality_flags.join(", ")}</p>
          ) : null}
        </>
      ) : (
        <p>
          No option chain yet for this session. The chain is polled every 6 s
          from your Fyers sign-in to 15:30 and appears here live.
        </p>
      )}
    </div>
  );
}

export function JournalEod({
  eod,
  error,
}: {
  eod: Eod | null;
  error: string | null;
}): React.JSX.Element {
  const j = eod?.journal ?? [];
  return (
    <div className="card padded">
      <h2>Trading Journal</h2>
      <EodBanner eod={eod} error={error} />
      <h3>Trades on {eod?.session?.date ?? "—"}</h3>
      {j.length === 0 ? (
        <p className="muted">
          No trades — paper trading starts when the decision engine (Phase 10)
          ships. PAPER and LIVE are never summed.
        </p>
      ) : (
        <table className="tbl">
          <thead>
            <tr>
              <th>Time</th>
              <th>Mode</th>
              <th>Trade</th>
              <th>Event</th>
              <th>Price</th>
              <th>Lots</th>
              <th>Stop</th>
              <th>Target</th>
              <th>Why</th>
            </tr>
          </thead>
          <tbody>
            {j.map((e) => (
              <tr key={`${e.trade_id}-${e.mode}-${String(e.seq)}`}>
                <td>{e.ts.slice(11, 19)}</td>
                <td>{e.mode}</td>
                <td>{e.trade_id}</td>
                <td>{e.event}</td>
                <td>{num(e.price)}</td>
                <td>{num(e.lots, 0)}</td>
                <td>{num(e.stop)}</td>
                <td>{num(e.target)}</td>
                <td>{e.description}</td>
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
          <thead>
            <tr>
              <th>Test</th>
              <th>Verdict</th>
              <th>Sessions</th>
              <th>Window</th>
              <th>Run</th>
            </tr>
          </thead>
          <tbody>
            {eod?.research.map((r) => (
              <tr key={r.test}>
                <td>{r.test}</td>
                <td
                  className={r.verdict.includes("DISQUALIFIED") ? "down" : ""}
                >
                  {r.verdict}
                </td>
                <td>{r.sessions}</td>
                <td>{r.window.join(" → ")}</td>
                <td>{r.run_at.slice(0, 16)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

export function SettingsEod({
  eod,
  error,
}: {
  eod: Eod | null;
  error: string | null;
}): React.JSX.Element {
  return (
    <div className="card padded">
      <h2>Risk &amp; Settings</h2>
      <EodBanner eod={eod} error={error} />
      <p className="muted">
        Read-only. Values are changed in config and deployed outside market
        hours, never from this page.
      </p>
      {Object.entries(eod?.settings ?? {}).map(([group, items]) => (
        <div key={group}>
          <h3>{group}</h3>
          <table className="tbl kv">
            <tbody>
              {items.map((i) => (
                <tr key={i.key}>
                  <td>{i.key}</td>
                  <td>{num(i.value)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ))}
      <h3>Previous sessions</h3>
      <table className="tbl">
        <thead>
          <tr>
            <th>Date</th>
            <th>VWAP</th>
            <th>POC</th>
            <th>VAH</th>
            <th>VAL</th>
            <th>High</th>
            <th>Low</th>
            <th>Close</th>
            <th>Tier</th>
          </tr>
        </thead>
        <tbody>
          {[
            ...(eod?.indicators ? [eod.indicators] : []),
            ...(eod?.previous ?? []),
          ].map((p) => (
            <tr key={p.session_date}>
              <td>{p.session_date}</td>
              <td>{num(p.vwap)}</td>
              <td>{num(p.poc)}</td>
              <td>{num(p.vah)}</td>
              <td>{num(p.val)}</td>
              <td>{num(p.high)}</td>
              <td>{num(p.low)}</td>
              <td>{num(p.close)}</td>
              <td>{p.tier ?? "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
