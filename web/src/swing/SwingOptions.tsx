import { useEffect, useRef, useState } from "react";
import {
  big,
  fmt,
  useSwingPoll,
  type ChainStrike,
  type SwingOptionsBody,
} from "./useSwing";

type ColKey =
  | "bu"
  | "oi"
  | "oich"
  | "oichp"
  | "m15"
  | "vol"
  | "iv"
  | "delta"
  | "gamma"
  | "theta"
  | "vega"
  | "bid"
  | "ask"
  | "spr"
  | "ltp";
/** The Nifty chain's columns (owner 2026-12-22 13:13: the stock chain shows the same), calls left to right, puts
 *  mirrored; plus the live 15-minute OI change. */
const CE_COLS: readonly { k: ColKey; label: string; title?: string }[] = [
  {
    k: "bu",
    label: "Buildup",
    title:
      "Price × OI on the day: LB long buildup (↑↑), SB short buildup (↓↑), SC short covering (↑↓), LU long unwinding (↓↓)",
  },
  { k: "oi", label: "OI" },
  {
    k: "oich",
    label: "Chg in OI",
    title: "Change in open interest since the previous session close",
  },
  {
    k: "oichp",
    label: "Chg OI %",
    title: "The change as a % of the previous session's OI",
  },
  { k: "m15", label: "Δ15m", title: "OI change in the last 15 minutes (live)" },
  { k: "vol", label: "Vol" },
  { k: "iv", label: "IV" },
  { k: "delta", label: "δ" },
  { k: "gamma", label: "Γ" },
  { k: "theta", label: "Θ", title: "theta per day" },
  { k: "vega", label: "Vega" },
  { k: "bid", label: "Bid" },
  { k: "ask", label: "Ask" },
  { k: "spr", label: "Spr%", title: "(ask − bid) / mid" },
  { k: "ltp", label: "LTP" },
];

type Side = Readonly<
  Record<
    | "oi"
    | "oich"
    | "prev"
    | "m15"
    | "vol"
    | "iv"
    | "delta"
    | "gamma"
    | "theta"
    | "vega"
    | "bid"
    | "ask"
    | "ltp"
    | "ltpch",
    number | undefined
  >
>;

const sideOf = (k: ChainStrike, s: "ce" | "pe"): Side =>
  s === "ce"
    ? {
        oi: k.ce_oi,
        oich: k.ce_oich,
        prev: k.ce_prev_oi,
        m15: k.ce_15m,
        vol: k.ce_vol,
        iv: k.ce_iv,
        delta: k.ce_delta,
        gamma: k.ce_gamma,
        theta: k.ce_theta,
        vega: k.ce_vega,
        bid: k.ce_bid,
        ask: k.ce_ask,
        ltp: k.ce_ltp,
        ltpch: k.ce_ltpch,
      }
    : {
        oi: k.pe_oi,
        oich: k.pe_oich,
        prev: k.pe_prev_oi,
        m15: k.pe_15m,
        vol: k.pe_vol,
        iv: k.pe_iv,
        delta: k.pe_delta,
        gamma: k.pe_gamma,
        theta: k.pe_theta,
        vega: k.pe_vega,
        bid: k.pe_bid,
        ask: k.pe_ask,
        ltp: k.pe_ltp,
        ltpch: k.pe_ltpch,
      };

const sign = (v: number | undefined): string =>
  v === undefined || v === 0 ? "" : v > 0 ? "up" : "down";

function buildup(dp: number | undefined, doi: number | undefined): string {
  if (!dp || !doi) return "";
  return dp > 0 ? (doi > 0 ? "LB" : "SC") : doi > 0 ? "SB" : "LU";
}

function oiCell(
  v: number | undefined,
  s: "ce" | "pe",
  wall: boolean,
  maxOi: number,
  key?: string,
): React.JSX.Element {
  return (
    <td key={key} className={`oi ${s}`}>
      <i style={{ width: `${String(((v ?? 0) / maxOi) * 100)}%` }} />
      <span className={wall ? "wall" : undefined}>{big(v)}</span>
    </td>
  );
}

function cell(
  c: ColKey,
  k: ChainStrike,
  s: "ce" | "pe",
  wall: boolean,
  maxOi: number,
): React.JSX.Element {
  const x = sideOf(k, s);
  const key = `${s}${c}`;
  switch (c) {
    case "bu": {
      const b = buildup(x.ltpch, x.oich);
      return (
        <td key={key} className={`bu ${b}`}>
          {b}
        </td>
      );
    }
    case "oi":
      return oiCell(x.oi, s, wall, maxOi, key);
    case "oich":
      return (
        <td key={key} className={sign(x.oich)}>
          {x.oich === undefined
            ? "—"
            : `${x.oich > 0 ? "+" : ""}${big(x.oich)}`}
        </td>
      );
    case "oichp": {
      const base =
        x.prev ??
        (x.oi !== undefined && x.oich !== undefined
          ? x.oi - x.oich
          : undefined);
      const p =
        base && x.oich !== undefined ? (x.oich / base) * 100 : undefined;
      return (
        <td key={key} className={sign(p)}>
          {p === undefined ? "—" : `${p > 0 ? "+" : ""}${p.toFixed(1)}`}
        </td>
      );
    }
    case "m15":
      return (
        <td key={key} className={sign(x.m15)}>
          {big(x.m15)}
        </td>
      );
    case "vol":
      return <td key={key}>{big(x.vol)}</td>;
    case "iv":
      return <td key={key}>{fmt(x.iv, 1)}</td>;
    case "delta":
      return <td key={key}>{fmt(x.delta)}</td>;
    case "gamma":
      return (
        <td key={key}>{x.gamma === undefined ? "—" : x.gamma.toFixed(4)}</td>
      );
    case "theta":
      return <td key={key}>{fmt(x.theta)}</td>;
    case "vega":
      return <td key={key}>{fmt(x.vega)}</td>;
    case "bid":
      return <td key={key}>{fmt(x.bid)}</td>;
    case "ask":
      return <td key={key}>{fmt(x.ask)}</td>;
    case "spr": {
      const sp =
        x.bid && x.ask && x.ask >= x.bid
          ? ((x.ask - x.bid) / ((x.ask + x.bid) / 2)) * 100
          : undefined;
      return <td key={key}>{sp === undefined ? "—" : sp.toFixed(1)}</td>;
    }
    case "ltp":
      return (
        <td
          key={key}
          className={sign(x.ltpch)}
          title={x.ltpch === undefined ? undefined : `change ${fmt(x.ltpch)}`}
        >
          {fmt(x.ltp)}
        </td>
      );
  }
}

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
  // GEX: the selected expiry's, or on the combined tab the nearest expiry's (owner 2027-01-01)
  const gexSrc = sel ?? exps[0] ?? null;
  const gex = gexSrc?.gex ?? null;
  const gexExp = gexSrc?.expiry ?? "";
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
        {gex ? (
          <span
            className={`so-gex ${gex.regime === "NEGATIVE" ? "neg" : "pos"}`}
            title={`Gamma exposure of the ${gexExp} expiry: ₹ crore of delta per 1 % move, calls + and puts − (dealers long calls, short puts — a modelling convention, not an observed position). Positive (red ▼): dealer hedging works against moves, so price tends to stall or pin (volatility down). Negative (green ▲): their hedging adds to moves, so price tends to move fast (volatility up). The arrow is about speed, not direction. Flip: where net GEX changes sign. Most GEX: ${gex.top.map((t) => `${String(t.strike)} ${t.gex_cr.toFixed(1)}`).join(", ")}`}
          >
            {gex.regime === "NEGATIVE" ? "▲" : "▼"} GEX {gexExp.slice(5)}:{" "}
            {gex.net_cr === null ? "—" : `₹${gex.net_cr.toFixed(1)} Cr/1%`}{" "}
            {gex.regime === "NEGATIVE"
              ? "(negative: moves amplified)"
              : "(positive: moves damped)"}{" "}
            · flip {fmt(gex.flip, 0)} · call wall {fmt(gex.call_wall, 0)} · put
            wall {fmt(gex.put_wall, 0)}
          </span>
        ) : null}
      </div>
      {err ? <div className="so-msg">options: {err}</div> : null}
      {b && exps.length === 0 ? (
        <div className="so-msg">
          No option chain yet for {name}: the recorder polls its three nearest
          expiries from the next session.
        </div>
      ) : null}
      <div className="so-table" ref={tableRef}>
        {combined ? (
          <table>
            <thead>
              <tr>
                <th>CE OI</th>
                <th title="Call OI change since the previous session">Δ day</th>
                <th title="Call OI change in the last 15 minutes (live)">
                  Δ15m
                </th>
                <th className="k">Strike</th>
                <th title="Put OI change in the last 15 minutes (live)">
                  Δ15m
                </th>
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
                  {oiCell(k.ce_oi, "ce", k.strike === topCe, maxOi)}
                  <td className={ch(k.ce_oich)}>{big(k.ce_oich)}</td>
                  <td className={ch(k.ce_15m)}>{big(k.ce_15m)}</td>
                  <td className="k">{fmt(k.strike, k.strike % 1 ? 1 : 0)}</td>
                  <td className={ch(k.pe_15m)}>{big(k.pe_15m)}</td>
                  <td className={ch(k.pe_oich)}>{big(k.pe_oich)}</td>
                  {oiCell(k.pe_oi, "pe", k.strike === topPe, maxOi)}
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <table className="so-full">
            <thead>
              <tr>
                {CE_COLS.map((c) => (
                  <th key={`ch${c.k}`} title={c.title}>
                    {c.label}
                  </th>
                ))}
                <th className="k">Strike</th>
                {[...CE_COLS].reverse().map((c) => (
                  <th key={`ph${c.k}`} title={c.title}>
                    {c.label}
                  </th>
                ))}
              </tr>
              <tr className="side-head">
                <th colSpan={CE_COLS.length}>CALLS</th>
                <th />
                <th colSpan={CE_COLS.length}>PUTS</th>
              </tr>
            </thead>
            <tbody>
              {strikes.map((k) => (
                <tr
                  key={k.strike}
                  className={k.strike === atm ? "atm" : undefined}
                >
                  {CE_COLS.map((c) =>
                    cell(c.k, k, "ce", k.strike === topCe, maxOi),
                  )}
                  <td className="k">{fmt(k.strike, k.strike % 1 ? 1 : 0)}</td>
                  {[...CE_COLS]
                    .reverse()
                    .map((c) => cell(c.k, k, "pe", k.strike === topPe, maxOi))}
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
