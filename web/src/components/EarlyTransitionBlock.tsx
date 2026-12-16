/** MRTIE early trend-transition layers v3 (agents/mrtie_early.py, owner 2026-12-16): A early warning and B
 * developing beside the confirmed direction (C). Live path every cycle, closed-bar path every minute. Advisory only
 * — they never authorise a trade. */
export interface EarlyTransitionView {
  state?: string;
  why?: string;
  layer?: string;
  direction?: string;
  trigger_price?: number | null;
  confidence?: number;
  relation_to_day?: string;
  lifecycle_hint?: string | null;
  live?: {
    price?: number;
    transition_score?: number;
    confidence?: number;
    z5?: number | null;
    z15?: number | null;
    flow?: number | null;
    advanced?: boolean;
  } | null;
  measures?: {
    z5?: number | null;
    z15?: number | null;
    z30?: number | null;
    cusum_up?: number;
    cusum_down?: number;
    er15?: number | null;
    acceleration?: number | null;
    sigma_local?: number | null;
    flow?: number | null;
    ofi?: number | null;
    vdi?: number | null;
    price_up?: number;
    price_down?: number;
    bullish_score?: number;
    bearish_score?: number;
    transition_score?: number;
    swing_low?: number | null;
    swing_high?: number | null;
    families?: string[];
  };
  confirmed?: { direction?: string; strength?: string; confirmed?: boolean };
  params_source?: string;
  passed_history_test?: boolean | null;
  latency?: { compute_ms?: number; bar_close_to_update_sec?: number | null };
  preparation?: {
    status?: string;
    side?: string;
    flag_since?: string;
    ready?: string[];
    strategies_asked_for_flag?: boolean;
    woken_on_confirmation?: boolean;
    candidates?: {
      strategy?: string;
      strike?: number | null;
      entry_premium?: number | null;
      stop_premium?: number | null;
      target_premium?: number | null;
      reward_risk?: number | null;
      at_level?: string | null;
      level_price?: number | null;
      blocked?: string | null;
      lots?: number | null;
      sizing?: string | null;
    }[];
  };
  events?: {
    event_id: string;
    bar_ts: string;
    state: string;
    price: number;
    live?: boolean;
    relation_to_day?: string;
    liquidity_sweep?: boolean;
    structure_broken?: boolean;
  }[];
}

const n = (x?: number | null, d = 2) =>
  x === undefined || x === null ? "—" : x.toFixed(d);

export function EarlyTransitionBlock({ et }: { et: EarlyTransitionView }) {
  if (!et.state || et.state === "ERROR") {
    return (
      <div className="td-lifecycle small muted">
        EARLY TRANSITION — {et.state ?? "—"}
        {et.why ? `: ${et.why}` : ""}
      </div>
    );
  }
  const s = et.state;
  const tone = s.includes("BULLISH")
    ? "pos"
    : s.includes("BEARISH")
      ? "neg"
      : "muted";
  const m = et.measures ?? {};
  const c = et.confirmed ?? {};
  const last = (et.events ?? []).slice(-4);
  return (
    <div className="td-lifecycle small">
      <span className="muted">
        EARLY TRANSITION (advisory — never authorises a trade) ·{" "}
      </span>
      <b className={tone}>{s.replaceAll("_", " ")}</b>
      <span className="muted">
        {" "}
        · layer {et.layer ?? "—"} · confidence {n(et.confidence)}
        {et.relation_to_day && et.relation_to_day !== "NO_DAY_TREND"
          ? ` · ${et.relation_to_day.replaceAll("_", " ").toLowerCase()}`
          : ""}
        {et.trigger_price ? ` · flagged at ${n(et.trigger_price, 1)}` : ""}
      </span>
      <div className="muted">
        T {n(m.transition_score)} (B {n(m.bullish_score)} / R{" "}
        {n(m.bearish_score)}; families {(m.families ?? []).join(" + ") || "—"})
        · z 5/15/30 m {n(m.z5, 1)} / {n(m.z15, 1)} / {n(m.z30, 1)} · CUSUM +
        {n(m.cusum_up, 1)} / −{n(m.cusum_down, 1)} · ER₁₅ {n(m.er15)} · σ local{" "}
        {n(m.sigma_local, 1)} · flow {n(m.flow)} (OFI {n(m.ofi)}, VDI {n(m.vdi)}
        )
      </div>
      {et.live ? (
        <div className="muted">
          Live {n(et.live.price, 1)}: T {n(et.live.transition_score)}, z₁₅{" "}
          {n(et.live.z15, 1)}, flow {n(et.live.flow)}
          {et.live.advanced ? " — advanced before the 1-min close" : ""}
        </div>
      ) : null}
      <div className="muted">
        Confirmed (layer C, trades only here): {c.direction ?? "—"}{" "}
        {c.strength ?? ""}
        {c.confirmed ? " confirmed" : ""} · parameters:{" "}
        {et.params_source ?? "—"}
        {et.passed_history_test === true
          ? " (history test passed)"
          : et.passed_history_test === false
            ? " (history test not passed)"
            : ""}
        {et.latency?.bar_close_to_update_sec !== undefined &&
        et.latency.bar_close_to_update_sec !== null
          ? ` · ${n(et.latency.bar_close_to_update_sec, 1)} s after the 1-min close`
          : ""}
      </div>
      {et.preparation?.status === "PREPARED" ? (
        <div className="muted">
          Prepared {et.preparation.side} entries (wait for layer C)
          {et.preparation.strategies_asked_for_flag
            ? " · strategies agent asked"
            : ""}
          {et.preparation.woken_on_confirmation
            ? " · confirmed: re-reviewed this cycle"
            : ""}
          :{" "}
          {(et.preparation.candidates ?? [])
            .map(
              (c) =>
                `${c.strategy ?? "?"} ${n(c.strike, 0)} @ ${n(c.entry_premium, 1)} (stop ${n(c.stop_premium, 1)}, target ${n(c.target_premium, 1)}, ${c.lots ? `${String(c.lots)} lots` : (c.sizing ?? "no size")}${c.level_price ? `, level ${n(c.level_price, 0)}` : ""}${c.blocked ? `, waiting: ${c.blocked}` : ""})`,
            )
            .join(" · ") || "—"}
        </div>
      ) : null}
      {last.length ? (
        <div className="muted">
          {last
            .map(
              (e) =>
                `${e.bar_ts.slice(11, 16)} ${e.state.replaceAll("_", " ").toLowerCase()}${e.live ? " (live)" : ""}${e.liquidity_sweep ? " · sweep" : ""}`,
            )
            .join(" → ")}
        </div>
      ) : null}
    </div>
  );
}
