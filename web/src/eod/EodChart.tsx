import { useEffect, useMemo, useRef, useState } from "react";
import type { Eod, EodBar } from "./useEod";

/**
 * The archived session, interactive (owner request 2026-12-02):
 *   wheel            zoom time around the cursor        drag in the plot   pan time (and price once adjusted)
 *   wheel on Y axis  zoom price around the cursor       drag on Y axis     stretch / squeeze price
 *   shift + wheel    zoom price                         double-click       reset both axes
 * Layers: candles, the session VWAP curve (CANDLE-tier, labelled), POC/VAH/VAL, merged support and
 * resistance zones (Options §4.10, top MAX_ZONES by strength), trade bubbles (Orderbook §6.6.3), the volume
 * profile on the right edge, and per-bar footprint delta underneath with a hover readout. Parents key it by
 * session date + bar count, so a new archive resets the view. Values are drawn
 * exactly as archived; anything missing is not drawn (never zero).
 */

const MAX_ZONES = 6;
const AXIS_W = 58;
const TIME_H = 18;
const DELTA_H = 70;
const PROF_W = 80;
const GAP = 8;

function niceStep(span: number, target: number): number {
  const raw = span / Math.max(1, target);
  const p = Math.pow(10, Math.floor(Math.log10(raw)));
  const m = raw / p;
  return (m < 1.5 ? 1 : m < 3.5 ? 2 : m < 7.5 ? 5 : 10) * p;
}

interface View {
  i0: number;
  i1: number;
  ylo: number | null;
  yhi: number | null;
}

export function EodChart({ eod }: { eod: Eod }): React.JSX.Element {
  const bars = eod.bars;
  const wrap = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState({ w: 900, h: 420 });
  const [view, setView] = useState<View>({ i0: 0, i1: Math.max(1, bars.length), ylo: null, yhi: null });
  const [hover, setHover] = useState<{ x: number; y: number; i: number } | null>(null);
  const drag = useRef<{ x: number; y: number; v: View; axis: boolean } | null>(null);

  useEffect(() => {
    const el = wrap.current;
    if (!el) return;
    const ro = new ResizeObserver(() => {
      setSize({ w: Math.max(320, el.clientWidth), h: Math.max(260, el.clientHeight) });
    });
    ro.observe(el);
    return () => {
      ro.disconnect();
    };
  }, []);

  const W = size.w;
  const H = size.h;
  const plotW = W - AXIS_W - PROF_W;
  const priceH = H - TIME_H - DELTA_H - GAP;
  const n = bars.length;
  const i0 = Math.max(0, Math.floor(view.i0));
  const i1 = Math.min(n, Math.ceil(view.i1));
  const vis: EodBar[] = bars.slice(i0, i1);
  const autoHi = vis.length ? Math.max(...vis.map((b) => b.h)) : 1;
  const autoLo = vis.length ? Math.min(...vis.map((b) => b.l)) : 0;
  const pad = (autoHi - autoLo) * 0.06 || 1;
  const yhi = view.yhi ?? autoHi + pad;
  const ylo = view.ylo ?? autoLo - pad;
  const span = view.i1 - view.i0;
  const x = (i: number): number => ((i + 0.5 - view.i0) / span) * plotW;
  const y = (p: number): number => ((yhi - p) / (yhi - ylo)) * priceH;
  const bw = plotW / span;
  const curve = eod.vwap_curve?.values ?? [];
  const zones = useMemo(() => (eod.levels ?? []).slice(0, MAX_ZONES), [eod.levels]);
  const showBubbles = eod.display?.show_bubbles ?? false;
  const tIndex = useMemo(() => new Map(bars.map((b, i) => [b.t, i])), [bars]);
  const deltas = vis.map((b) => Math.abs(b.delta ?? 0));
  const dmax = Math.max(1, ...deltas);
  const prof = eod.profile;
  const pmax = Math.max(1, ...prof.map((p) => p.buy + p.sell + p.uncl));
  const bmax = Math.max(1, ...(eod.bubbles ?? []).map((b) => b.vol));
  const deltaTop = priceH + GAP;
  const deltaMid = deltaTop + DELTA_H / 2;

  const clampView = (v: View): View => {
    const s = Math.min(Math.max(10, v.i1 - v.i0), n);
    let a = v.i0;
    if (a < 0) a = 0;
    if (a + s > n) a = n - s;
    return { ...v, i0: a, i1: a + s };
  };

  const onWheel = (e: React.WheelEvent<SVGSVGElement>): void => {
    const r = e.currentTarget.getBoundingClientRect();
    const px = e.clientX - r.left;
    const py = e.clientY - r.top;
    const k = e.deltaY > 0 ? 1.15 : 1 / 1.15;
    if (e.shiftKey || px > plotW) {
      const pAt = yhi - (py / priceH) * (yhi - ylo);
      setView((v) => ({ ...v, yhi: pAt + (yhi - pAt) * k, ylo: pAt - (pAt - ylo) * k }));
      return;
    }
    const at = view.i0 + (px / plotW) * span;
    setView((v) => clampView({ ...v, i0: at - (at - v.i0) * k, i1: at + (v.i1 - at) * k }));
  };
  const onDown = (e: React.PointerEvent<SVGSVGElement>): void => {
    const r = e.currentTarget.getBoundingClientRect();
    e.currentTarget.setPointerCapture(e.pointerId);
    drag.current = { x: e.clientX, y: e.clientY, v: { ...view, ylo, yhi }, axis: e.clientX - r.left > plotW };
  };
  const onMove = (e: React.PointerEvent<SVGSVGElement>): void => {
    const r = e.currentTarget.getBoundingClientRect();
    const px = e.clientX - r.left;
    const py = e.clientY - r.top;
    const d = drag.current;
    if (d) {
      const dx = e.clientX - d.x;
      const dy = e.clientY - d.y;
      const vy0 = d.v.ylo ?? ylo;
      const vy1 = d.v.yhi ?? yhi;
      if (d.axis) {
        const k = Math.exp(dy / 200);
        const mid = (vy0 + vy1) / 2;
        setView((v) => ({ ...v, ylo: mid - ((mid - vy0) * k), yhi: mid + (vy1 - mid) * k }));
      } else {
        const di = (-dx / plotW) * (d.v.i1 - d.v.i0);
        const dp = (dy / priceH) * (vy1 - vy0);
        setView(
          clampView({ i0: d.v.i0 + di, i1: d.v.i1 + di, ylo: d.v.ylo === null && view.ylo === null ? null : vy0 + dp, yhi: d.v.yhi === null && view.yhi === null ? null : vy1 + dp }),
        );
      }
      return;
    }
    if (px >= 0 && px <= plotW) {
      const i = Math.floor(view.i0 + (px / plotW) * span);
      setHover(i >= 0 && i < n ? { x: px, y: py, i } : null);
    } else setHover(null);
  };
  const onUp = (): void => {
    drag.current = null;
  };
  const reset = (): void => {
    setView({ i0: 0, i1: Math.max(1, n), ylo: null, yhi: null });
  };

  if (n === 0) return <div className="placeholder">No archived bars for {eod.session?.date ?? "—"}</div>;

  const pStep = niceStep(yhi - ylo, 8);
  const pTicks: number[] = [];
  for (let p = Math.ceil(ylo / pStep) * pStep; p <= yhi; p += pStep) pTicks.push(p);
  const tStep = Math.max(1, Math.round(niceStep(span, 8)));
  const tTicks: number[] = [];
  for (let i = Math.ceil(view.i0 / tStep) * tStep; i < view.i1; i += tStep) if (i >= 0 && i < n) tTicks.push(i);
  const hb = hover ? bars[hover.i] : undefined;
  const lvl = (v: number | null | undefined, cls: string, label: string): React.JSX.Element | null =>
    v === null || v === undefined || v < ylo || v > yhi ? null : (
      <g key={label}>
        <line x1={0} x2={plotW} y1={y(v)} y2={y(v)} className={cls} />
        <text x={4} y={y(v) - 3} className="lvl-label">
          {label} {v.toFixed(1)}
        </text>
      </g>
    );
  const vwapPath = curve
    .map((v, i) => (v === null || i < i0 - 1 || i > i1 ? null : `${x(i).toFixed(1)},${y(v).toFixed(1)}`))
    .filter((s): s is string => s !== null)
    .join(" ");

  return (
    <div ref={wrap} className="eod-chart-wrap">
      <div className="chart-help">wheel: zoom time · shift+wheel or wheel on price axis: zoom price · drag: pan · drag price axis: scale · double-click: reset</div>
      <svg
        className="eod-chart"
        width={W}
        height={H}
        onWheel={onWheel}
        onPointerDown={onDown}
        onPointerMove={onMove}
        onPointerUp={onUp}
        onPointerLeave={() => {
          setHover(null);
          drag.current = null;
        }}
        onDoubleClick={reset}
      >
        <defs>
          <clipPath id="plot-clip">
            <rect x={0} y={0} width={plotW} height={priceH} />
          </clipPath>
          <clipPath id="delta-clip">
            <rect x={0} y={deltaTop} width={plotW} height={DELTA_H} />
          </clipPath>
        </defs>
        {pTicks.map((p) => (
          <g key={`p${String(p)}`}>
            <line x1={0} x2={plotW} y1={y(p)} y2={y(p)} className="grid" />
            <text x={plotW + PROF_W + 4} y={y(p) + 3} className="tick">
              {p.toFixed(pStep < 1 ? 1 : 0)}
            </text>
          </g>
        ))}
        <g clipPath="url(#plot-clip)">
          {zones.map((z) => {
            const top = y(Math.max(z.high, z.low + 1));
            const h = Math.max(2, y(z.low - (z.high === z.low ? 1 : 0)) - top);
            return (
              <g key={`${String(z.low)}-${String(z.high)}`} className={`zone ${z.role === "RESISTANCE" ? "res" : "sup"}`}>
                <rect x={0} width={plotW} y={top} height={h} style={{ opacity: 0.08 + 0.22 * z.strength }} />
                <text x={plotW - 4} y={top - 2} textAnchor="end" className="zone-label">
                  {z.low.toFixed(0)}
                  {z.high !== z.low ? `-${z.high.toFixed(0)}` : ""} {z.role === "RESISTANCE" ? "R" : "S"} ×{z.sources.length} ·{" "}
                  {z.sources.map((s) => s.replace(/_[\d.]+$/, "")).join(", ")}
                </text>
              </g>
            );
          })}
          {vis.map((b, k) => {
            const i = i0 + k;
            const up = b.c >= b.o;
            return (
              <g key={b.t} className={up ? "cdl up" : "cdl down"}>
                <line x1={x(i)} x2={x(i)} y1={y(b.h)} y2={y(b.l)} />
                <rect x={x(i) - bw * 0.35} width={Math.max(1, bw * 0.7)} y={y(Math.max(b.o, b.c))} height={Math.max(1, Math.abs(y(b.o) - y(b.c)))} />
              </g>
            );
          })}
          {vwapPath ? <polyline points={vwapPath} className="vwap-curve" /> : null}
          {lvl(eod.indicators?.poc, "lvl poc", "POC")}
          {lvl(eod.indicators?.vah, "lvl va", "VAH")}
          {lvl(eod.indicators?.val, "lvl va", "VAL")}
          {showBubbles
            ? (eod.bubbles ?? []).map((bb) => {
                const i = tIndex.get(bb.t);
                if (i === undefined || i < i0 || i >= i1) return null;
                const r = 3 + 9 * Math.sqrt(bb.vol / bmax);
                return <circle key={`${bb.t}-${String(bb.price)}`} cx={x(i)} cy={y(bb.price + 2.5)} r={r} className={`bubble ${bb.side === "BUY" ? "buy" : "sell"}`} />;
              })
            : null}
        </g>
        {prof.map((p) => {
          const w = ((p.buy + p.sell + p.uncl) / pmax) * (PROF_W - 6);
          if (p.price + 5 < ylo || p.price > yhi) return null;
          return <rect key={p.price} x={plotW + PROF_W - w} y={y(p.price + 5)} width={w} height={Math.max(1, y(p.price) - y(p.price + 5) - 1)} className="prof" />;
        })}
        <text x={plotW + 2} y={12} className="tick">
          profile
        </text>
        <line x1={0} x2={plotW} y1={deltaMid} y2={deltaMid} className="axis" />
        <g clipPath="url(#delta-clip)">
          {vis.map((b, k) => {
            const i = i0 + k;
            if (b.delta === null) return null;
            const h = (Math.abs(b.delta) / dmax) * (DELTA_H / 2 - 2);
            return <rect key={`d${b.t}`} x={x(i) - bw * 0.35} width={Math.max(1, bw * 0.7)} y={b.delta >= 0 ? deltaMid - h : deltaMid} height={h} className={b.delta >= 0 ? "dl up" : "dl down"} />;
          })}
        </g>
        <text x={4} y={deltaTop + 10} className="tick">
          delta per bar{vis.every((b) => b.delta === null) ? " — none archived (candle-only session)" : ""}
        </text>
        {tTicks.map((i) => (
          <text key={`t${String(i)}`} x={x(i)} y={H - 4} textAnchor="middle" className="tick">
            {bars[i]?.t.slice(11, 16)}
          </text>
        ))}
        {hover && hb ? (
          <g pointerEvents="none">
            <line x1={x(hover.i)} x2={x(hover.i)} y1={0} y2={deltaTop + DELTA_H} className="crosshair" />
            <g transform={`translate(${String(Math.min(hover.x + 12, plotW - 190))},${String(Math.max(4, hover.y - 96))})`}>
              <rect width={180} height={92} rx={4} className="tip" />
              <text x={8} y={16} className="tip-t">{hb.t.slice(11, 16)}  O {hb.o.toFixed(1)}  C {hb.c.toFixed(1)}</text>
              <text x={8} y={32} className="tip-t">H {hb.h.toFixed(1)}  L {hb.l.toFixed(1)}</text>
              <text x={8} y={48} className="tip-t">Vol {hb.v === null ? "—" : hb.v.toLocaleString("en-IN")}</text>
              <text x={8} y={64} className={`tip-t ${hb.delta !== null && hb.delta < 0 ? "down" : "up"}`}>
                Delta {hb.delta === null ? "— (not archived)" : `${hb.delta > 0 ? "+" : ""}${hb.delta.toLocaleString("en-IN")}`}
              </text>
              <text x={8} y={80} className="tip-t">
                VWAP {(curve[hover.i] ?? null) === null ? "—" : (curve[hover.i] ?? 0).toFixed(1)}  uncl {hb.uncl === null ? "—" : `${(hb.uncl * 100).toFixed(1)}%`}
              </text>
            </g>
          </g>
        ) : null}
      </svg>
      <div className="chart-foot">
        VWAP curve: CANDLE-tier approximation ({eod.vwap_curve?.method ?? "—"}); archived exact session VWAP{" "}
        {(eod.indicators?.vwap ?? null) === null ? "—" : (eod.indicators?.vwap ?? 0).toFixed(2)}. Zones: merged per Options §4.10 from {zones.length ? "profile, previous-day, naked-POC, HVN and footprint levels" : "—"}
        {eod.options.snapshot_ts ? " and the option chain" : " (no option chain stored for this day)"}.
      </div>
    </div>
  );
}
