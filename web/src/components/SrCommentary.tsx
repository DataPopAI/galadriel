import type { Eod, KeyLevel } from "../eod/useEod";

/** The text a support / resistance band shows on hover (the chart's own tooltip, unchanged in content). */
export function srHoverText(z: KeyLevel): string {
  const res = z.role === "RESISTANCE";
  const area =
    z.area_low !== undefined &&
    (z.area_low < z.low || (z.area_high ?? z.high) > z.high)
      ? ` (area ${z.area_low.toFixed(0)}–${(z.area_high ?? z.high).toFixed(0)})`
      : "";
  const hist = z.state
    ? ` · ${z.state}, ${String(z.tests ?? 0)} tests, ${String(z.holds ?? 0)} held${z.created ? `, since ${z.created}` : ""}`
    : "";
  const ev = z.events && z.events.length > 0 ? ` · ${z.events.join("; ")}` : "";
  return `${res ? "Resistance" : "Support"} ${z.low.toFixed(0)}–${z.high.toFixed(0)}${area} · score ${z.score.toFixed(1)}${hist} · ${z.sources.join(", ")}${ev}`;
}

/** The drawn levels the chart uses: the level map's zones, else the key levels. */
export function drawnLevels(eod: Eod | null | undefined): readonly KeyLevel[] {
  if (!eod) return [];
  return eod.sr_zones && eod.sr_zones.length > 0
    ? eod.sr_zones
    : (eod.key_levels ?? []);
}

/** S/R levels commentary (owner 2026-12-17 13:12): every drawn level's hover information, in the box that held the
 * position card; it re-renders on every live-view publish, so it is as live as the chart. */
export function SrCommentary({
  eod,
}: {
  eod: Eod | null | undefined;
}): React.JSX.Element {
  const lv = [...drawnLevels(eod)].sort((a, b) => b.price - a.price);
  const px = eod?.orderbook?.last_price ?? null;
  const rows = eod?.touches?.levels ?? [];
  const cur = new Set(rows.filter((r) => r.current).map((r) => r.id));
  const byId = new Map(rows.map((r) => [r.id, r]));
  const rec = eod?.touches?.strength_record;
  const bl = new Map((eod?.battle?.levels ?? []).map((l) => [l.id, l]));
  return (
    <div className="card position sys-card sr-comm">
      <h3>S/R levels commentary</h3>
      <div className="muted sr-rec">
        Hold / break calls graded against the next test today:{" "}
        {rec && rec.graded > 0
          ? `${String(rec.right)} of ${String(rec.graded)} right`
          : "none graded yet"}{" "}
        · weights are research priors, not yet fitted
      </div>
      {lv.length === 0 ? (
        <div className="muted">No support / resistance levels drawn yet.</div>
      ) : (
        <ul>
          {lv.map((z) => {
            const res = z.role === "RESISTANCE";
            const flipped = (z.flips ?? 0) > 0 || z.state === "FLIPPED";
            const dist = px === null ? null : z.price - px;
            const st =
              z.id !== undefined ? byId.get(z.id)?.strength : undefined;
            const bv = z.id !== undefined ? bl.get(z.id) : undefined;
            return (
              <li
                key={z.id ?? String(z.price)}
                className={`${flipped ? "flip" : res ? "res" : "sup"}${z.id !== undefined && cur.has(z.id) ? " cur" : ""}`}
              >
                <b>
                  {res ? "R" : "S"}
                  {String(z.rank)} {z.price.toFixed(0)}
                </b>
                {dist === null
                  ? ""
                  : ` (${dist > 0 ? "+" : ""}${dist.toFixed(0)} from price)`}{" "}
                — {srHoverText(z)}
                {bv ? (
                  <div className="sr-bat">
                    Control:{" "}
                    <b
                      className={
                        bv.dominance.side === "BUYERS"
                          ? "up"
                          : bv.dominance.side === "SELLERS"
                            ? "down"
                            : ""
                      }
                    >
                      {bv.dominance.side === "MIXED"
                        ? "mixed"
                        : bv.dominance.side.toLowerCase()}
                    </b>{" "}
                    over {String(bv.dominance.touches)} touches
                    {bv.dominance.buyer === null
                      ? ""
                      : ` (buyer ${bv.dominance.buyer.toFixed(0)} / seller ${(bv.dominance.seller ?? 0).toFixed(0)})`}
                    {bv.dominance.shift ? ` · ⚠ ${bv.dominance.shift}` : ""}
                    {bv.last_touch
                      ? ` · last touch ${bv.last_touch.verdict.toLowerCase()}`
                      : ""}
                    {bv.break_state
                      ? ` · ${bv.break_state.replaceAll("_", " ").toLowerCase()}`
                      : ""}
                    {bv.fakeout_last
                      ? ` · ${bv.fakeout_last.replaceAll("_", " ").toLowerCase()}`
                      : ""}
                    {bv.signal !== "NONE" ? ` · signal: ${bv.signal}` : ""}
                  </div>
                ) : null}
                {st ? (
                  <div className={`sr-str ${st.label.toLowerCase()}`}>
                    <b>
                      {st.label === "STRONG"
                        ? "Strong · likely to hold"
                        : st.label === "WEAK"
                          ? "Weak · at risk of breaking"
                          : "Neutral"}
                    </b>{" "}
                    (p hold {String(Math.round(st.p_hold * 100))}%
                    {st.coverage < 0.5 ? ", little evidence yet" : ""})
                    {st.reasons.length > 0 ? ` — ${st.reasons.join("; ")}` : ""}
                  </div>
                ) : null}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
