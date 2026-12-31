import { useEffect, useState } from "react";

/** The swing-trading view (owner 2026-12-21 13:55): watchlist, stock chart, option chain and order-book picture,
 *  served by gateway/app.py /api/swing/* (engine/plumbing/swing_view.py). */

export type SwingTf = "5m" | "15m" | "30m" | "1h" | "4h" | "1d" | "1w";
export const SWING_TFS: readonly { tf: SwingTf; label: string }[] = [
  { tf: "5m", label: "5m" },
  { tf: "15m", label: "15m" },
  { tf: "30m", label: "30m" },
  { tf: "1h", label: "1H" },
  { tf: "4h", label: "4H" },
  { tf: "1d", label: "1D" },
  { tf: "1w", label: "1W" },
];

export interface WatchStock {
  readonly name: string;
  readonly liquidity: "HIGH" | "MEDIUM" | "LOW" | null;
  readonly liquidity_why: string | null;
  readonly liquidity_date: string | null;
  readonly last: number | null;
  readonly change_pct: number | null;
  /** A: 50-level TBT order book (Prime's 15 slots); B: data socket only (owner 2026-12-23) */
  readonly tier?: "A" | "B";
  /** the side of its S/R the price last met (owner 2026-12-28): held until the opposite side is met */
  readonly sr?: {
    readonly flag: "S" | "R";
    readonly level: number;
    readonly label?: string | null;
    readonly how: "touch" | "near" | "cross";
    readonly price: number;
    readonly ts: number;
    readonly since: number;
  } | null;
  /** traps at a support / resistance zone today (owner 2026-12-30): the S / R letter is boxed for the day */
  readonly trap_marks?: readonly {
    readonly t: string;
    readonly kind: "BUYER" | "SELLER";
    readonly pattern?: string | null;
    readonly level: number;
    readonly label?: string | null;
    readonly letter: "S" | "R";
  }[];
  /** the day-trade shortlist (owner 2026-12-30): selected = every check passed */
  readonly pick?: {
    readonly selected: boolean;
    readonly ready?: boolean;
    /** the ✓ colour: green ready, amber wait, red momentum faded, gray opening move given up; null: not listed */
    readonly tick?: "green" | "amber" | "red" | "gray" | null;
    readonly extended?: boolean;
    readonly entry?: string | null;
    readonly side: "CE" | "PE";
    readonly score: number;
    readonly why: string;
  } | null;
  /** the side whose option premiums hold up today (owner 2026-12-28): strong null = balanced */
  readonly bias?: {
    readonly strong: "CE" | "PE" | null;
    readonly ce_pct: number;
    readonly pe_pct: number;
    readonly diff: number;
    readonly expiry: string;
    readonly ts?: string | null;
  } | null;
}

export interface SwingBar {
  readonly t: string;
  readonly o: number;
  readonly h: number;
  readonly l: number;
  readonly c: number;
  readonly v: number | null;
  /** a buyer / seller trap read from the bar's footprint (owner 2026-12-30; 15-minute chart only) */
  readonly trap?: {
    readonly kind: "BUYER" | "SELLER";
    readonly why: string;
    readonly confirmed: boolean;
  };
  /** the fund's continuous VWAP at the bar's last minute (owner 2026-12-28): never resets at the open */
  readonly vwap?: number | null;
  /** the future's classified order flow in the bar (owner 2026-12-25); delta null: no minute recorded */
  readonly delta?: number | null;
  readonly fv?: number;
  readonly buy?: number;
  readonly sell?: number;
}

export interface SwingLevel {
  readonly id: string;
  readonly price: number;
  readonly low: number;
  readonly high: number;
  readonly role: "SUPPORT" | "RESISTANCE";
  readonly rank: number;
  readonly score: number;
  readonly label: string;
  readonly sources: readonly string[];
  readonly strength?: string;
  /** the nearest expiry's gamma exposure at this level, ₹ crore per 1 % move (owner 2027-01-01) */
  readonly gex_cr?: number | null;
  readonly dist?: number;
  readonly dist_atr?: number;
  readonly confirmation?: {
    readonly orderflow: number;
    readonly events: readonly string[];
    readonly state: string;
    readonly last_touch: {
      readonly date: string;
      readonly winner: string;
      readonly why: string;
      readonly flow: boolean;
    } | null;
  };
}

export interface SwingChartBody {
  /** NIFTYFUT: the current month's future the chart draws (owner 2027-01-01) */
  readonly contract?: string;
  readonly underlying: string;
  readonly tf: SwingTf;
  readonly bars: readonly SwingBar[];
  readonly live_minutes: number;
  readonly levels?: readonly SwingLevel[];
  readonly levels_note?: string | null;
  readonly atr_daily?: number | null;
  readonly levels_at?: string | null;
  readonly levels_chain?: "LIVE" | "STORED" | null;
  readonly flow?: {
    readonly bars: number;
    readonly today: "stored" | "live" | "none";
    readonly note?: string;
  };
  readonly expected_range?: {
    readonly today: SwingExpected | null;
    readonly days: readonly SwingExpected[];
    readonly calibration?: string;
  } | null;
}
export interface SwingExpected {
  readonly day: string;
  readonly open: number;
  readonly sigma_pct: number;
  readonly sigma_pts: number;
  readonly source: string;
  readonly iv_prev?: number;
  readonly iv_day?: string;
  readonly up: { p50: number; p80: number; p90: number };
  readonly down: { p50: number; p80: number; p90: number };
  readonly range_pts: { p50: number; p80: number; p90: number };
  readonly actual?: { high: number; low: number };
  readonly live?: {
    high: number;
    low: number;
    range_used: number;
    minute: number;
    p_high_in?: number;
    p_low_in?: number;
    proj_high: { p50: number; p80: number };
    proj_low: { p50: number; p80: number };
  };
}

export interface ChainStrike {
  readonly strike: number;
  readonly ce_oi?: number;
  readonly ce_oich?: number;
  readonly ce_ltp?: number;
  readonly ce_vol?: number;
  readonly ce_iv?: number;
  readonly ce_delta?: number;
  readonly ce_gamma?: number;
  readonly ce_theta?: number;
  readonly ce_bid?: number;
  readonly ce_ask?: number;
  readonly ce_vega?: number;
  readonly ce_ltpch?: number;
  readonly ce_prev_oi?: number;
  readonly pe_oi?: number;
  readonly pe_oich?: number;
  readonly pe_ltp?: number;
  readonly pe_vol?: number;
  readonly pe_iv?: number;
  readonly pe_delta?: number;
  readonly pe_gamma?: number;
  readonly pe_theta?: number;
  readonly pe_bid?: number;
  readonly pe_ask?: number;
  readonly pe_vega?: number;
  readonly pe_ltpch?: number;
  readonly pe_prev_oi?: number;
  /** OI change in the last 15 / 60 minutes and since the session's first poll (real-time tracking). */
  readonly ce_15m?: number;
  readonly pe_15m?: number;
  readonly ce_60m?: number;
  readonly pe_60m?: number;
  readonly ce_open?: number;
  readonly pe_open?: number;
}

export interface ChainSummary {
  readonly pcr: number | null;
  readonly call_walls: readonly number[];
  readonly put_walls: readonly number[];
  readonly max_pain: number | null;
  readonly atm_iv: number | null;
  readonly atm?: number;
  readonly ce_oi: number;
  readonly pe_oi: number;
}

/** One expiry's gamma exposure (engine/plumbing/swing_view.chain_gex): ₹ crore of delta per 1 % move, calls +
 *  and puts − (a modelling convention, flagged UNVALIDATED_CONVENTION). */
export interface ChainGex {
  readonly net_cr: number | null;
  readonly regime: "POSITIVE" | "NEGATIVE" | null;
  readonly flip: number | null;
  readonly call_wall: number | null;
  readonly put_wall: number | null;
  readonly convention: string;
  readonly flags: readonly string[];
  readonly top: readonly { readonly strike: number; readonly gex_cr: number }[];
}

export interface ExpiryChain {
  readonly gex?: ChainGex | null;
  readonly expiry: string;
  readonly spot: number | null;
  readonly ts: string | null;
  readonly source: "LIVE" | "STORED";
  readonly summary: ChainSummary | null;
  readonly strikes: readonly ChainStrike[];
}

/** The three monthly expiries (current, next, the month after; owner 2026-12-21 19:42) and their combination
 *  for the 3-week swing horizon (OI weighted by how long each expiry is alive within it). */
export interface SwingOptionsBody {
  readonly underlying: string;
  readonly source: "LIVE" | "STORED" | null;
  readonly expiries: readonly ExpiryChain[];
  readonly combined: {
    readonly spot: number | null;
    readonly strikes: readonly ChainStrike[];
    readonly weights: Readonly<Record<string, number>>;
    readonly horizon_iv: number | null;
  } | null;
}

export interface ImbStat {
  readonly mean: number;
  readonly median: number;
  readonly buy_share: number;
  readonly sell_share: number;
  readonly n: number;
}

export interface ObRowSummary {
  readonly price: number;
  readonly big: number;
  readonly iceberg: number;
  readonly cancelled: number;
  readonly pulled: number;
  readonly executed: number;
  readonly absorbed: number;
  readonly resting_max: number;
}

export interface SwingObBody {
  readonly underlying: string;
  readonly session_date: string | null;
  readonly symbol?: string;
  readonly summary?: {
    readonly imbalance: Readonly<Record<string, ImbStat | null>>;
    readonly ofi_depth3: { readonly sum: number; readonly mean: number } | null;
    readonly spread_ticks_median: number | null;
    readonly depth5_value_median: number | null;
    readonly absorption: readonly Record<string, unknown>[];
    readonly signals: readonly Record<string, unknown>[];
    readonly trap_zones: readonly Record<string, unknown>[];
    readonly clusters: readonly Record<string, unknown>[];
    readonly rows: readonly ObRowSummary[];
    readonly samples: number;
  };
  readonly quality?: Readonly<Record<string, unknown>>;
  readonly flow?: {
    readonly volume: number;
    readonly buy: number;
    readonly sell: number;
    readonly uncl: number;
    readonly delta: number;
  } | null;
}

/** Fetch ``url`` now and every ``everyMs`` (null url: nothing). */
/** A stock's live price from the recorder's data socket (owner 2026-12-22 12:44: the chart in real time). */
export interface LiveQuote {
  readonly ltp: number;
  readonly open?: number;
  readonly high?: number;
  readonly low?: number;
  readonly prev_close?: number;
  readonly ch?: number;
  readonly chp?: number;
  readonly vol?: number;
  readonly ltt?: number;
  readonly ts: number;
  readonly age: number;
}
export interface SwingQuoteBody {
  readonly underlying: string;
  readonly lot: number | null;
  readonly EQ: LiveQuote | null;
  readonly FUT: LiveQuote | null;
  /** the chart's instrument: the cash line, or for NIFTYFUT its current-month future (owner 2027-01-01) */
  readonly chart?: LiveQuote | null;
}

/** One VWAP Confluence event (engine/strat/vwap_signal.py, owner 2027-01-01). BUY = buy a CE, SELL = buy a PE. */
export interface SwingSignalEvent {
  readonly t: string;
  /** the candle's close, when the event was known */
  readonly at?: string;
  readonly kind: "SIGNAL" | "CONFIRM" | "CANCEL" | "WARN" | "EXIT";
  readonly side: "BUY" | "SELL";
  readonly option: "CE" | "PE";
  readonly playbook: "A" | "B" | "C" | "D" | null;
  readonly price: number;
  readonly entry: number | null;
  readonly stop: number | null;
  readonly target: number | null;
  readonly vwap: number;
  readonly regime: string;
  readonly reasons: readonly string[];
  readonly score?: number;
  readonly grade?: "A" | "B";
  readonly exit?: string;
  readonly pts?: number;
  readonly r?: number | null;
}

export interface SwingSignalsBody {
  readonly underlying: string;
  readonly day: string;
  readonly tier: "A" | "B";
  readonly events: readonly SwingSignalEvent[];
  readonly state: {
    readonly vwap: number | null;
    readonly sigma: number | null;
    readonly regime: string | null;
    readonly active: {
      readonly t: string;
      readonly side: "BUY" | "SELL";
      readonly playbook: string;
      readonly entry: number;
      readonly stop: number;
      readonly target: number;
      readonly state: string;
      readonly warns: readonly string[];
    } | null;
  } | null;
  readonly early: {
    readonly side: "BUY" | "SELL";
    readonly playbook: string;
    readonly price: number;
    readonly reasons: readonly string[];
  } | null;
}

/** Swing option picks (engine/opt/swing_picks.py): which call or put to buy, from levels + chain + greeks. */
export interface SwingPick {
  readonly side: "CE" | "PE";
  readonly expiry: string;
  readonly dte: number;
  readonly strike: number;
  readonly ltp: number;
  readonly bid: number | null;
  readonly ask: number | null;
  readonly entry: number;
  readonly spread_pct: number | null;
  readonly iv: number;
  readonly atm_iv: number | null;
  readonly iv_rich: boolean;
  readonly delta: number;
  readonly gamma: number | null;
  readonly theta: number | null;
  readonly vega: number | null;
  readonly oi: number;
  readonly vol: number;
  readonly value_at_target: number;
  readonly value_at_stop: number;
  readonly reward: number;
  readonly risk: number;
  readonly rr: number;
  readonly return_pct: number;
  readonly breakeven: number;
  readonly theta_hold: number | null;
}
export interface SwingSidePlan {
  readonly target: number;
  readonly stop: number;
  readonly reward: number;
  readonly risk: number;
  readonly rr: number;
  readonly ok: boolean;
  readonly hold_days: number;
}
export interface SwingPicksBody {
  readonly underlying: string;
  readonly bias: "CE" | "PE" | "WAIT";
  readonly why: readonly string[];
  readonly spot: number | null;
  readonly lot: number | null;
  readonly expiry: string | null;
  readonly source: "LIVE" | "STORED" | null;
  readonly note: string;
  readonly plan: {
    readonly sides: Readonly<Partial<Record<"CE" | "PE", SwingSidePlan>>>;
  } | null;
  readonly picks: Readonly<Partial<Record<"CE" | "PE", readonly SwingPick[]>>>;
  /** owner 2026-12-25: the best call and the best put (plan pick, else the greeks scorer) */
  readonly favourable?: Readonly<Partial<Record<"CE" | "PE", SwingFav>>>;
}
export interface SwingFav {
  readonly type: "CE" | "PE";
  readonly basis: "plan" | "greeks" | "fast";
  readonly dte?: number;
  readonly strike: number;
  readonly expiry?: string | null;
  readonly ltp: number | null;
  readonly bid: number | null;
  readonly ask: number | null;
  readonly entry?: number;
  readonly spread_pct: number | null;
  readonly delta: number | null;
  readonly gamma: number | null;
  readonly theta: number | null;
  readonly vega: number | null;
  readonly iv: number | null;
  readonly oi: number | null;
  readonly oi_change: number | null;
  readonly volume: number | null;
  readonly positioning_today: string | null;
  readonly liquidity: string | null;
  readonly reason: string;
  readonly rr?: number;
  readonly risk?: number;
  readonly return_pct?: number;
  readonly gain?: number;
  readonly loss?: number;
  readonly payoff?: number | null;
}

/** Polls ``url`` every ``everyMs`` (owner 2026-12-28: every chart and panel stopped loading — the old poll started a
 *  new request each interval whether or not the last had answered, and never cancelled on a ticker switch, so once the
 *  gateway slowed, unanswered requests piled up (279 open) and it never recovered). Now: one request in flight at a
 *  time, cancelled on a ticker switch or unmount, abandoned after POLL_TIMEOUT_MS, the interval doubled after each
 *  failure (up to 8×), and no polling while the tab is hidden. */
const POLL_TIMEOUT_MS = 30_000;

export function useSwingPoll<T>(
  url: string | null,
  everyMs = 60_000,
): [T | null, string | null] {
  const [data, setData] = useState<T | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    if (!url) return;
    let alive = true;
    let busy = false;
    let fails = 0;
    let timer = 0;
    let ctl: AbortController | null = null;
    const schedule = (): void => {
      if (!alive) return;
      timer = window.setTimeout(tick, everyMs * Math.min(8, 2 ** fails));
    };
    const load = async (): Promise<void> => {
      if (busy) return;
      busy = true;
      ctl = new AbortController();
      const kill = window.setTimeout(() => ctl?.abort(), POLL_TIMEOUT_MS);
      try {
        const r = await fetch(url, {
          credentials: "same-origin",
          signal: ctl.signal,
        });
        if (!r.ok) throw new Error(`${String(r.status)} ${r.statusText}`);
        const j = (await r.json()) as T;
        fails = 0;
        if (alive) {
          setData(j);
          setErr(null);
        }
      } catch (e) {
        fails += 1;
        if (alive)
          setErr(
            e instanceof DOMException && e.name === "AbortError"
              ? "no answer in 30 s (retrying)"
              : String(e),
          );
      } finally {
        window.clearTimeout(kill);
        busy = false;
      }
    };
    function tick(): void {
      if (!alive) return;
      if (document.hidden) {
        schedule();
        return;
      }
      void load().finally(schedule);
    }
    setData(null);
    void load().finally(schedule);
    return () => {
      alive = false;
      window.clearTimeout(timer);
      ctl?.abort();
    };
  }, [url, everyMs]);
  return [data, err];
}

export const fmt = (v: number | null | undefined, d = 2): string =>
  v === null || v === undefined || !Number.isFinite(v)
    ? "—"
    : v.toLocaleString("en-IN", {
        minimumFractionDigits: d,
        maximumFractionDigits: d,
      });

export const big = (v: number | null | undefined): string => {
  if (v === null || v === undefined || !Number.isFinite(v)) return "—";
  const a = Math.abs(v);
  if (a >= 1e7) return `${(v / 1e7).toFixed(2)} Cr`;
  if (a >= 1e5) return `${(v / 1e5).toFixed(2)} L`;
  if (a >= 1e3) return `${(v / 1e3).toFixed(1)} K`;
  return v.toFixed(0);
};
