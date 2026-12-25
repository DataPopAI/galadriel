/** A number to fixed decimals, or "—" when it is missing (a null field must never break the dashboard). */
export function fx(v: number | null | undefined, d: number): string {
  return v === null || v === undefined || !Number.isFinite(v)
    ? "—"
    : v.toFixed(d);
}
import type { LevelRow, Touches } from "./LevelTouch";

/** The S/R battle engine's output (engine/ind/sr_battle.py, owner 2026-12-17 23:46). Display only: a signal here is
 * never sent to the Risk Desk or Execution. Touch verdict, level dominance and signal are three separate things. */

export interface BattleGroup {
  readonly e: number;
  readonly r: number;
  readonly buyer: number;
  readonly seller: number;
  readonly detail: Readonly<Record<string, unknown>>;
}
export interface Gate {
  readonly n: number;
  readonly gate: string;
  readonly pass: boolean;
  readonly why: string;
}
export interface Decision {
  readonly status: string;
  readonly family: string | null;
  readonly direction: "BUY" | "SELL" | null;
  readonly gates: readonly Gate[];
  readonly role?: string;
  readonly why?: readonly string[];
  readonly setup_score?: number;
  readonly entry?: number;
  readonly invalidation?: number;
  readonly target?: number | null;
  readonly rr?: number | null;
  readonly countertrend?: boolean;
  readonly signal_id?: string;
  readonly economics?: {
    symbol?: string;
    gain_per_lot: number;
    cost_per_lot: number;
    edge_ok: boolean;
  } | null;
}
export interface Dominance {
  readonly side: "BUYERS" | "SELLERS" | "MIXED";
  readonly buyer: number | null;
  readonly seller: number | null;
  readonly touches: number;
  readonly buyer_wins?: number;
  readonly seller_wins?: number;
  readonly inconclusive?: number;
  readonly shift: string | null;
}
export interface BattleTouch {
  readonly level_id: string;
  readonly level: number;
  readonly t: string;
  readonly start: number;
  readonly approach: string | null;
  readonly outcome: string | null;
  readonly groups: Readonly<Record<string, BattleGroup>>;
  readonly buyer: number;
  readonly seller: number;
  readonly D: number;
  readonly coverage: number;
  readonly missing: readonly string[];
  readonly verdict: {
    side: "BUYERS" | "SELLERS" | "INCONCLUSIVE";
    why: readonly string[];
    lean?: string;
  };
  readonly decision?: Decision;
  readonly decided_live?: boolean;
  readonly restored?: boolean;
  readonly battle_role?: string;
}
export interface BattleEvent {
  readonly kind: string;
  readonly t: string;
  readonly bias?: string;
  readonly displacement_atr?: number;
  readonly flow?: string | null;
  readonly to?: string;
}
export interface BattleLevel {
  readonly id: string;
  readonly price: number;
  readonly low: number;
  readonly high: number;
  readonly role: string;
  readonly flipped: boolean;
  readonly map_state?: string;
  readonly quality?: {
    score: number;
    parts: Readonly<Record<string, unknown>>;
  };
  readonly dominance: Dominance;
  readonly last_touch: {
    t: string;
    verdict: string;
    D: number;
    outcome: string | null;
    near_gap?: number | null;
  } | null;
  readonly rejection: number | null;
  readonly fakeouts: number;
  readonly fakeout_last: string | null;
  readonly break_state: string | null;
  readonly events: readonly BattleEvent[];
  readonly live: { verdict: string; D: number; status: string } | null;
  readonly signal: string;
  readonly reversal?: {
    family: string;
    status: string;
    why?: readonly string[];
  } | null;
  readonly pullback?: {
    family: string;
    status: string;
    why?: readonly string[];
  } | null;
  readonly last_decision?: string | null;
  readonly current: boolean;
  readonly dist: number | null;
  /** Evidence layer (owner 2026-12-21 01:30): build-up toward a break, display only. */
  readonly buildup?: {
    score: number;
    direction: string;
    agree: string[];
    eligible: boolean;
    overlap_measured: boolean;
    families: Record<
      string,
      { score: number; weight?: number; features: Record<string, number> }
    >;
  } | null;
}
export interface SignalOption {
  readonly type: "CE" | "PE";
  readonly symbol: string | null;
  readonly strike: number;
  readonly buy_at: number;
  readonly bid: number;
  readonly delta: number;
  readonly spread_pct: number | null;
  readonly lot: number | null;
  readonly cost_per_lot: number | null;
  readonly est_at_stop: number | null;
  readonly est_at_target: number | null;
}
const optLine = (o: SignalOption): string =>
  `BUY ${fx(o.strike, 0)} ${o.type} at ${fx(o.buy_at, 2)} (ask, Δ ${fx(o.delta, 2)}` +
  `${o.spread_pct === null ? "" : `, spread ${fx(o.spread_pct, 2)}%`})` +
  (o.cost_per_lot === null
    ? ""
    : ` · ₹${fx(o.cost_per_lot, 0)} per lot of ${String(o.lot)}`) +
  ` · est. ${o.est_at_target === null ? "—" : fx(o.est_at_target, 2)} at target, ` +
  `${o.est_at_stop === null ? "—" : fx(o.est_at_stop, 2)} at stop`;
export interface BattleSignal {
  readonly id: string;
  readonly family: string;
  readonly direction: "BUY" | "SELL";
  readonly level_id: string;
  /** null on signals read back from earlier sessions (galadriel.sr_battle_signals) */
  readonly level: number | null;
  readonly t: string;
  readonly entry: number;
  readonly invalidation: number;
  readonly target: number | null;
  readonly rr: number | null;
  readonly score: number;
  readonly D: number | null;
  readonly state: string;
  readonly result?: string;
  readonly option?: SignalOption | null;
  readonly trigger?: string;
  readonly r_multiple?: number | null;
  readonly warning_1m?: { t: string; price: number; why: string } | null;
  readonly withdrawn_1m?: readonly string[];
  readonly absorbed_1m?: readonly string[];
  readonly warning_pressure?: {
    t: string;
    price: number;
    score: number;
    why: string;
  } | null;
  readonly past?: boolean;
  readonly exit?: {
    t: string | null;
    price: number | null;
    result: string | null;
  } | null;
  readonly warning?: {
    t: string;
    action: string;
    why: readonly string[];
    price: number;
    open_gain_pts: number;
  } | null;
  readonly confidence?: string | null;
  readonly history: readonly { t: string; state: string; why: string }[];
}
export interface FavRow2 {
  readonly type: "CE" | "PE";
  readonly symbol?: string;
  readonly strike: number;
  readonly ltp: number | null;
  readonly bid: number;
  readonly ask: number;
  readonly spread: number;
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
  readonly suits: boolean;
  readonly reason: string;
  /** owner 2026-12-25: the greeks scorer's numbers (engine/opt/option_score.py) */
  readonly gain?: number;
  readonly loss?: number;
  readonly payoff?: number | null;
  readonly return_pct?: number;
  readonly score?: number;
  readonly expiry?: string | null;
}
export interface Battle {
  readonly atr5: number | null;
  readonly threshold: number;
  readonly weights: Readonly<Record<string, number>>;
  readonly group_names: Readonly<Record<string, string>>;
  readonly touches: readonly BattleTouch[];
  readonly live: readonly BattleTouch[];
  readonly levels: readonly BattleLevel[];
  readonly signals: readonly BattleSignal[];
  readonly active_signals: readonly BattleSignal[];
  readonly past_signals?: readonly BattleSignal[];
  readonly favourable: {
    rows: readonly FavRow2[];
    for: string | null;
    why: string;
    held?:
      | (SignalOption & {
          signal_id: string;
          bid_now: number | null;
          premium_change: number | null;
        })
      | null;
  };
  readonly display_only: string;
  readonly grading?: Grading;
}
interface FamilyGrade {
  readonly n: number;
  readonly target: number;
  readonly stopped: number;
  readonly time: number;
  readonly r: number;
  readonly sessions?: number;
}
export interface Grading {
  readonly today: {
    verdicts_graded: number;
    right: number;
    wrong: number;
    flat: number;
    signals_done: number;
    by_family: Readonly<Record<string, FamilyGrade>>;
  };
  readonly previous: {
    by_family?: Readonly<Record<string, FamilyGrade>>;
    verdicts?: Readonly<Record<string, number>>;
  };
}

/** One line: how the verdicts and signals have done — today and in earlier sessions (live grading). */
function gradeLine(g: Grading | undefined): string {
  if (!g) return "";
  const t = g.today;
  const fams = (
    m: Readonly<Record<string, FamilyGrade>> | undefined,
  ): string => {
    const v = Object.values(m ?? {});
    if (v.length === 0) return "none finished";
    const n = v.reduce((a, x) => a + x.n, 0);
    const hit = v.reduce((a, x) => a + x.target, 0);
    const r = v.reduce((a, x) => a + x.r, 0);
    return `${String(hit)}/${String(n)} reached target, ${r >= 0 ? "+" : ""}${r.toFixed(1)}R`;
  };
  const pv = g.previous.verdicts ?? {};
  const pr = pv["RIGHT"] ?? 0;
  const pw = pv["WRONG"] ?? 0;
  const pf = pv["FLAT"] ?? 0;
  return (
    `Graded today: verdicts ${String(t.right)} right / ${String(t.wrong)} wrong / ${String(t.flat)} flat; signals ${fams(t.by_family)}` +
    ` · earlier sessions: verdicts ${String(pr)}/${String(pw)}/${String(pf)}; signals ${fams(g.previous.by_family)}`
  );
}

const FAMILY: Record<string, string> = {
  A_SUPPORT_REJECTION_BUY: "Support rejection BUY",
  B_RESISTANCE_REJECTION_SELL: "Resistance rejection SELL",
  C_BREAKOUT_RETEST_BUY: "Breakout-retest BUY",
  D_BREAKDOWN_RETEST_SELL: "Breakdown-retest SELL",
  E_BREAKOUT_PULLBACK_BUY: "Breakout 1-min pullback BUY",
  F_BREAKDOWN_PULLBACK_SELL: "Breakdown 1-min pullback SELL",
  G_FAILED_BREAKDOWN_BUY: "Failed-breakdown reversal BUY",
  I_FAST_BREAKOUT_BUY: "Fast breakout BUY",
  J_FAST_BREAKDOWN_SELL: "Fast breakdown SELL",
  H_FAILED_BREAKOUT_SELL: "Failed-breakout reversal SELL",
  K_TRAPPED_SELLERS_BUY: "Trapped sellers BUY",
  L_TRAPPED_BUYERS_SELL: "Trapped buyers SELL",
  M_EARLY_BREAKOUT_BUY: "Early 1-min breakout BUY",
  N_EARLY_BREAKDOWN_SELL: "Early 1-min breakdown SELL",
  O_REBREAK_BUY: "Contested breakout resolved BUY",
  P_REBREAK_SELL: "Contested breakdown resolved SELL",
};
export const familyName = (f: string | null | undefined): string =>
  f ? (FAMILY[f] ?? f) : "—";
const words = (s: string | null | undefined): string =>
  s ? s.replaceAll("_", " ").toLowerCase() : "—";
const n0 = (x: number | null | undefined): string =>
  x === null || x === undefined ? "—" : x.toFixed(0);
const big = (x: number | null | undefined): string => {
  if (x === null || x === undefined) return "—";
  const a = Math.abs(x);
  return a >= 1e5 ? `${(x / 1e5).toFixed(1)}L` : x.toFixed(0);
};
const sideCls = (s: string | null | undefined): string =>
  s === "BUYERS" || s === "BUY"
    ? "up"
    : s === "SELLERS" || s === "SELL"
      ? "down"
      : "amb";
const sideWord = (s: string | null | undefined): string =>
  s === "BUYERS"
    ? "Buyers"
    : s === "SELLERS"
      ? "Sellers"
      : s === "INCONCLUSIVE"
        ? "Inconclusive"
        : s === "MIXED"
          ? "Mixed"
          : (s ?? "—");

/** The touch key shared by the touch analysis and the battle engine. */
export const touchKey = (levelId: string, start: number): string =>
  `${levelId}@${String(start)}`;

/** Card 1: the battlefield — every level, its touches, cumulative dominance and the signal state. */
export function BattleLevelsCard({
  b,
  tc,
}: {
  b: Battle | null | undefined;
  tc: Touches | null | undefined;
}): React.JSX.Element {
  const rows = b?.levels ?? [];
  const old = new Map<string, LevelRow>(
    (tc?.levels ?? []).map((r) => [r.id, r]),
  );
  return (
    <div className="card lt-card">
      <b>
        Support / resistance battlefield (5-minute) · verdict threshold D ≥{" "}
        {b ? fx(b.threshold, 0) : "—"}
      </b>
      <div className="muted lt-grade">{gradeLine(b?.grading)}</div>
      <div className="lt-scroll lt-wide">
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
                <th title="Touches won by buyers / sellers (inconclusive not counted)">
                  B / S won
                </th>
                <th title="Recency-weighted over every touch of the level">
                  Dominant
                </th>
                <th title="Cumulative buyer score / seller score (0–100, recency-weighted)">
                  Buyer / Seller
                </th>
                <th>Last touch</th>
                <th>Δ since 1st touch</th>
                <th>Rejection</th>
                <th>Fakeout</th>
                <th>Level state</th>
                <th>Hold p</th>
                <th title="Build-up toward a break away from the price (0–100, 50 = neutral): price, flow, liquidity, options and greeks families, overlap discounted; display only — no trade uses it yet">
                  Build-up
                </th>
                <th>Signal</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => {
                const o = old.get(r.id);
                const d = r.dominance;
                return (
                  <tr
                    key={r.id}
                    className={`${r.current ? "cur" : ""} ${r.flipped ? "flip" : r.role === "SUPPORT" ? "sup" : "res"}`}
                    title={`${r.id} · ${fx(r.low, 1)}–${fx(r.high, 1)} · quality ${n0(r.quality?.score)}${d.shift ? ` · ${d.shift}` : ""}`}
                  >
                    <td>
                      {o?.label ?? ""} {fx(r.price, 0)}
                    </td>
                    <td>
                      {r.role === "SUPPORT" ? "S" : "R"}
                      {r.flipped ? " (flipped)" : ""}
                    </td>
                    <td>{String(d.touches)}</td>
                    <td>
                      {String(d.buyer_wins ?? 0)} / {String(d.seller_wins ?? 0)}
                    </td>
                    <td className={sideCls(d.side)}>
                      {d.side === "MIXED" ? "Mixed" : `♛ ${sideWord(d.side)}`}
                      {d.shift ? " ⚠" : ""}
                    </td>
                    <td>
                      {d.buyer === null
                        ? "—"
                        : `${n0(d.buyer)} / ${n0(d.seller)}`}
                    </td>
                    <td className={sideCls(r.last_touch?.verdict)}>
                      {r.live
                        ? `live: ${sideWord(r.live.verdict)} ${r.live.D > 0 ? "+" : ""}${n0(r.live.D)}`
                        : r.last_touch
                          ? `${sideWord(r.last_touch.verdict)} ${r.last_touch.t.slice(11, 16)}${r.last_touch.near_gap === null || r.last_touch.near_gap === undefined ? "" : ` · NEAR (${fx(r.last_touch.near_gap, 1)} pts short)`}`
                          : "—"}
                    </td>
                    <td
                      className={
                        (o?.delta_since_first_touch ?? 0) > 0
                          ? "up"
                          : (o?.delta_since_first_touch ?? 0) < 0
                            ? "down"
                            : ""
                      }
                    >
                      {o?.delta_since_first_touch === null ||
                      o?.delta_since_first_touch === undefined
                        ? "—"
                        : `${o.delta_since_first_touch > 0 ? "+" : ""}${big(o.delta_since_first_touch)}`}
                    </td>
                    <td>
                      {r.rejection === null
                        ? "—"
                        : `${String(Math.round(r.rejection * 100))}%`}
                    </td>
                    <td>
                      {r.fakeouts > 0
                        ? `${words(r.fakeout_last)}${r.fakeouts > 1 ? ` ×${String(r.fakeouts)}` : ""}`
                        : "—"}
                    </td>
                    <td>
                      {r.break_state
                        ? words(r.break_state)
                        : words(r.map_state ?? "")}
                    </td>
                    <td>
                      {o
                        ? `${String(Math.round(o.hold_probability * 100))}%`
                        : "—"}
                    </td>
                    <td
                      title={
                        r.buildup
                          ? `${r.buildup.direction} build-up · families agreeing: ${r.buildup.agree.join(", ") || "none"}${r.buildup.eligible ? " (broad enough)" : ""}${r.buildup.overlap_measured ? "" : " · overlap not yet measured"}\n` +
                            Object.entries(r.buildup.families)
                              .map(
                                ([f, x]) =>
                                  `${f} ${fx(x.score, 2)} (w ${fx(x.weight, 2)}): ` +
                                  Object.entries(x.features)
                                    .map(([k, v]) => `${k} ${fx(v, 2)}`)
                                    .join(", "),
                              )
                              .join("\n")
                          : "not enough candles yet"
                      }
                    >
                      {r.buildup
                        ? `${fx(r.buildup.score, 0)} ${r.buildup.direction === "BUY" ? "▲" : "▼"}${r.buildup.eligible ? " ●" : ""}`
                        : "—"}
                    </td>
                    <td
                      className={
                        r.signal === "BUY"
                          ? "up sig-cell"
                          : r.signal === "SELL"
                            ? "down sig-cell"
                            : "muted"
                      }
                    >
                      <span
                        title={
                          (r.reversal?.why ?? r.pullback?.why)?.join("\n") ??
                          undefined
                        }
                      >
                        {r.signal === "NONE" ? "—" : r.signal}
                      </span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}

/** Card 2: the CE and PE the system's strike rule would use now, for the active setup. Analysis only. */
export function BattleFavourableCard({
  b,
}: {
  b: Battle | null | undefined;
}): React.JSX.Element {
  const f = b?.favourable;
  const rows = f?.rows ?? [];
  return (
    <div className="card lt-card">
      <b>Favourable options for the active S/R setup</b>
      <div className="lt-scroll lt-wide">
        {rows.length === 0 ? (
          <div className="muted">
            No contract in the system&apos;s delta band yet (the chain is not
            in, or no quote).
          </div>
        ) : (
          <>
            <div
              className={
                f?.for === "CE" ? "up" : f?.for === "PE" ? "down" : "muted"
              }
            >
              {f?.why} · analysis only, no order is placed
            </div>
            {f?.held ? (
              <div className={f.held.type === "CE" ? "up" : "down"}>
                <b>Signal contract:</b> {optLine(f.held)}
                {f.held.bid_now === null
                  ? ""
                  : ` · bid now ${fx(f.held.bid_now, 2)} (${f.held.premium_change !== null && f.held.premium_change >= 0 ? "+" : ""}${f.held.premium_change?.toFixed(2) ?? "—"})`}
              </div>
            ) : null}
            <FavourableTable rows={rows} />
          </>
        )}
      </div>
    </div>
  );
}

/** The favourable call and put with their greeks and why each was chosen (Nifty battle card and the stock card). */
export function FavourableTable({
  rows,
}: {
  rows: readonly FavRow2[];
}): React.JSX.Element {
  return (
    <>
      <table className="lt-table">
        <thead>
          <tr>
            <th>Contract</th>
            <th>LTP</th>
            <th>Bid / ask (spread)</th>
            <th>Δ</th>
            <th>Γ</th>
            <th>Θ</th>
            <th>Vega</th>
            <th>IV</th>
            <th>OI (ΔOI)</th>
            <th>Volume</th>
            <th>Positioning</th>
            <th>Liquidity</th>
            <th title="the premium change for a favourable 1σ move of the underlying (and the same move the wrong way), after theta">
              Move your way / against
            </th>
            <th>Suits</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr
              key={r.type}
              className={r.suits ? "cur" : ""}
              title={`${r.symbol ?? ""} · ${r.reason}`}
            >
              <td className={r.type === "CE" ? "up" : "down"}>
                {fx(r.strike, 0)} {r.type}
              </td>
              <td>{r.ltp === null ? "—" : fx(r.ltp, 2)}</td>
              <td>
                {fx(r.bid, 2)} / {fx(r.ask, 2)} (
                {r.spread_pct === null ? "—" : `${fx(r.spread_pct, 2)}%`})
              </td>
              <td>{r.delta === null ? "—" : fx(r.delta, 2)}</td>
              <td>{r.gamma === null ? "—" : fx(r.gamma, 4)}</td>
              <td>{r.theta === null ? "—" : fx(r.theta, 1)}</td>
              <td>{r.vega === null ? "—" : fx(r.vega, 1)}</td>
              <td>
                {r.iv === null
                  ? "—"
                  : `${(r.iv > 1 ? r.iv : r.iv * 100).toFixed(1)}%`}
              </td>
              <td>
                {big(r.oi)} ({(r.oi_change ?? 0) > 0 ? "+" : ""}
                {big(r.oi_change)})
              </td>
              <td>{big(r.volume)}</td>
              <td>{words(r.positioning_today)}</td>
              <td>{words(r.liquidity)}</td>
              <td>
                {r.return_pct === undefined ? (
                  "—"
                ) : (
                  <>
                    <i className="up">
                      {r.return_pct >= 0 ? "+" : ""}
                      {fx(r.return_pct, 0)}%
                    </i>{" "}
                    /{" "}
                    <i className="down">
                      {r.loss !== undefined && r.ask
                        ? `${fx((r.loss / r.ask) * 100, 0)}%`
                        : "—"}
                    </i>
                    {r.payoff ? ` · ${fx(r.payoff, 1)}×` : ""}
                  </>
                )}
              </td>
              <td>{r.suits ? "✓ setup" : ""}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <ul className="fav-why">
        {rows.map((r) => (
          <li key={`w${r.type}`} className={r.type === "CE" ? "up" : "down"}>
            <b>
              {fx(r.strike, r.strike % 1 ? 1 : 0)} {r.type}
            </b>
            : {r.reason}
          </li>
        ))}
      </ul>
    </>
  );
}

/** The battle engine's reading of one touch, shown at the top of the touch popover. */
export function BattleSection({
  bt,
  lv,
  names,
}: {
  bt: BattleTouch;
  lv: BattleLevel | undefined;
  names: Readonly<Record<string, string>>;
}): React.JSX.Element {
  const dec = bt.decision;
  return (
    <div className="battle-sec">
      <div>
        <b className={sideCls(bt.verdict.side)}>
          Touch verdict: {sideWord(bt.verdict.side)}
        </b>{" "}
        · buyer {fx(bt.buyer, 0)} / seller {fx(bt.seller, 0)} · D{" "}
        {bt.D > 0 ? "+" : ""}
        {fx(bt.D, 0)}
        {bt.verdict.side === "INCONCLUSIVE" && bt.verdict.lean
          ? ` (leans ${sideWord(bt.verdict.lean)})`
          : ""}
      </div>
      <div className="muted">{bt.verdict.why.join(" · ")}</div>
      {lv ? (
        <div>
          Level dominance (all touches):{" "}
          <b className={sideCls(lv.dominance.side)}>
            {sideWord(lv.dominance.side)}
          </b>{" "}
          · buyer {n0(lv.dominance.buyer)} / seller {n0(lv.dominance.seller)}
          {lv.dominance.shift ? ` · ⚠ ${lv.dominance.shift}` : ""}
        </div>
      ) : null}
      <table className="touch-factors">
        <thead>
          <tr>
            <th>Evidence group</th>
            <th>Reading</th>
            <th>Buyer</th>
            <th>Seller</th>
          </tr>
        </thead>
        <tbody>
          {Object.entries(bt.groups).map(([k, g]) => (
            <tr key={k} title={JSON.stringify(g.detail)}>
              <td>{names[k] ?? k}</td>
              <td className={g.e > 0 ? "up" : g.e < 0 ? "down" : ""}>
                {g.e > 0 ? "+" : ""}
                {fx(g.e, 2)}
                {g.r < 1 ? ` (reliability ${fx(g.r, 2)})` : ""}
                {typeof g.detail["result"] === "string" &&
                g.detail["result"] !== "NONE"
                  ? ` · ${words(g.detail["result"])}`
                  : ""}
                {typeof g.detail["reading"] === "string"
                  ? ` · ${words(g.detail["reading"])}`
                  : ""}
              </td>
              <td>{fx(g.buyer, 1)}</td>
              <td>{fx(g.seller, 1)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {lv && lv.events.length > 0 ? (
        <div className="muted">
          Break / fakeout at this level:{" "}
          {lv.events
            .map((e) => `${e.t.slice(11, 16)} ${words(e.kind)}`)
            .join(" · ")}
        </div>
      ) : null}
      {dec ? (
        <div className="battle-dec">
          <b
            className={
              dec.status.startsWith("BUY")
                ? "up"
                : dec.status.startsWith("SELL")
                  ? "down"
                  : "amb"
            }
          >
            Signal decision: {dec.status}
          </b>
          {dec.family ? ` · ${familyName(dec.family)}` : ""}
          {dec.setup_score !== undefined
            ? ` · setup score ${fx(dec.setup_score, 0)}`
            : ""}
          {dec.entry !== undefined
            ? ` · entry ${fx(dec.entry, 1)} · invalidation ${n0(dec.invalidation)} · target ${n0(dec.target)} · R:R ${dec.rr === null || dec.rr === undefined ? "—" : fx(dec.rr, 2)}`
            : ""}
          {dec.gates.length > 0 ? (
            <ul className="gates">
              {dec.gates.map((g) => (
                <li key={g.n} className={g.pass ? "up" : "down"}>
                  {g.pass ? "✓" : "✗"} {g.gate}: {g.why}
                </li>
              ))}
            </ul>
          ) : (
            <div className="muted">{(dec.why ?? []).join(" · ")}</div>
          )}
        </div>
      ) : null}
      <div className="muted">
        Data coverage {String(Math.round(bt.coverage * 100))}%
        {bt.missing.length > 0 ? ` · missing: ${bt.missing.join(", ")}` : ""}
        {bt.restored ? " · restored after a restart" : ""}
        {bt.decided_live === false ? " · decided in a catch-up" : ""}
      </div>
    </div>
  );
}

/** The popover of a BUY / SELL marker. */
export function BattleSignalCard({
  s,
  onClose,
}: {
  s: BattleSignal;
  onClose: () => void;
}): React.JSX.Element {
  const buy = s.direction === "BUY";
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
      <b className={buy ? "up" : "down"}>
        {buy ? "▲ BUY" : "▼ SELL"} · {familyName(s.family)}
      </b>
      <div className="muted">
        {s.t.slice(11, 16)} IST 5-minute close · level {fx(s.level, 0)} · setup
        score {fx(s.score, 0)} ({(s.confidence ?? "").toLowerCase()}) · D{" "}
        {(s.D ?? 0) > 0 ? "+" : ""}
        {fx(s.D, 0)}
      </div>
      <table>
        <tbody>
          <tr>
            <td>Entry reference</td>
            <td>{fx(s.entry, 1)} (futures, the signal candle&apos;s close)</td>
          </tr>
          <tr>
            <td>Invalidation</td>
            <td>{fx(s.invalidation, 1)} (a 5-minute close beyond it)</td>
          </tr>
          <tr>
            <td>Target</td>
            <td>
              {s.target === null ? "—" : fx(s.target, 1)} (the next opposing
              level) · R:R {s.rr === null ? "—" : fx(s.rr, 2)}
            </td>
          </tr>
          <tr>
            <td>Option to buy</td>
            <td className={s.direction === "BUY" ? "up" : "down"}>
              {s.option
                ? optLine(s.option)
                : "no contract in the delta band when it fired"}
            </td>
          </tr>
          <tr>
            <td>State</td>
            <td>
              {words(s.state)}
              {s.result ? ` (${words(s.result)})` : ""}
            </td>
          </tr>
          {s.warning_1m ? (
            <tr className="sr-warn">
              <td>⚠ 1-minute strike</td>
              <td>
                {s.warning_1m.t.slice(11, 16)} at {fx(s.warning_1m.price, 1)}:{" "}
                {s.warning_1m.why}
              </td>
            </tr>
          ) : null}
          {s.warning_pressure ? (
            <tr className="sr-warn">
              <td>⚠ Pressure building</td>
              <td>
                {s.warning_pressure.t.slice(11, 16)} at{" "}
                {fx(s.warning_pressure.price, 1)}: {s.warning_pressure.why}
              </td>
            </tr>
          ) : null}
          {s.absorbed_1m && s.absorbed_1m.length > 0 ? (
            <tr>
              <td>Dips absorbed</td>
              <td>
                order flow showed buyers absorbing at{" "}
                {s.absorbed_1m.map((t) => t.slice(11, 16)).join(", ")} (held)
              </td>
            </tr>
          ) : null}
          {s.withdrawn_1m && s.withdrawn_1m.length > 0 ? (
            <tr>
              <td>Retracements held</td>
              <td>
                1-minute strikes withdrawn at{" "}
                {s.withdrawn_1m.map((t) => t.slice(11, 16)).join(", ")}
              </td>
            </tr>
          ) : null}
          {s.warning ? (
            <tr className="sr-warn">
              <td>⚠ {s.warning.action}</td>
              <td>
                {s.warning.t.slice(11, 16)} at {fx(s.warning.price, 1)} (open{" "}
                {s.warning.open_gain_pts >= 0 ? "+" : ""}
                {fx(s.warning.open_gain_pts, 1)} pts):{" "}
                {s.warning.why.join("; ")}
              </td>
            </tr>
          ) : null}
        </tbody>
      </table>
      <div className="muted">
        {s.history
          .map((h) => `${h.t.slice(11, 16)} ${words(h.state)}: ${h.why}`)
          .join(" · ")}
      </div>
      <div className="muted">
        Display only — not sent to the Risk Desk or Execution. Not a promise of
        profit.
      </div>
    </div>
  );
}
