import { useState } from "react";

import {
  BattleSection,
  touchKey,
  type BattleLevel,
  type BattleTouch,
} from "./Battle";

/** The battle engine's readings, looked up by touch key / level id (owner 2026-12-17 23:46). */
export interface BattleCtx {
  readonly touches: ReadonlyMap<string, BattleTouch>;
  readonly levels: ReadonlyMap<string, BattleLevel>;
  readonly names: Readonly<Record<string, string>>;
}

/** Who won each 5-minute touch of a support / resistance level (engine/ind/touch_analysis.py, owner 2026-12-17).
 * Display only. Bubbles are drawn for closed candles; the forming candle's live verdict is shown in the levels card. */

export type TouchFactors = Readonly<Record<string, number>>;
export interface Touch {
  readonly level_id: string;
  readonly level: number;
  readonly band: readonly [number, number];
  readonly role: string;
  readonly level_state?: string;
  readonly t: string;
  readonly start: number;
  readonly approach: string;
  /** WICK · BODY_ON_LEVEL · CROSS · NEAR (owner 2026-12-17 08:45: bodies lying on the level count too). */
  readonly touch_type?: string;
  readonly outcome: string;
  readonly rejected: boolean;
  readonly winner: "BUYERS" | "SELLERS";
  readonly marginal: boolean;
  /** Price action, order flow and positioning point opposite ways (owner 2026-12-17 13:29). */
  readonly contested?: boolean;
  readonly groups?: Readonly<Record<string, number | null>>;
  readonly score: number;
  readonly S: number;
  readonly coverage: number;
  readonly factors: TouchFactors;
  readonly weights: TouchFactors;
  readonly candle: {
    o: number;
    h: number;
    l: number;
    c: number;
    volume: number;
    delta: number | null;
    delta_pct: number | null;
    delta_z: number | null;
    relative_volume: number | null;
    volume_vs_previous_touch: string | null;
    previous_touch_volume?: number | null;
    wicks: { lower: number; upper: number };
  };
  readonly footprint: {
    sold_at_bid_in_band: number;
    bought_at_ask_in_band: number;
    aggression: number | null;
    absorption: boolean;
  };
  readonly orderbook: { imbalance_l5_mean: number | null; samples: number };
  readonly options: {
    buildup: readonly {
      strike: number;
      type: string;
      premium_change: number;
      oi_change: number;
      pattern: string;
      meaning: string;
    }[];
    writers: Writers | null;
  };
  readonly futures: {
    price_change: number;
    oi_change: number;
    pattern: string;
  } | null;
  readonly profile: {
    near: readonly string[];
    poc?: number | null;
    vah?: number | null;
    val?: number | null;
  };
  readonly notes: readonly string[];
}
export interface Writers {
  readonly strikes: readonly number[];
  readonly state: string;
  readonly lean: number;
  readonly put_oi_added_winning: number;
  readonly call_oi_added_winning: number;
  readonly gamma_oi: number;
  readonly delta_weighted_oi_change: number;
  readonly since?: string | null;
}
export interface LevelRow {
  readonly id: string;
  readonly label: string;
  readonly drawn?: boolean;
  readonly price: number;
  readonly low: number;
  readonly high: number;
  readonly role: string;
  readonly state?: string;
  readonly flips: number;
  readonly flipped: boolean;
  readonly touches: number;
  readonly buyers_won: number;
  readonly sellers_won: number;
  readonly dominant: string;
  readonly score: number | null;
  readonly last_winner: string | null;
  readonly last_rejected: boolean | null;
  readonly delta_since_first_touch: number | null;
  readonly first_touch?: string | null;
  readonly hold_probability: number;
  readonly live: { winner: string; score: number; outcome: string } | null;
  readonly writers: Writers | null;
  readonly current: boolean;
  readonly dist: number | null;
  /** Will it hold the next test (owner 2026-12-17 13:29): research priors, graded live. */
  readonly strength?: Strength;
}
export interface Strength {
  readonly label: "STRONG" | "WEAK" | "NEUTRAL";
  readonly p_hold: number;
  readonly score: number;
  readonly coverage: number;
  readonly factors: Readonly<Record<string, number>>;
  readonly reasons: readonly string[];
}
export interface FavRow {
  readonly strike: number;
  readonly symbol: string;
  readonly ltp: number | null;
  readonly bid: number | null;
  readonly ask: number | null;
  readonly spread_pct: number | null;
  readonly oi: number | null;
  readonly oi_change: number | null;
  readonly iv: number | null;
  readonly delta: number | null;
  readonly theta: number | null;
  readonly today: string;
  readonly today_meaning: string;
  readonly system_pick: boolean;
}
export interface Touches {
  readonly timeframe: string;
  readonly touches: readonly Touch[];
  readonly live: readonly Touch[];
  readonly levels: readonly LevelRow[];
  readonly current_level: string | null;
  readonly strength_record?: { graded: number; right: number };
  readonly favourable: {
    level: string;
    label?: string;
    side: string | null;
    why: string;
    delta_band?: readonly number[];
    rows: readonly FavRow[];
    note?: string;
  } | null;
}

const n = (v: number | null | undefined, d = 1): string =>
  v === null || v === undefined ? "—" : v.toFixed(d);
const big = (v: number | null | undefined): string =>
  v === null || v === undefined
    ? "—"
    : v.toLocaleString("en-IN", { maximumFractionDigits: 0 });
const words = (s: string | null | undefined): string =>
  s ? s.replaceAll("_", " ").toLowerCase() : "—";
const FACTOR_NAME: Record<string, string> = {
  outcome: "Outcome at the level",
  close_location: "Close location",
  rejection: "Wick rejection",
  delta: "Delta (z vs today)",
  cvd: "CVD slope / divergence",
  footprint: "Footprint in the band",
  volume: "Volume",
  orderbook: "Order book (L5)",
  options: "Options at the level",
  futures: "Futures buildup",
};

export function writersText(w: Writers | null | undefined): string {
  if (!w) return "—";
  if (w.state === "PUT_WRITERS_WINNING") return "Put writers winning";
  if (w.state === "CALL_WRITERS_WINNING") return "Call writers winning";
  if (w.state === "BOTH_WRITING") return "Both writing";
  if (w.state === "NO_BASELINE") return "Waiting for 09:15 chain";
  return "No writer winning";
}

/** The popover for one touch: structured, closes on any click on the chart (the chart owns that). */
export function TouchCard({
  t,
  onClose,
  onBack,
  battle,
}: {
  t: Touch;
  onClose: () => void;
  /** Back to the group's list (a bubble that stands for several touches). */
  onBack?: (() => void) | undefined;
  battle?: BattleCtx | undefined;
}): React.JSX.Element {
  const bt = battle?.touches.get(touchKey(t.level_id, t.start));
  const buy = bt ? bt.verdict.side === "BUYERS" : t.winner === "BUYERS";
  const c = t.candle;
  return (
    <div
      className={`sig-card touch-card ${buy ? "ce" : "pe"}`}
      onPointerDown={(e) => {
        e.stopPropagation();
      }}
    >
      <button
        type="button"
        className="close"
        onClick={onClose}
        aria-label="Close"
      >
        ×
      </button>
      {onBack ? (
        <button type="button" className="tb-back" onClick={onBack}>
          ‹ all touches in this bubble
        </button>
      ) : null}
      {bt && battle ? (
        <BattleSection
          bt={bt}
          lv={battle.levels.get(t.level_id)}
          names={battle.names}
        />
      ) : null}
      <b>
        {bt ? "Touch analysis (first pass): " : "♛ "}
        {t.winner === "BUYERS" ? "Buyers" : "Sellers"} won · score{" "}
        {String(t.score)}
        {t.marginal ? " (marginal)" : ""}
        {t.contested ? " · contested" : ""}
      </b>
      {t.groups ? (
        <div className="muted">
          {Object.entries(t.groups)
            .filter(([, v]) => v !== null)
            .map(
              ([g, v]) =>
                `${g.replace("_", " ")} ${(v ?? 0) > 0 ? "+" : ""}${(v ?? 0).toFixed(2)}`,
            )
            .join(" · ")}{" "}
          (+ buyers, − sellers)
        </div>
      ) : null}
      <div className="muted">
        {t.t.slice(11, 16)} IST 5-minute candle · {t.role.toLowerCase()}{" "}
        {t.level.toFixed(1)} ({t.band[0].toFixed(1)}–{t.band[1].toFixed(1)}) ·{" "}
        {words(t.touch_type)} · {words(t.approach)} · {words(t.outcome)}
        {t.rejected ? " · rejection" : ""}
      </div>
      <table>
        <tbody>
          <tr>
            <td>Candle</td>
            <td>
              O {n(c.o)} H {n(c.h)} L {n(c.l)} C {n(c.c)} · wicks lower{" "}
              {String(Math.round(c.wicks.lower * 100))}% / upper{" "}
              {String(Math.round(c.wicks.upper * 100))}%
            </td>
          </tr>
          <tr>
            <td>Delta · CVD</td>
            <td>
              {big(c.delta)} ({n(c.delta_pct)}% of volume) · z {n(c.delta_z, 2)}
            </td>
          </tr>
          <tr>
            <td>Volume</td>
            <td>
              {big(c.volume)} · {n(c.relative_volume, 2)}× today&apos;s median
              {c.volume_vs_previous_touch
                ? ` · ${c.volume_vs_previous_touch.toLowerCase()} than the previous touch (${big(c.previous_touch_volume)})`
                : " · first touch"}
            </td>
          </tr>
          <tr>
            <td>Footprint at level</td>
            <td>
              bought {big(t.footprint.bought_at_ask_in_band)} / sold{" "}
              {big(t.footprint.sold_at_bid_in_band)} · aggression{" "}
              {n(t.footprint.aggression, 2)}
              {t.footprint.absorption ? " · absorption" : ""}
            </td>
          </tr>
          <tr>
            <td>Order book</td>
            <td>
              L5 imbalance {n(t.orderbook.imbalance_l5_mean, 2)} (
              {String(t.orderbook.samples)} samples)
            </td>
          </tr>
          <tr>
            <td>Writers at level</td>
            <td>
              {writersText(t.options.writers)}
              {t.options.writers
                ? ` since ${t.options.writers.since ?? "09:15"} · strikes ${t.options.writers.strikes.join(", ")} · γ×OI ${big(t.options.writers.gamma_oi)} · Δ-weighted OI chg ${big(t.options.writers.delta_weighted_oi_change)}`
                : ""}
            </td>
          </tr>
          <tr>
            <td>Option buildup (candle)</td>
            <td>
              {t.options.buildup.length === 0
                ? "—"
                : t.options.buildup
                    .map(
                      (b) =>
                        `${String(b.strike)} ${b.type}: ${words(b.pattern)} (${b.meaning}; prem ${b.premium_change >= 0 ? "+" : ""}${b.premium_change.toFixed(1)}, OI ${b.oi_change >= 0 ? "+" : ""}${big(b.oi_change)})`,
                    )
                    .join(" · ")}
            </td>
          </tr>
          <tr>
            <td>Futures</td>
            <td>
              {t.futures
                ? `${words(t.futures.pattern)} (price ${n(t.futures.price_change)}, OI ${big(t.futures.oi_change)})`
                : "—"}
            </td>
          </tr>
          <tr>
            <td>Volume profile</td>
            <td>
              {t.profile.near.length > 0
                ? `level at ${t.profile.near.join(", ")}`
                : "not at POC / VAH / VAL"}
            </td>
          </tr>
        </tbody>
      </table>
      <table className="touch-factors">
        <tbody>
          {Object.entries(t.factors).map(([k, v]) => (
            <tr key={k}>
              <td>{FACTOR_NAME[k] ?? k}</td>
              <td className={v > 0 ? "up" : v < 0 ? "down" : ""}>
                {v >= 0 ? "+" : ""}
                {v.toFixed(2)} × {(t.weights[k] ?? 0).toFixed(2)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {t.notes.length > 0 ? (
        <div className="muted">{t.notes.join(" · ")}</div>
      ) : null}
      <div className="muted">
        Combined {t.S >= 0 ? "+" : ""}
        {t.S.toFixed(2)} (+ buyers, − sellers) · data coverage{" "}
        {String(Math.round(t.coverage * 100))}% · display only
      </div>
    </div>
  );
}

/** Card 1: every level, its touches and who is winning there; the level price is at is highlighted. */
export function LevelsCard({
  tc,
}: {
  tc: Touches | undefined | null;
}): React.JSX.Element {
  const rows = tc?.levels ?? [];
  return (
    <div className="card lt-card">
      <b>Support / resistance touches (5-minute)</b>
      <div className="lt-scroll">
        {rows.length === 0 ? (
          <div className="muted">
            No levels yet — the level map builds at the first bar.
          </div>
        ) : (
          <table className="lt-table">
            <thead>
              <tr>
                <th>Level</th>
                <th>Role</th>
                <th>Touches</th>
                <th>B / S won</th>
                <th>Dominant</th>
                <th>Score</th>
                <th>Rejection</th>
                <th>Δ since 1st touch</th>
                <th title="At the level's strike since the first chain after 09:15: OI added while the premium fell more than time decay explains">
                  Writers (since 09:15)
                </th>
                <th>Hold p</th>
                <th>Now</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr
                  key={r.id}
                  className={`${r.current ? "cur" : ""} ${r.flipped ? "flip" : r.role === "SUPPORT" ? "sup" : "res"}`}
                  title={`${r.id} · ${r.low.toFixed(1)}–${r.high.toFixed(1)} · ${r.state ?? ""}${r.flipped ? ` · flipped ${String(r.flips)}×` : ""}`}
                >
                  <td
                    className={r.drawn === false ? "lt-off" : ""}
                    title={
                      r.drawn === false
                        ? "Not among the 3 levels per side drawn now; S1–S3 / R1–R3 rank only the drawn levels"
                        : undefined
                    }
                  >
                    {r.label} {r.price.toFixed(0)}
                  </td>
                  <td>
                    {r.role === "SUPPORT" ? "S" : "R"}
                    {r.flipped ? " (flipped)" : ""}
                  </td>
                  <td>{String(r.touches)}</td>
                  <td>
                    {String(r.buyers_won)} / {String(r.sellers_won)}
                  </td>
                  <td
                    className={
                      r.dominant === "BUYERS"
                        ? "up"
                        : r.dominant === "SELLERS"
                          ? "down"
                          : ""
                    }
                  >
                    {r.dominant === "—"
                      ? "—"
                      : `♛ ${r.dominant === "BUYERS" ? "Buyers" : "Sellers"}`}
                  </td>
                  <td>{r.score === null ? "—" : String(r.score)}</td>
                  <td>
                    {r.last_rejected === null
                      ? "—"
                      : r.last_rejected
                        ? "yes"
                        : "no"}
                  </td>
                  <td
                    className={
                      (r.delta_since_first_touch ?? 0) > 0
                        ? "up"
                        : (r.delta_since_first_touch ?? 0) < 0
                          ? "down"
                          : ""
                    }
                  >
                    {r.delta_since_first_touch === null
                      ? "—"
                      : `${r.delta_since_first_touch > 0 ? "+" : ""}${big(r.delta_since_first_touch)}${r.first_touch ? ` since ${r.first_touch}` : ""}`}
                  </td>
                  <td>{writersText(r.writers)}</td>
                  <td>{`${String(Math.round(r.hold_probability * 100))}%`}</td>
                  <td>
                    {r.live
                      ? `live: ${r.live.winner === "BUYERS" ? "buyers" : "sellers"} ${String(r.live.score)}`
                      : r.current
                        ? "at level"
                        : r.dist === null
                          ? ""
                          : `${r.dist > 0 ? "+" : ""}${r.dist.toFixed(0)}`}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}

/** Card 2: the options the trading system would use at the level price is playing at. */
export function FavourableCard({
  tc,
}: {
  tc: Touches | undefined | null;
}): React.JSX.Element {
  const f = tc?.favourable ?? null;
  return (
    <div className="card lt-card">
      <b>Favourable options at the current level</b>
      <div className="lt-scroll">
        {!f ? (
          <div className="muted">
            Price is not at or near a level, or the chain is not in yet.
          </div>
        ) : f.side === null ? (
          <div className="muted">
            {f.label ?? f.level}: {f.why}
          </div>
        ) : (
          <>
            <div className={f.side === "CE" ? "up" : "down"}>
              {f.side} at {f.label ?? f.level} — {f.why} · system pick: delta{" "}
              {(f.delta_band ?? []).join("–")}, tightest spread
            </div>
            <table className="lt-table">
              <thead>
                <tr>
                  <th>Strike</th>
                  <th>LTP</th>
                  <th>Bid / Ask</th>
                  <th>Spread</th>
                  <th>OI</th>
                  <th>OI chg</th>
                  <th>IV</th>
                  <th>Δ</th>
                  <th>θ</th>
                  <th>Today</th>
                </tr>
              </thead>
              <tbody>
                {f.rows.map((r) => (
                  <tr key={r.symbol} className={r.system_pick ? "cur" : ""}>
                    <td>
                      {String(r.strike)} {f.side}
                      {r.system_pick ? " ★" : ""}
                    </td>
                    <td>{n(r.ltp)}</td>
                    <td>
                      {n(r.bid)} / {n(r.ask)}
                    </td>
                    <td>
                      {r.spread_pct === null
                        ? "—"
                        : `${r.spread_pct.toFixed(2)}%`}
                    </td>
                    <td>{big(r.oi)}</td>
                    <td>{big(r.oi_change)}</td>
                    <td>{n(r.iv)}</td>
                    <td>{n(r.delta, 2)}</td>
                    <td>{n(r.theta, 1)}</td>
                    <td>{r.today_meaning}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <div className="muted">{f.note ?? ""}</div>
          </>
        )}
      </div>
    </div>
  );
}

/** One bubble: the touches of one level in one cluster that the same side won (owner 2026-12-17 09:01). */
export interface TouchGroup {
  readonly key: string;
  readonly level_id: string;
  /** The battle engine's verdict when it has one (INCONCLUSIVE = an amber bubble), else the touch analysis'. */
  readonly winner: "BUYERS" | "SELLERS" | "INCONCLUSIVE";
  /** Oldest first. */
  readonly touches: readonly Touch[];
  /** Every touch of the cluster (both sides), for the popover's context. */
  readonly cluster: readonly Touch[];
}

/** A CLUSTER is a run of 5-minute touches of the same level with at most one candle between them (≤ 10 minutes
 * from one touch's candle to the next). Inside a cluster the touches each side won form ONE bubble per side: ten
 * touches with eight won by sellers and two by buyers show one "Sellers ×8" and one "Buyers ×2" bubble. */
export const CLUSTER_GAP_MIN = 10;

export function groupTouches(
  touches: readonly Touch[],
  verdictOf?: (t: Touch) => "BUYERS" | "SELLERS" | "INCONCLUSIVE" | undefined,
): TouchGroup[] {
  const side = (t: Touch): "BUYERS" | "SELLERS" | "INCONCLUSIVE" =>
    verdictOf?.(t) ?? t.winner;
  const byLevel = new Map<string, Touch[]>();
  for (const t of touches) {
    const a = byLevel.get(t.level_id) ?? [];
    a.push(t);
    byLevel.set(t.level_id, a);
  }
  const out: TouchGroup[] = [];
  for (const [lid, list] of byLevel) {
    const sorted = [...list].sort((a, b) => a.start - b.start);
    let cluster: Touch[] = [];
    const flush = (): void => {
      if (cluster.length === 0) return;
      for (const w of ["BUYERS", "SELLERS", "INCONCLUSIVE"] as const) {
        const mine = cluster.filter((t) => side(t) === w);
        if (mine.length > 0)
          out.push({
            key: `${lid}@${String(cluster[0]?.start ?? 0)}:${w}`,
            level_id: lid,
            winner: w,
            touches: mine,
            cluster: [...cluster],
          });
      }
      cluster = [];
    };
    for (const t of sorted) {
      const last = cluster.at(-1);
      if (last && t.start - last.start > CLUSTER_GAP_MIN) flush();
      cluster.push(t);
    }
    flush();
  }
  return out;
}

/** The popover of a bubble that stands for several touches: the list, and any touch's full analysis. */
export function TouchGroupCard({
  g,
  onClose,
  battle,
}: {
  g: TouchGroup;
  onClose: () => void;
  battle?: BattleCtx | undefined;
}): React.JSX.Element {
  const [sel, setSel] = useState<Touch | null>(
    g.touches.length === 1 ? (g.touches[0] ?? null) : null,
  );
  if (sel)
    return (
      <TouchCard
        t={sel}
        battle={battle}
        onClose={onClose}
        onBack={
          g.touches.length > 1
            ? () => {
                setSel(null);
              }
            : undefined
        }
      />
    );
  const buy = g.winner === "BUYERS";
  const who =
    g.winner === "BUYERS"
      ? "Buyers"
      : g.winner === "SELLERS"
        ? "Sellers"
        : "No side";
  const first = g.touches[0];
  const last = g.touches.at(-1);
  const avg = Math.round(
    g.touches.reduce((a, t) => a + t.score, 0) / Math.max(1, g.touches.length),
  );
  const other = g.cluster.length - g.touches.length;
  return (
    <div
      className={`sig-card touch-card ${buy ? "ce" : "pe"}`}
      onPointerDown={(e) => {
        e.stopPropagation();
      }}
    >
      <button
        type="button"
        className="close"
        onClick={onClose}
        aria-label="Close"
      >
        ×
      </button>
      <b>
        {g.winner === "INCONCLUSIVE" ? "" : "♛ "}
        {who} {g.winner === "INCONCLUSIVE" ? "clearly won" : "won"}{" "}
        {String(g.touches.length)} of {String(g.cluster.length)} touches · mean
        score {String(avg)}
      </b>
      <div className="muted">
        {first ? `${first.role.toLowerCase()} ${first.level.toFixed(1)}` : ""} ·{" "}
        {first?.t.slice(11, 16)}–{last?.t.slice(11, 16)} IST 5-minute candles
        {other > 0
          ? ` · ${String(other)} other touch${other > 1 ? "es" : ""} in this cluster (their own bubble)`
          : ""}
      </div>
      <table className="lt-table tg-list">
        <thead>
          <tr>
            <th>Candle</th>
            <th>Type</th>
            <th>Outcome</th>
            <th>Δ</th>
            <th>Vol vs prev</th>
            <th>Score</th>
          </tr>
        </thead>
        <tbody>
          {g.touches.map((t) => (
            <tr
              key={t.start}
              className="tg-row"
              onClick={() => {
                setSel(t);
              }}
            >
              <td>{t.t.slice(11, 16)}</td>
              <td>{words(t.touch_type)}</td>
              <td>
                {words(t.outcome)}
                {t.rejected ? " · rejection" : ""}
              </td>
              <td className={(t.candle.delta ?? 0) >= 0 ? "up" : "down"}>
                {big(t.candle.delta)}
              </td>
              <td>{words(t.candle.volume_vs_previous_touch)}</td>
              <td>{String(t.score)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="muted">
        Click a row for that candle&apos;s full analysis.
      </div>
    </div>
  );
}
