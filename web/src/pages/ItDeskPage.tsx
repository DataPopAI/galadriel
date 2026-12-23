import { useEffect, useState } from "react";
import type { Frame } from "../types";

/** UI_SPEC §5 IT Desk: feeds, infrastructure, desks, data maturity and the error log. Refreshes every 15 s. */

interface Health {
  age_sec: number;
  tbt?: {
    connected: boolean;
    msgs: number;
    reconnects: number;
    resync_pending: string[];
  };
  data?: { connected: boolean; msgs: number };
  order?: { connected: boolean; msgs: number };
  tbt_opt?: {
    strikes?: number;
    expiry: string | null;
    atm: number | null;
    tickers: string[];
    connected: boolean[];
    msgs: number;
    recenters: number;
  } | null;
  gaps_open?: Record<string, boolean>;
  clock?: { drift_ms: number | null; state: string };
  budget?: {
    sent: number;
    refused: number;
    min_used?: number;
    min_cap?: number;
    day_used?: number | null;
    day_cap?: number;
    refused_history?: number;
    refused_chain?: number;
    chain_skipped_5m?: number | null;
    rate_limit_breaches?: number;
  };
  chain?: { sent: number; skipped_budget: number; errors: number } | null;
}
type Budget = NonNullable<Health["budget"]>;

/** Red only when it hurts: a chain poll skipped for want of a slot in the last 5 min, or a Fyers
 * rate-limit hit. History / quote requests waiting their turn (the counter counts every retry) is normal. */
function budgetOk(b: Budget): boolean {
  if (b.chain_skipped_5m === undefined) return b.refused === 0; // recorder not yet on the new build
  return (b.chain_skipped_5m ?? 0) === 0 && (b.rate_limit_breaches ?? 0) === 0;
}

function budgetText(b: Budget): string {
  if (b.chain_skipped_5m === undefined)
    return `${String(b.sent)} sent · ${String(b.refused)} refused today`;
  const day =
    b.day_used !== null && b.day_used !== undefined
      ? `${b.day_used.toLocaleString("en-IN")} / ${(b.day_cap ?? 0).toLocaleString("en-IN")} today`
      : `${String(b.sent)} sent`;
  return `${day} · this minute ${String(b.min_used ?? 0)} / ${String(b.min_cap ?? 0)} · chain skipped (5 min) ${String(b.chain_skipped_5m ?? 0)} · rate-limit hits ${String(b.rate_limit_breaches ?? 0)} · history waits ${String(b.refused_history ?? 0)}`;
}

interface It {
  recorder_health: Health | null;
  live_view: {
    ts: string;
    data_ts: string | null;
    lag_sec: number | null;
    records: number;
    data_state: string | null;
    flags: string[];
  } | null;
  maturity: {
    feature: string;
    min: number;
    have: number;
    status: string;
    blocks: string[];
  }[];
  errors: {
    ts: string;
    mode: string;
    category: string;
    severity: string;
    message: string;
  }[];
}

/** The Nifty option TBT depth is configured off (no strikes; or, in older health records, no legs and no
 *  connections at all). */
function optDepthOff(t: Health["tbt_opt"] | undefined): boolean {
  if (!t) return false;
  if (t.strikes !== undefined) return t.strikes === 0;
  return t.tickers.length === 0 && t.connected.length === 0;
}

function dot(ok: boolean | null | undefined, warn = false): string {
  return ok === null || ok === undefined
    ? "⚪"
    : ok
      ? warn
        ? "🟡"
        : "🟢"
      : "🔴";
}

export function ItDeskPage({
  frame,
  connected,
}: {
  frame: Frame | null;
  connected: boolean;
}): React.JSX.Element {
  const [it, setIt] = useState<It | null>(null);
  useEffect(() => {
    let dead = false;
    const load = (): void => {
      void fetch("/api/it", { credentials: "same-origin", cache: "no-store" })
        .then(async (r) => (r.ok ? ((await r.json()) as It) : null))
        .then((b) => {
          if (!dead) setIt(b);
        })
        .catch(() => undefined);
    };
    load();
    const id = window.setInterval(load, 15_000);
    return () => {
      dead = true;
      window.clearInterval(id);
    };
  }, []);
  const h = it?.recorder_health ?? null;
  const fresh = h !== null && h.age_sec < 150;
  const lv = it?.live_view ?? null;
  const feeds: [string, boolean | null, string, boolean?][] = [
    [
      "TBT depth socket",
      h ? fresh && Boolean(h.tbt?.connected) : null,
      h?.tbt
        ? `${h.tbt.msgs.toLocaleString("en-IN")} msgs · ${String(h.tbt.reconnects)} connects${h.tbt.resync_pending.length ? " · resyncing" : ""}`
        : "no health record today",
    ],
    [
      "Data socket",
      h ? fresh && Boolean(h.data?.connected) : null,
      h?.data ? `${h.data.msgs.toLocaleString("en-IN")} msgs` : "—",
    ],
    [
      "Option depth (TBT)",
      // owner 2026-12-21 13:55: Prime's 15 TBT slots stream the watchlist futures (TBT_OPTION_STRIKES = 0), so the
      // Nifty option depth is off by design — neutral, not a fault (owner 2026-12-23 11:56)
      optDepthOff(h?.tbt_opt)
        ? null
        : h?.tbt_opt
          ? fresh &&
            h.tbt_opt.connected.length > 0 &&
            h.tbt_opt.connected.every(Boolean)
          : null,
      optDepthOff(h?.tbt_opt)
        ? "off by design — Prime's 15 TBT slots stream the watchlist futures (TBT_OPTION_STRIKES = 0); Nifty option prices come from the data socket and the chain"
        : h?.tbt_opt
          ? `ATM ${String(h.tbt_opt.atm ?? "—")} · ${h.tbt_opt.expiry ?? "—"} · ${String(h.tbt_opt.tickers.length)} legs · ${h.tbt_opt.msgs.toLocaleString("en-IN")} msgs · ${String(h.tbt_opt.recenters)} re-centres`
          : "—",
    ],
    [
      "Order socket",
      h ? fresh && Boolean(h.order?.connected) : null,
      h?.order ? `${String(h.order.msgs)} msgs` : "—",
    ],
    [
      "Option chain poll",
      h?.chain ? fresh && h.chain.errors === 0 : null,
      h?.chain
        ? `${String(h.chain.sent)} polls · ${String(h.chain.errors)} errors · ${String(h.chain.skipped_budget)} skipped (budget)`
        : "—",
    ],
    [
      "Broker auth (Fyers)",
      frame ? frame.fyers.connected : null,
      frame?.fyers.valid_until
        ? `valid until ${frame.fyers.valid_until.slice(0, 16).replace("T", " ")}`
        : "not signed in today",
    ],
  ];
  const infra: [string, boolean | null, string, boolean?][] = [
    [
      "Recorder",
      frame ? frame.recorder.active : null,
      frame?.recorder.last_write
        ? `last write ${frame.recorder.last_write}${h ? ` · health ${String(Math.round(h.age_sec))} s ago` : ""}`
        : "no data today",
    ],
    [
      "Live market view",
      lv ? (lv.lag_sec ?? 0) < 30 : null,
      lv
        ? `data to ${lv.data_ts?.slice(11, 19) ?? "—"} · ${lv.lag_sec === null ? "—" : `${String(Math.round(lv.lag_sec))} s behind`} · ${lv.records.toLocaleString("en-IN")} records · ${lv.data_state ?? "—"}`
        : "not running (starts 08:55 on trading days)",
      lv ? (lv.lag_sec ?? 0) > 10 : false,
    ],
    [
      "Clock vs exchange",
      h?.clock ? h.clock.state !== "BLOCK" : null,
      h?.clock
        ? `${h.clock.drift_ms === null ? "—" : `${h.clock.drift_ms.toFixed(0)} ms`} · ${h.clock.state}`
        : "—",
    ],
    [
      "Data API budget",
      h?.budget ? budgetOk(h.budget) : null,
      h?.budget ? budgetText(h.budget) : "—",
      h?.budget
        ? (h.budget.refused_history ?? 0) > 0 && budgetOk(h.budget)
        : false,
    ],
    ["Gateway stream", connected, connected ? "live" : "reconnecting"],
    [
      "Trading engine (AI agents)",
      frame ? frame.engine !== null || Boolean(frame.agents) : null,
      frame?.engine
        ? `rung ${frame.engine.rung ?? "?"}`
        : frame?.agents
          ? `${frame.agents.rung} · ${frame.agents.armed ? "armed by START" : "stopped (press START)"} · PAPER · ${frame.agents.models?.desks ?? "?"} / ${frame.agents.models?.execution ?? "?"} · last decision ${frame.agents.decision ?? "—"}${frame.agents.position ? ` · ${frame.agents.position}` : ""} · ${String(frame.agents.trades_today)} trades${frame.agents.last_error ? ` · ${frame.agents.last_error}` : ""}`
          : "not running — galadriel-agents starts 08:56 on trading days",
      Boolean(frame?.agents && !frame.agents.armed),
    ],
  ];
  const desks = Object.entries(frame?.engine?.desks ?? {});
  const ds = frame?.data;
  const dataRows: [string, boolean | null, string, boolean?][] = ds
    ? [
        [
          "Market data (live view)",
          ds.phase === "OPEN" ? ds.status === "LIVE" : null,
          `${ds.status}${ds.lag_sec !== null ? ` · ${String(Math.round(ds.lag_sec))} s behind` : ""}${ds.backlog_sec !== null && ds.backlog_sec > 1 ? ` · ${String(Math.round(ds.backlog_sec))} s of recording not yet processed` : ""}${ds.recording_age_sec !== null ? ` · recorder wrote ${String(Math.round(ds.recording_age_sec))} s ago` : ""}${ds.data_ts ? ` · data to ${ds.data_ts.slice(11, 19)}` : ""}`,
        ],
        ...Object.entries(ds.desks).map(
          ([k, v]): [string, boolean | null, string, boolean?] => [
            `${k} desk data`,
            ds.phase === "OPEN" ? v.ok : null,
            v.ok
              ? ds.phase === "OPEN"
                ? `ok${v.age_sec !== null ? ` · ${String(v.age_sec)} s old` : ""}`
                : v.reason
              : `DATA UPDATE FAILED · ${v.reason}`,
          ],
        ),
      ]
    : [];
  const refreshNote = ds?.refresh.request
    ? `Last REFRESH ${ds.refresh.request.ts.slice(11, 19)}: ${[...(ds.refresh.services?.actions ?? []), ...(ds.refresh.recorder?.actions ?? [])].join(" · ") || "in progress"}`
    : null;
  const row = ([k, ok, detail, warn]: [
    string,
    boolean | null,
    string,
    boolean?,
  ]): React.JSX.Element => (
    <tr key={k}>
      <td>{dot(ok, warn)}</td>
      <td>{k}</td>
      <td>{detail}</td>
    </tr>
  );
  return (
    <div className="card padded">
      <h2>IT Desk</h2>
      {ds?.lagging ? (
        <div className="it-alert">
          DATA LAG ERROR — market data{" "}
          {ds.status === "CATCHING_UP"
            ? "catching up after a restart"
            : "stalled"}
          {ds.lag_sec !== null
            ? `, ${String(Math.round(ds.lag_sec))} s behind`
            : ""}
          {ds.failed.length
            ? ` · DATA UPDATE FAILED: ${ds.failed.join(", ")}`
            : ""}{" "}
          · press REFRESH
        </div>
      ) : ds?.phase === "OPEN" && ds.failed.length > 0 ? (
        <div className="it-alert">
          DATA UPDATE FAILED:{" "}
          {ds.failed
            .map((k) => `${k} (${ds.desks[k]?.reason ?? "failed"})`)
            .join(" · ")}{" "}
          · press REFRESH
        </div>
      ) : null}
      <h3>Market data</h3>
      <table className="health">
        <tbody>{dataRows.map(row)}</tbody>
      </table>
      {refreshNote ? <p className="muted">{refreshNote}</p> : null}
      {ds?.refresh.watchdog ? (
        <p className="muted">
          Data watchdog (automatic, every 15 s in market hours) checked{" "}
          {ds.refresh.watchdog.ts.slice(11, 19)}:{" "}
          {ds.refresh.watchdog.actions.join(" · ")}
        </p>
      ) : null}
      <h3>Feeds</h3>
      <table className="health">
        <tbody>{feeds.map(row)}</tbody>
      </table>
      <h3>Infrastructure</h3>
      <table className="health">
        <tbody>{infra.map(row)}</tbody>
      </table>
      {lv?.flags.length ? (
        <p className="muted">Live data-quality flags: {lv.flags.join(", ")}</p>
      ) : null}
      <h3>Desks</h3>
      {desks.length === 0 ? (
        <p className="muted">
          Desk health is published by the trading engine once trading is
          STARTed. The Orderbook and Indicators desks already run inside the
          live market view.
        </p>
      ) : (
        <table className="health">
          <tbody>
            {desks.map(([k, d]) => (
              <tr key={k}>
                <td>
                  {d.status === "OK"
                    ? "🟢"
                    : d.status === "FAULT"
                      ? "🔴"
                      : d.status === "DEGRADED"
                        ? "🟡"
                        : "⚪"}
                </td>
                <td>{k} desk</td>
                <td>
                  {d.status}
                  {d.age_sec !== undefined
                    ? ` · last publish ${String(d.age_sec)} s ago`
                    : ""}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <h3>Data maturity</h3>
      <table className="tbl">
        <thead>
          <tr>
            <th></th>
            <th>Feature</th>
            <th>Have / need (sessions)</th>
            <th>Blocks</th>
          </tr>
        </thead>
        <tbody>
          {(it?.maturity ?? []).map((m) => (
            <tr key={m.feature}>
              <td>{m.status === "READY" ? "✓" : "⚠"}</td>
              <td>{m.feature}</td>
              <td>
                {m.have} / {m.min}
              </td>
              <td>{m.blocks.join(", ")}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <h3>Error log</h3>
      {(it?.errors ?? []).length === 0 ? (
        <p className="muted">No red events recorded.</p>
      ) : (
        <table className="tbl">
          <tbody>
            {it?.errors.map((e) => (
              <tr key={e.ts + e.message}>
                <td>{e.ts.slice(0, 19).replace("T", " ")}</td>
                <td>{e.mode}</td>
                <td>{e.category}</td>
                <td>{e.message}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
