/** The anti-flicker trend nowcast (agents/trend_nowcast.py, owner 2026-12-15 23:17). It drives the entry gate
 * (Settings.trend_gate NOWCAST, owner 23:43) only while its fitted model passed the history test. */
export interface TrendNowcastView {
  status?: string;
  why?: string;
  mode?: string;
  direction?: string;
  since?: string;
  p_up?: number;
  p_balance?: number;
  p_down?: number;
  changes_today?: number;
  changes?: { t: string; to: string }[];
  passed_history_test?: boolean;
  ma_aligned?: boolean;
}

export function TrendNowcastBlock({ nc }: { nc: TrendNowcastView }) {
  if (nc.status !== "OK") {
    return (
      <div className="td-lifecycle small muted">
        TREND NOWCAST — {nc.status ?? "—"}
        {nc.why ? `: ${nc.why}` : ""}
      </div>
    );
  }
  const tone =
    nc.direction === "UP" ? "pos" : nc.direction === "DOWN" ? "neg" : "muted";
  const pct = (x?: number) =>
    x === undefined ? "—" : `${String(Math.round(x * 100))}%`;
  const last = (nc.changes ?? []).slice(-4);
  return (
    <div className="td-lifecycle small">
      <span className="muted">
        TREND NOWCAST{" "}
        {nc.passed_history_test
          ? "(drives the entry gate)"
          : "(record only — history test not passed)"}{" "}
        ·{" "}
      </span>
      <b className={tone}>{nc.direction}</b> since {nc.since} · up{" "}
      {pct(nc.p_up)} / balance {pct(nc.p_balance)} / down {pct(nc.p_down)} ·{" "}
      {nc.ma_aligned ? "SMA10/20 agree" : "SMA10/20 not aligned"} ·{" "}
      {String(nc.changes_today ?? 0)} changes today
      {last.length > 0
        ? ` (${last.map((c) => `${c.t} ${c.to}`).join(", ")})`
        : ""}
    </div>
  );
}
