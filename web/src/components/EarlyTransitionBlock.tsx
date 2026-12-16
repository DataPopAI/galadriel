/** MRTIE early trend-transition layers (agents/mrtie_early.py, owner 2026-12-16 08:34): A early warning and
 * B developing beside the confirmed direction (C). Advisory only — they never authorise a trade. */
export interface EarlyTransitionView {
  state?: string;
  why?: string;
  layer?: string;
  direction?: string;
  since_bars?: number;
  trigger_price?: number | null;
  lifecycle_hint?: string | null;
  provisional?: {
    state?: string;
    price?: number;
    transition_score?: number;
  } | null;
  measures?: {
    cusum_up?: number;
    cusum_down?: number;
    er?: number | null;
    displacement_atr?: number | null;
    acceleration?: number | null;
    ofi?: number | null;
    vdi?: number | null;
    bullish_score?: number;
    bearish_score?: number;
    transition_score?: number;
  };
  confirmed?: { direction?: string; strength?: string; confirmed?: boolean };
  params_source?: string;
  passed_history_test?: boolean | null;
  latency?: { compute_ms?: number; bar_close_to_update_sec?: number | null };
  events?: { event_id: string; bar_ts: string; state: string; price: number }[];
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
        · layer {et.layer ?? "—"}
        {et.trigger_price ? ` · trigger ${n(et.trigger_price, 1)}` : ""}
        {et.provisional?.state && et.provisional.state !== s
          ? ` · forming bar: ${et.provisional.state.replaceAll("_", " ")}`
          : ""}
      </span>
      <div className="muted">
        T {n(m.transition_score)} (B {n(m.bullish_score)} / R{" "}
        {n(m.bearish_score)}) · CUSUM +{n(m.cusum_up, 1)} / −
        {n(m.cusum_down, 1)} · ER {n(m.er)} · displacement{" "}
        {n(m.displacement_atr)} ATR₁ · accel {n(m.acceleration)} · OFI{" "}
        {n(m.ofi)} · VDI {n(m.vdi)}
      </div>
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
      {last.length ? (
        <div className="muted">
          {last
            .map(
              (e) =>
                `${e.bar_ts.slice(11, 16)} ${e.state.replaceAll("_", " ").toLowerCase()}`,
            )
            .join(" → ")}
        </div>
      ) : null}
    </div>
  );
}
