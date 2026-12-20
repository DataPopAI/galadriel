import { fx } from "./Battle";
import type { Eod, KeyLevel } from "../eod/useEod";

/** The text a support / resistance band shows on hover (the chart's own tooltip, unchanged in content). */
export function srHoverText(z: KeyLevel): string {
  const res = z.role === "RESISTANCE";
  const area =
    z.area_low !== undefined &&
    (z.area_low < z.low || (z.area_high ?? z.high) > z.high)
      ? ` (area ${fx(z.area_low, 0)}–${(z.area_high ?? z.high).toFixed(0)})`
      : "";
  const hist = z.state
    ? ` · ${z.state}, ${String(z.tests ?? 0)} tests, ${String(z.holds ?? 0)} held${z.created ? `, since ${z.created}` : ""}`
    : "";
  const ev = z.events && z.events.length > 0 ? ` · ${z.events.join("; ")}` : "";
  return `${res ? "Resistance" : "Support"} ${fx(z.low, 0)}–${fx(z.high, 0)}${area} · score ${fx(z.score, 1)}${hist} · ${z.sources.join(", ")}${ev}`;
}

/** The drawn levels the chart uses: the level map's zones, else the key levels. */
export function drawnLevels(eod: Eod | null | undefined): readonly KeyLevel[] {
  if (!eod) return [];
  return eod.sr_zones && eod.sr_zones.length > 0
    ? eod.sr_zones
    : (eod.key_levels ?? []);
}
