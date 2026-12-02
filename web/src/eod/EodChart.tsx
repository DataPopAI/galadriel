import type { Eod } from "./useEod";

/**
 * The archived session as a 1-minute candle chart with VWAP, POC, VAH and VAL lines and the session's
 * volume profile on the right edge, plus per-bar footprint delta underneath. Plain SVG; values are
 * drawn exactly as archived. Missing values are not drawn (never zero).
 */
export function EodChart({ eod }: { eod: Eod }): React.JSX.Element {
  const bars = eod.bars;
  if (bars.length === 0) return <div className="placeholder">No archived bars for {eod.session?.date ?? "—"}</div>;
  const ind = eod.indicators;
  const W = 1000;
  const H = 420;
  const PRICE_H = 320;
  const PROF_W = 110;
  const plotW = W - PROF_W - 50;
  const hi = Math.max(...bars.map((b) => b.h));
  const lo = Math.min(...bars.map((b) => b.l));
  const pad = (hi - lo) * 0.04 || 1;
  const top = hi + pad;
  const bot = lo - pad;
  const y = (p: number): number => ((top - p) / (top - bot)) * PRICE_H;
  const bw = plotW / bars.length;
  const x = (i: number): number => i * bw + bw / 2;
  const deltas = bars.map((b) => b.delta ?? 0);
  const dmax = Math.max(1, ...deltas.map((d) => Math.abs(d)));
  const prof = eod.profile;
  const pmax = Math.max(1, ...prof.map((p) => p.buy + p.sell + p.uncl));
  const line = (v: number | null | undefined, cls: string, label: string): React.JSX.Element | null =>
    v === null || v === undefined || v < bot || v > top ? null : (
      <g key={label}>
        <line x1={0} x2={plotW} y1={y(v)} y2={y(v)} className={cls} />
        <text x={plotW + 4} y={y(v) + 3} className="lvl-label">
          {label} {v.toFixed(1)}
        </text>
      </g>
    );
  const ticks = bars.filter((_, i) => i % 60 === 0);
  return (
    <svg className="eod-chart" viewBox={`0 0 ${String(W)} ${String(H)}`} preserveAspectRatio="none">
      {bars.map((b, i) => {
        const up = b.c >= b.o;
        return (
          <g key={b.t} className={up ? "cdl up" : "cdl down"}>
            <line x1={x(i)} x2={x(i)} y1={y(b.h)} y2={y(b.l)} />
            <rect x={x(i) - bw * 0.35} width={Math.max(0.6, bw * 0.7)} y={y(Math.max(b.o, b.c))} height={Math.max(0.6, Math.abs(y(b.o) - y(b.c)))} />
          </g>
        );
      })}
      {line(ind?.vwap, "lvl vwap", "VWAP")}
      {line(ind?.poc, "lvl poc", "POC")}
      {line(ind?.vah, "lvl va", "VAH")}
      {line(ind?.val, "lvl va", "VAL")}
      {prof.map((p) => {
        const w = ((p.buy + p.sell + p.uncl) / pmax) * (PROF_W - 6);
        return p.price < bot || p.price > top ? null : (
          <rect key={p.price} x={W - w} y={y(p.price + 5)} width={w} height={Math.max(1, y(p.price) - y(p.price + 5) - 1)} className="prof" />
        );
      })}
      <line x1={0} x2={plotW} y1={PRICE_H + 50} y2={PRICE_H + 50} className="axis" />
      {bars.map((b, i) =>
        b.delta === null ? null : (
          <rect
            key={`d${b.t}`}
            x={x(i) - bw * 0.35}
            width={Math.max(0.6, bw * 0.7)}
            y={b.delta >= 0 ? PRICE_H + 50 - (b.delta / dmax) * 45 : PRICE_H + 50}
            height={(Math.abs(b.delta) / dmax) * 45}
            className={b.delta >= 0 ? "dl up" : "dl down"}
          />
        ),
      )}
      {ticks.map((b) => (
        <text key={`t${b.t}`} x={x(bars.indexOf(b))} y={H - 2} className="tick">
          {b.t.slice(11, 16)}
        </text>
      ))}
      <text x={4} y={PRICE_H + 14} className="tick">
        footprint delta per bar {bars.every((b) => b.delta === null) ? "(none archived — candle-only session)" : ""}
      </text>
    </svg>
  );
}
