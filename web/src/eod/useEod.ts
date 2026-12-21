import { useEffect, useRef, useState } from "react";
import type { Battle, BattleSignal } from "../components/Battle";
import type { Touches } from "../components/LevelTouch";

/** One archived session as the gateway's /api/eod returns it (gateway/eod.py). Read-only, never simulated. */
export interface CandleWinner {
  readonly t: string;
  readonly winner: "BUYERS" | "SELLERS" | "EVEN";
  readonly color: string;
  readonly why: string;
  readonly flow: boolean;
  readonly absorbed?: string | null;
}
export interface EodBar {
  readonly t: string;
  readonly o: number;
  readonly h: number;
  readonly l: number;
  readonly c: number;
  readonly v: number | null;
  readonly delta: number | null;
  readonly uncl: number | null;
  readonly src: string;
  readonly forming?: boolean;
  /** Live only: footprint cells [price low, sold at bid, bought at ask, unclassified] (Orderbook §6.5). */
  readonly cells?: readonly (readonly number[])[];
  /** History bars only: the session they belong to. */
  readonly session?: string;
  /** History bars only: the continuous VWAP at this minute (one session of 1-minute candles, typical price). */
  readonly vwap?: number | null;
}
/** One ladder row, Orderbook §12.1 per_row (lots; pulled_est is an order count, estimated). */
export interface ObRow {
  readonly price: number;
  readonly side: "BID" | "ASK";
  readonly resting_lots: number;
  readonly orders: number;
  readonly added: number | null;
  readonly executed: number;
  readonly cancelled_lots: number | null;
  readonly pulled_est: number | null;
  readonly big_tag: boolean;
  readonly iceberg_score: number | null;
  readonly absorbed: boolean | null;
  readonly stacking: boolean | null;
  readonly levels?: number;
}
type N = number | null;
/** One native level of the 50-deep TBT book with its §9.1 window metrics (lots; pulled = orders). */
export interface ObLevel {
  readonly price: number;
  readonly side: "BID" | "ASK";
  readonly lots: number;
  readonly orders: number;
  readonly added: number;
  readonly executed: number;
  readonly cancelled_lots: number;
  readonly pulled: number;
  readonly iceberg_score: number | null;
}
/** The Orderbook desk's §12.1 snapshot, passed through the live view. */
export interface ObSnap {
  readonly last_price: N;
  readonly best_bid: N;
  readonly best_ask: N;
  readonly spread: N;
  readonly microprice: N;
  readonly imbalance: {
    I1: N;
    I5: N;
    I10: N;
    I20: N;
    I50: N;
    flow_FI_60s: N;
    ofi_window: N;
    ofi_depth2: N;
    ofi_depth3: N;
  } | null;
  readonly cvd: {
    session: N;
    rolling: N;
    slope: N;
    divergence: unknown;
    quality: string;
    cq_joint: N;
    unclassified_pct: N;
  } | null;
  readonly footprint: Readonly<Record<string, unknown>> | null;
  readonly profile_passthrough: {
    available: boolean;
    poc: N;
    vah: N;
    val: N;
    shape: string | null;
    hvn: readonly number[];
    lvn: readonly number[];
  };
  readonly magnets: {
    buy: { price: number; score: number } | null;
    sell: { price: number; score: number } | null;
  } | null;
  readonly per_row?: readonly ObRow[];
  readonly per_level?: readonly ObLevel[];
  readonly row_window_sec: N;
  readonly absorption?: readonly {
    label: string;
    side: string;
    price: number;
    ts: number;
  }[];
  readonly coverage: { depth_low: N; depth_high: N };
  readonly signals?: readonly {
    name: string;
    price_range: readonly number[];
  }[];
  readonly trap_zones?: readonly {
    side: string;
    low: number;
    high: number;
    state: string;
    source: string;
  }[];
  readonly fired:
    | readonly {
        concept: string;
        band: number;
        bars_seen: number;
        state: string;
      }[]
    | null;
  readonly confirmed:
    readonly { concept: string; band: number; bars_seen: number }[] | null;
  readonly data_quality_flags: readonly string[] | null;
  readonly spec_gaps: readonly string[] | null;
  readonly data_state: string | null;
  readonly tick_regime: Readonly<Record<string, unknown>> | null;
  readonly bucket: number;
  readonly rows_per_side: number;
  readonly recenter_edge_pct: number;
  readonly ice_conf_min: number;
  readonly bar_scale: string;
  readonly lot_size: number;
}
/** Major support / resistance from price history (engine/ind/sr.py). */
export interface SrZone {
  readonly price: number;
  readonly low: number;
  readonly high: number;
  readonly touches: number;
  readonly highs: number;
  readonly lows: number;
  readonly volume: number;
  readonly score: number;
  readonly role: string;
  readonly last_touch: string;
}
export interface KeyLevel {
  readonly price: number;
  readonly low: number;
  readonly high: number;
  readonly score: number;
  readonly sources: readonly string[];
  readonly role: "SUPPORT" | "RESISTANCE";
  readonly rank: number;
  /** The whole area when weaker levels within 20 pts joined this one (the drawn band is the level's own). */
  readonly area_low?: number;
  readonly area_high?: number;
  /** Confluence zones (engine/ind/sr_zones.py): Strong / Medium / Weak, and the live order-flow confirmation. */
  readonly strength?: string;
  readonly label?: string;
  /** Options map (engine/opt/option_levels.py): PW1 / PW2 put walls, CW1 / CW2 call walls, FLIP gamma flip. */
  readonly slot?: string;
  readonly kind?: string;
  readonly strike?: number;
  readonly basis?: number;
  readonly confirmation?: {
    orderflow: number;
    events: readonly string[];
    state: string;
  };
  /** The frozen level map (engine/ind/level_map.py): a level's id, tier and history. */
  readonly id?: string;
  readonly tier?: string;
  readonly state?: string;
  readonly tests?: number;
  readonly holds?: number;
  readonly flips?: number;
  readonly created?: string;
  readonly role_since?: string;
  readonly events?: readonly string[];
  readonly wall?: {
    kind: string;
    strike: number;
    state: string;
    since?: string;
  } | null;
}
export interface Signal {
  readonly kind: "SIGNAL" | "TAKEN";
  readonly ts: string;
  /** The session the trade belongs to (gateway finish_body: today's and each drawn history session's). */
  readonly session?: string;
  readonly side: string;
  readonly strike?: number | null;
  readonly symbol?: string | null;
  /** The option's expiry (YYYY-MM-DD) — shown in the trade window as "Nifty 15th Dec 26 26200 CE". */
  readonly expiry?: string | null;
  readonly entry_ts?: string | null;
  readonly strategy?: string | null;
  readonly name?: string | null;
  readonly fut?: number;
  readonly entry_premium?: number | null;
  readonly stop_premium?: number | null;
  readonly target_premium?: number | null;
  readonly paid_premium?: number | null;
  readonly reward_risk?: number | null;
  readonly invalidation?: number | null;
  readonly time_stop_min?: number | null;
  readonly why?: readonly string[];
  readonly reason?: string;
  readonly agreeing?: readonly string[];
  readonly status?: string | null;
  readonly exit_premium?: number | null;
  readonly mark?: number | null;
  readonly pnl_per_lot?: number | null;
  readonly pnl?: number | null;
  readonly confirmation?: string | null;
  readonly exit_ts?: string | null;
  readonly source?: string;
  /** The system's own simulated trade, drawn only on a day the agents took none (owner 2026-12-07). */
  readonly sim?: boolean;
  readonly mode?: string;
  readonly lots?: number | null;
  readonly lot?: number | null;
  readonly costs?: number | null;
  readonly pnl_gross?: number | null;
  readonly pnl_net?: number | null;
  /** Trap reversals (runner exit): each sale — half at the first target, the runner on its trail. */
  readonly legs?: readonly {
    readonly lots: number;
    readonly exit_premium: number;
    readonly why: string;
    readonly ts?: string;
  }[];
  /** Each trailing-stop move (owner 2026-12-14 11:39): the futures level and its estimated premium. */
  readonly stop_moves?: readonly {
    readonly ts?: string | null;
    readonly stop_fut?: number | null;
    readonly stop_premium?: number | null;
    readonly estimated?: boolean;
    readonly reason?: string | null;
  }[];
  /** The same trade with every lot sold at the first target, for the exit comparison. */
  readonly fixed_arm?: {
    readonly status: string;
    readonly exit_premium: number;
    readonly pnl_net: number;
  } | null;
  readonly runner_view?: string | null;
  /** Dynamic Trade Management Engine: each partial / full exit's audit (rule, score, evidence). */
  readonly exit_audits?: readonly {
    readonly timestamp?: string;
    readonly action?: string;
    readonly filled_lots?: number;
    readonly fill_price?: number;
    readonly triggered_exit_rule?: string;
    readonly conditions?: readonly string[];
    readonly continuation_score?: number | null;
    readonly band?: string | null;
    readonly price_action?: string | null;
    readonly orderflow?: string | null;
    readonly delta?: string | null;
    readonly fut?: number | null;
    readonly mfe_pts?: number | null;
  }[];
  /** The previous exit rules on the same trade (the comparison arm). */
  readonly legacy_arm?: {
    readonly pnl_net: number | null;
    readonly exits?: readonly {
      readonly ts: string;
      readonly lots: number;
      readonly price: number;
      readonly reason: string;
    }[];
  } | null;
  readonly t1_fut?: number | null;
  readonly t2_fut?: number | null;
  readonly regime?: string | null;
  readonly archetype?: string | null;
  readonly evidence?: readonly string[];
  readonly at_level?: string | null;
  readonly p_win_shadow?: number | null;
  readonly room_pts?: number | null;
  readonly next_level?: {
    readonly price: number;
    readonly sources: readonly string[];
  } | null;
}
export interface ExpiryTable {
  readonly expiry: string;
  readonly label: string;
  readonly monthly: boolean;
  readonly snapshot_ts: string | null;
  readonly spot?: number | null;
  readonly vix?: number | null;
  readonly rows: readonly Omit<ChainRow, "expiry">[];
  readonly pending?: string;
}
export interface EodIndicators {
  readonly session_date: string;
  readonly session_type: string | null;
  readonly vwap: number | null;
  readonly vwap_stddev: number | null;
  readonly poc: number | null;
  readonly poc_strength: number | null;
  readonly vah: number | null;
  readonly val: number | null;
  readonly shape: string | null;
  readonly high: number | null;
  readonly low: number | null;
  readonly close: number | null;
  readonly total_volume: number | null;
  readonly tier: string | null;
  readonly lot_size: number | null;
}
export interface OptionsDeskView {
  readonly iv_atm: number | null;
  readonly atm_strike: number | null;
  readonly expiry: string | null;
  readonly basis: number | null;
  readonly pcr_oi: number | null;
  readonly pcr_vol: number | null;
  readonly pcr_change: number | null;
  readonly max_pain: { price: number; flat: boolean; label: string } | null;
  readonly gamma: {
    call_wall: number | null;
    put_wall: number | null;
    validated: boolean;
    convention: string;
  } | null;
  readonly iv_walls:
    readonly { strike: number; kind: string; strength: number }[] | null;
  readonly writers: {
    nwb: unknown;
    rr25: number | null;
    bf25: number | null;
  } | null;
  readonly oi_walls:
    | readonly {
        strike: number;
        role: string;
        state: string;
        concentration: number | null;
      }[]
    | null;
  readonly straddle_em: unknown;
  readonly filter: {
    strikes_requested: number;
    after_liquidity: number;
    after_sanity: number;
    removed: readonly { strike: number; type: string; reason: string }[];
  } | null;
  readonly quality_flags: readonly string[] | null;
}

export interface ChainRow {
  readonly expiry: string;
  readonly strike: number;
  readonly type: string;
  readonly ltp: number | null;
  readonly bid: number | null;
  readonly ask: number | null;
  readonly volume: number | null;
  readonly oi: number | null;
  readonly oi_change: number | null;
  readonly iv: number | null;
  readonly delta: number | null;
  readonly gamma: number | null;
  readonly theta: number | null;
  readonly vega: number | null;
  readonly ltp_ch?: number | null;
}
export interface JournalRow {
  readonly trade_id: string;
  readonly mode: string;
  readonly seq: number;
  readonly event: string;
  readonly ts: string;
  readonly price: number | null;
  readonly lots: number | null;
  readonly stop: number | null;
  readonly target: number | null;
  readonly description: string;
}
export interface Eod {
  readonly session: {
    readonly date: string;
    readonly type: string | null;
    readonly lot_size: number | null;
  } | null;
  readonly reason?: string;
  readonly bars: readonly EodBar[];
  readonly indicators: EodIndicators | null;
  readonly previous: readonly EodIndicators[];
  readonly profile: readonly {
    price: number;
    buy: number;
    sell: number;
    uncl: number;
  }[];
  readonly naked_pocs: readonly { origin: string; price: number }[];
  readonly options: {
    readonly snapshot_ts: string | null;
    readonly rows: readonly ChainRow[];
    readonly spot?: number | null;
    readonly vix?: number | null;
    /** Live only: the Options desk's own outputs on the newest chain (Options §4–§5). */
    readonly desk?: OptionsDeskView;
    readonly expiry?: string | null;
    /** Live only: every recorded expiry's newest chain (weekly, this month, next month). */
    readonly expiries?: readonly ExpiryTable[];
    /** The Options desk's input check failed (chain older than its limit, or the live view not updating). */
    readonly stalled?: boolean;
    readonly stalled_reason?: string | null;
  };
  readonly journal: readonly JournalRow[];
  readonly research: readonly {
    test: string;
    run_at: string;
    sessions: number;
    verdict: string;
    window: (string | null)[];
  }[];
  readonly settings?: Readonly<
    Record<string, readonly { key: string; value: unknown }[]>
  >;
  readonly vwap_curve?: {
    readonly tier: string;
    readonly method: string;
    readonly values: readonly (number | null)[];
    readonly sigma?: readonly (number | null)[];
    readonly bands?: readonly number[];
  };
  /** Live only: Indicators desk fields beyond levels (profile vs prior, auction state, IB, VWAP band state). */
  readonly ind_live?: {
    readonly profile_vs_prior: string | null;
    readonly rolling: {
      minutes: number;
      poc: number | null;
      vah: number | null;
      val: number | null;
    } | null;
    readonly auction: Readonly<Record<string, unknown>> | null;
    readonly registry: Readonly<Record<string, unknown>> | null;
    readonly vwap: Readonly<Record<string, unknown>> | null;
    readonly quality: Readonly<Record<string, unknown>> | null;
  };
  readonly profile_prev?: readonly {
    price: number;
    buy: number;
    sell: number;
    uncl: number;
  }[];
  readonly levels?: readonly EodZone[];
  readonly ladder?: readonly {
    price: number;
    bought: number;
    sold: number;
    uncl: number;
  }[];
  readonly display?: {
    readonly show_cluster_zones: boolean;
  };
  /** Present only in session: written every second by galadriel-live from the recording (no START needed). */
  readonly live?: {
    readonly ts: string;
    readonly data_ts: string | null;
    readonly lag_sec: number | null;
    readonly records: number;
    readonly data_state: string | null;
    readonly flags: readonly string[];
    readonly price: number | null;
    readonly status?:
      "PRE_OPEN" | "WAITING" | "LIVE" | "CATCHING_UP" | "STALLED" | "CLOSED";
    readonly phase?: "PRE_OPEN" | "OPEN" | "CLOSED";
    readonly desks?: Readonly<
      Record<string, { ok: boolean; age_sec: number | null; reason: string }>
    >;
    /** Set by the gateway when the view stopped updating: the view is shown frozen from this time. */
    readonly frozen_since?: string;
  };
  readonly orderbook?: ObSnap;
  /** Live view terminal (UI_SPEC §1.4 FLOW / LEVELS / SYSTEM / ERROR lines; templated). */
  readonly terminal?: readonly {
    ts: string;
    mode: string;
    category: string;
    severity: string;
    message: string;
  }[];
  readonly history?: readonly EodBar[];
  readonly sr?: readonly SrZone[];
  /** The chart's support / resistance (engine/ind/key_levels.py): ≤ 3 a side, strongest first by rank. */
  readonly key_levels?: readonly KeyLevel[];
  /** The 3 supports + 3 resistances by weighted confluence (owner 2026-12-12): drawn in place of key_levels. */
  readonly sr_zones?: readonly KeyLevel[];
  /** Who won each completed 5-minute candle on order flow (engine/ind/candle_winner.py; owner 2026-12-21 12:38). */
  readonly candle_winners?: readonly CandleWinner[];
  /** Who won each 5-minute touch of a level (engine/ind/touch_analysis.py, owner 2026-12-17): display only. */
  readonly touches?: Touches | null;
  /** The S/R battle engine (engine/ind/sr_battle.py): verdicts, dominance, setups. Display only. */
  readonly battle?: Battle | null;
  /** An archived session: the S/R battle signals of it and every earlier session (kept for good). */
  readonly archived_signals?: readonly BattleSignal[];
  /** Expected range of the day (engine/ind/expected_range.py): bands from the open and the live projection. */
  readonly expected_range?: {
    today: ExpectedBands | null;
    days: readonly ExpectedBands[];
    calibration?: string | null;
  } | null;
  /** The level map's summary: live level count and the options walls (engine/ind/level_map.py). */
  readonly level_map?: {
    levels: number;
    retired: number;
    walls: readonly {
      kind: string;
      strike: number;
      state: string;
      since: string;
      from?: number | null;
      futures_price: number;
    }[];
  };
  /** Low-volume nodes near price (previous day, week composite, today): price tends to move fast through them. */
  readonly fast_zones?: readonly {
    low: number;
    high: number;
    sources: readonly string[];
  }[];
  /** Weekly composite volume profile [price low, volume]: the previous calendar week's Monday → yesterday. */
  readonly profile_week?: readonly (readonly [number, number])[];
  /** Buy / Sell tags (engine/plumbing/opportunities.py) and the AI agent's actual PAPER trades (TAKEN). */
  readonly signals?: readonly Signal[];
  readonly signals_summary?: {
    readonly opportunities: number;
    readonly closed: number;
    readonly wins: number;
    readonly pnl_per_lot: number;
    readonly not_qualified: Readonly<Record<string, number>>;
  };
  /** Resting order book (live only; never archived). */
  readonly book?: {
    readonly bids: readonly { price: number; qty: number; orders: number }[];
    readonly asks: readonly { price: number; qty: number; orders: number }[];
    readonly valid: boolean;
  };
}
/** One merged support/resistance zone (Options §4.10 scoring over archived levels). */
export interface EodZone {
  readonly low: number;
  readonly high: number;
  readonly role: string;
  readonly strength: number;
  readonly class: string;
  readonly sources: readonly string[];
  readonly families: readonly string[];
}

export function useEod(): { eod: Eod | null; error: string | null } {
  const [eod, setEod] = useState<Eod | null>(null);
  const [error, setError] = useState<string | null>(null);
  const liveRef = useRef(false);
  useEffect(() => {
    let dead = false;
    const load = async (): Promise<void> => {
      try {
        const r = await fetch("/api/eod", {
          cache: "no-store",
          credentials: "same-origin",
        });
        if (r.status === 401) {
          location.href = `/login?next=${encodeURIComponent(location.pathname)}`;
          return;
        }
        if (!r.ok) throw new Error(`HTTP ${String(r.status)}`);
        const body = (await r.json()) as Eod;
        liveRef.current = body.live !== undefined;
        if (!dead) {
          setEod(body);
          setError(null);
        }
      } catch (e) {
        if (!dead) setError(e instanceof Error ? e.message : "unavailable");
      }
    };
    // in session the live view refreshes every second, so poll every 2 s; otherwise once a minute, which
    // also picks up the live view within a minute of the recorder starting
    let timer = 0;
    const tick = async (): Promise<void> => {
      await load();
      if (!dead)
        timer = window.setTimeout(
          () => void tick(),
          liveRef.current ? 2_000 : 60_000,
        );
    };
    void tick();
    return () => {
      dead = true;
      window.clearTimeout(timer);
    };
  }, []);
  return { eod, error };
}

export function num(v: unknown, dp = 2): string {
  if (v === null || v === undefined) return "—";
  if (typeof v === "number")
    return v.toLocaleString("en-IN", {
      maximumFractionDigits: dp,
      minimumFractionDigits: 0,
    });
  if (Array.isArray(v)) return v.join(", ");
  if (typeof v === "string" || typeof v === "boolean") return String(v);
  return JSON.stringify(v);
}

export interface ExpectedBands {
  readonly day?: string;
  readonly open: number;
  readonly sigma_pct: number;
  readonly sigma_pts: number;
  readonly source: string;
  readonly up: { p50: number; p80: number; p90: number };
  readonly down: { p50: number; p80: number; p90: number };
  readonly range_pts: { p50: number; p80: number; p90: number };
  readonly vix_open?: number | null;
  readonly actual?: { high: number; low: number };
  readonly live?: {
    high: number;
    low: number;
    range_used: number;
    minute: number;
    p_high_in?: number;
    p_low_in?: number;
    n?: number;
    proj_high: { p50: number; p80: number };
    proj_low: { p50: number; p80: number };
  };
}
