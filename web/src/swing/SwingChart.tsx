import { useEffect, useMemo, useRef, useState } from "react";
import {
  SWING_TFS,
  fmt,
  useSwingPoll,
  type SwingBar,
  type SwingChartBody,
  type SwingLevel,
  type SwingTf,
} from "./useSwing";

/** A watchlist stock's chart (owner 2026-12-21 13:55): 30m, 1H, 4H, 1D and 1W candles of the cash line, volume
 *  underneath, and the swing support / resistance levels (top 5) when the engine publishes them. Wheel zooms time
 *  around the cursor, drag pans, double-click resets. */

const PAD_R = 64;
const PAD_B = 22;
const VOL_H = 0.16;

interface View {
  readonly i0: number;
  readonly i1: number;
}

function label(t: string, tf: SwingTf): string {
  const d = new Date(t);
  const ist = new Date(d.getTime() + 330 * 60_000);
  const dd = ist.toISOString();
  if (tf === "1d" || tf === "1w") return dd.slice(2, 10);
  return `${dd.slice(5, 10)} ${dd.slice(11, 16)}`;
}

export function SwingChart({ name }: { name: string }): React.JSX.Element {
  const [tf, setTf] = useState<SwingTf>("1d");
  const [body, err] = useSwingPoll<SwingChartBody>(
    `/api/swing/chart?u=${encodeURIComponent(name)}&tf=${tf}`,
    tf === "1d" || tf === "1w" ? 300_000 : 60_000,
  );
  const bars: readonly SwingBar[] = useMemo(() => body?.bars ?? [], [body]);
  const levels: readonly SwingLevel[] = body?.levels ?? [];
  const n = bars.length;
  const home = (): View => ({
    i0: Math.max(-0.5, n - 120),
    i1: n + 3,
  });
  const [view, setView] = useState<View>(home);
  const [seen, setSeen] = useState(`${name}|${tf}|0`);
  const key = `${name}|${tf}|${String(n > 0 ? 1 : 0)}`;
  if (key !== seen) {
    setSeen(key);
    setView(home());
  }
  const host = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState({ w: 800, h: 560 });
  useEffect(() => {
    const el = host.current;
    if (!el) return;
    const ro = new ResizeObserver(() => {
      setSize({
        w: Math.max(200, el.clientWidth),
        h: Math.max(200, el.clientHeight),
      });
    });
    ro.observe(el);
    return () => {
      ro.disconnect();
    };
  }, []);
  const [hover, setHover] = useState<number | null>(null);
  const drag = useRef<{ x: number; v: View } | null>(null);
  const plotW = size.w - PAD_R;
  const plotH = size.h - PAD_B;
  const priceH = plotH * (1 - VOL_H);
  const { i0, i1 } = view;
  const vis = useMemo(() => {
    const a = Math.max(0, Math.floor(i0));
    const b = Math.min(n, Math.ceil(i1));
    return bars.slice(a, b).map((b2, k) => ({ b: b2, i: a + k }));
  }, [bars, i0, i1, n]);
  const [lo, hi] = useMemo(() => {
    let l = Infinity;
    let h = -Infinity;
    for (const { b } of vis) {
      l = Math.min(l, b.l);
      h = Math.max(h, b.h);
    }
    if (!Number.isFinite(l)) return [0, 1];
    const pad = (h - l) * 0.06 || 1;
    return [l - pad, h + pad];
  }, [vis]);
  const vmax = useMemo(
    () => Math.max(1, ...vis.map(({ b }) => b.v ?? 0)),
    [vis],
  );
  const x = (i: number): number => ((i - i0) / (i1 - i0)) * plotW;
  const y = (p: number): number => ((hi - p) / (hi - lo)) * priceH;
  const bw = Math.max(1, (plotW / (i1 - i0)) * 0.7);
  const ticks = useMemo(() => {
    const out: number[] = [];
    const span = hi - lo;
    const raw = span / 8;
    const p10 = 10 ** Math.floor(Math.log10(raw || 1));
    const step =
      [1, 2, 2.5, 5, 10].map((m) => m * p10).find((s) => s >= raw) ?? raw;
    for (let p = Math.ceil(lo / step) * step; p <= hi; p += step) out.push(p);
    return out;
  }, [lo, hi]);
  const onWheel = (e: React.WheelEvent): void => {
    const r = host.current?.getBoundingClientRect();
    if (!r) return;
    const fx = Math.min(1, Math.max(0, (e.clientX - r.left) / plotW));
    const at = i0 + fx * (i1 - i0);
    const k = e.deltaY > 0 ? 1.15 : 1 / 1.15;
    const span = Math.min(Math.max(10, (i1 - i0) * k), Math.max(20, n + 10));
    setView({ i0: at - fx * span, i1: at + (1 - fx) * span });
  };
  const last = bars.at(-1);
  const hb = hover !== null ? bars[hover] : last;
  return (
    <div className="swing-chart">
      <div className="sc-bar">
        <b>{name}</b>
        {SWING_TFS.map((t) => (
          <button
            type="button"
            key={t.tf}
            className={t.tf === tf ? "on" : ""}
            onClick={() => {
              setTf(t.tf);
            }}
          >
            {t.label}
          </button>
        ))}
        {hb ? (
          <span className="sc-ohlc">
            {label(hb.t, tf)} O {fmt(hb.o)} H {fmt(hb.h)} L {fmt(hb.l)} C{" "}
            <i className={hb.c >= hb.o ? "up" : "down"}>{fmt(hb.c)}</i> Vol{" "}
            {(hb.v ?? 0).toLocaleString("en-IN")}
          </span>
        ) : null}
        {body && body.live_minutes > 0 ? (
          <span className="muted">· today live</span>
        ) : null}
      </div>
      <div
        className="sc-plot"
        ref={host}
        onWheel={onWheel}
        onMouseDown={(e) => {
          drag.current = { x: e.clientX, v: view };
        }}
        onMouseUp={() => {
          drag.current = null;
        }}
        onMouseLeave={() => {
          drag.current = null;
          setHover(null);
        }}
        onMouseMove={(e) => {
          const r = host.current?.getBoundingClientRect();
          if (!r) return;
          const d = drag.current;
          if (d) {
            const di = ((e.clientX - d.x) / plotW) * (d.v.i1 - d.v.i0);
            setView({ i0: d.v.i0 - di, i1: d.v.i1 - di });
            return;
          }
          const i = Math.round(i0 + ((e.clientX - r.left) / plotW) * (i1 - i0));
          setHover(i >= 0 && i < n ? i : null);
        }}
        onDoubleClick={() => {
          setView(home());
        }}
      >
        {err ? <div className="sc-msg">chart: {err}</div> : null}
        {body && n === 0 ? (
          <div className="sc-msg">
            No candles stored yet for {name}: the first history load runs after
            today&apos;s session.
          </div>
        ) : null}
        <svg width={size.w} height={size.h}>
          {ticks.map((p) => (
            <g key={p} className="sc-grid">
              <line x1={0} x2={plotW} y1={y(p)} y2={y(p)} />
              <text x={plotW + 4} y={y(p) + 4}>
                {fmt(p)}
              </text>
            </g>
          ))}
          {levels.map((z) => {
            const res = z.role === "RESISTANCE";
            return (
              <g key={z.id} className={`sc-lvl ${res ? "res" : "sup"}`}>
                <rect
                  x={0}
                  width={plotW}
                  y={y(z.high)}
                  height={Math.max(2, y(z.low) - y(z.high))}
                />
                <line x1={0} x2={plotW} y1={y(z.price)} y2={y(z.price)} />
                <text x={6} y={res ? y(z.high) - 3 : y(z.low) + 11}>
                  {z.label} {fmt(z.price)} · {z.sources.slice(0, 3).join(" + ")}
                </text>
                <title>{`${z.label} ${fmt(z.price)} (${fmt(z.low)}–${fmt(z.high)}), score ${z.score.toFixed(1)}\n${z.sources.join("\n")}`}</title>
              </g>
            );
          })}
          {vis.map(({ b, i }) => {
            const up = b.c >= b.o;
            const cx = x(i);
            const vh = ((b.v ?? 0) / vmax) * plotH * VOL_H;
            return (
              <g key={b.t} className={`sc-cdl ${up ? "up" : "down"}`}>
                <rect
                  className="vol"
                  x={cx - bw / 2}
                  width={bw}
                  y={plotH - vh}
                  height={vh}
                />
                <line x1={cx} x2={cx} y1={y(b.h)} y2={y(b.l)} />
                <rect
                  x={cx - bw / 2}
                  width={bw}
                  y={y(Math.max(b.o, b.c))}
                  height={Math.max(1, Math.abs(y(b.o) - y(b.c)))}
                />
              </g>
            );
          })}
          {vis
            .filter((_, k) => k % Math.max(1, Math.ceil(vis.length / 8)) === 0)
            .map(({ b, i }) => (
              <text
                key={`t${b.t}`}
                className="sc-time"
                x={x(i)}
                y={size.h - 6}
                textAnchor="middle"
              >
                {label(b.t, tf)}
              </text>
            ))}
          {last ? (
            <g className="sc-last">
              <line x1={0} x2={plotW} y1={y(last.c)} y2={y(last.c)} />
              <rect x={plotW} y={y(last.c) - 8} width={PAD_R} height={16} />
              <text x={plotW + 4} y={y(last.c) + 4}>
                {fmt(last.c)}
              </text>
            </g>
          ) : null}
          {hover !== null ? (
            <line
              className="sc-cross"
              x1={x(hover)}
              x2={x(hover)}
              y1={0}
              y2={plotH}
            />
          ) : null}
        </svg>
      </div>
      {body?.levels_note ? (
        <div className="sc-note muted">{body.levels_note}</div>
      ) : null}
      {levels.length > 0 ? (
        <div className="sc-levels">
          <table>
            <thead>
              <tr>
                <th>level</th>
                <th>price</th>
                <th>zone</th>
                <th>distance</th>
                <th>strength</th>
                <th>order flow</th>
                <th>last touch</th>
                <th>built from</th>
              </tr>
            </thead>
            <tbody>
              {[...levels]
                .sort((a, b2) => b2.price - a.price)
                .map((z) => (
                  <tr
                    key={`t${z.id}`}
                    className={z.role === "RESISTANCE" ? "res" : "sup"}
                  >
                    <td>{z.label}</td>
                    <td>{fmt(z.price)}</td>
                    <td>
                      {fmt(z.low)}–{fmt(z.high)}
                    </td>
                    <td>
                      {fmt(z.dist)} ({fmt(z.dist_atr, 1)} ATR)
                    </td>
                    <td>
                      {z.strength ?? "—"} · {z.score.toFixed(2)}
                    </td>
                    <td title={z.confirmation?.events.join(", ") ?? ""}>
                      {z.confirmation?.state ?? "—"}
                      {z.confirmation?.events.length
                        ? ` · ${z.confirmation.events.join(", ")}`
                        : ""}
                    </td>
                    <td title={z.confirmation?.last_touch?.why ?? ""}>
                      {z.confirmation?.last_touch
                        ? `${z.confirmation.last_touch.date.slice(5)} ${z.confirmation.last_touch.winner.toLowerCase()}${z.confirmation.last_touch.flow ? "" : " (price)"}`
                        : "—"}
                    </td>
                    <td className="src">{z.sources.slice(0, 4).join(" + ")}</td>
                  </tr>
                ))}
            </tbody>
          </table>
        </div>
      ) : null}
    </div>
  );
}
