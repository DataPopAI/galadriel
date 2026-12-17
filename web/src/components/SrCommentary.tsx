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
  const cur = new Set(
    (eod?.touches?.levels ?? []).filter((r) => r.current).map((r) => r.id),
  );
  return (
    <div className="card position sys-card sr-comm">
      <h3>S/R levels commentary</h3>
      {lv.length === 0 ? (
        <div className="muted">No support / resistance levels drawn yet.</div>
      ) : (
        <ul>
          {lv.map((z) => {
            const res = z.role === "RESISTANCE";
            const flipped = (z.flips ?? 0) > 0 || z.state === "FLIPPED";
            const dist = px === null ? null : z.price - px;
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
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
