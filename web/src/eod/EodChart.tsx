import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { Eod, EodBar } from "./useEod";

/**
 * The archived session chart, TradingView-style (owner requests 2026-12-02).
 *
 * Navigation      drag in the plot pans (time and price) · wheel zooms time around the cursor
 *                 drag the price axis / wheel over it scales price · drag the time axis scales time
 *                 double-click an axis resets it · double-click empty plot resets both · "A" = auto price
 * Drawing tools   cursor · trend line · ray · horizontal line · vertical line · box · price range ·
 *                 marker ▲ / ▼ · text · magnet (snaps to O/H/L/C) · delete selected · clear all
 *                 Lines and boxes: click the first point, click the second (Esc or right-click cancels).
 *                 Click a drawing to select it, drag it to move, drag a handle to reshape, Delete removes it.
 *                 Drawings are kept per session date in this browser (localStorage).
 * Layers          candles, session VWAP curve (CANDLE-tier, labelled), POC/VAH/VAL, merged S/R zones
 *                 (Options §4.10), trade bubbles (Orderbook §6.6.3), volume profile, footprint delta pane.
 *
 * The SVG is absolutely positioned inside a measured host of fixed size, so it can never resize its own
 * container (the cause of the earlier runaway vertical growth), and the wheel never scrolls the page.
 */

const MAX_ZONES = 6;
const AXIS_W = 60;
const TIME_H = 20;
const DELTA_H = 64;
const PROF_W = 70;
const GAP = 6;
const HIT_PX = 6;

type Tool = "cursor" | "trend" | "ray" | "hline" | "vline" | "box" | "range" | "up" | "down" | "text";
type DType = Exclude<Tool, "cursor">;
interface Pt {
  i: number; // bar index (fractional)
  p: number; // price
}
interface Drawing {
  id: string;
  type: DType;
  a: Pt;
  b?: Pt;
  text?: string;
}
interface View {
  i0: number;
  i1: number;
  ylo: number | null; // null = auto-scale
  yhi: number | null;
}
type DragKind =
  | { k: "pan"; x: number; y: number; v: View; lo: number; hi: number }
  | { k: "yscale"; y: number; lo: number; hi: number }
  | { k: "xscale"; x: number; v: View }
  | { k: "move"; id: string; start: Pt; orig: Drawing }
  | { k: "handle"; id: string; which: "a" | "b" };

const TOOLS: readonly { t: Tool; icon: string; title: string }[] = [
  { t: "cursor", icon: "⌖", title: "Cursor (select / move)" },
  { t: "trend", icon: "╱", title: "Trend line" },
  { t: "ray", icon: "↗", title: "Ray" },
  { t: "hline", icon: "─", title: "Horizontal line" },
  { t: "vline", icon: "│", title: "Vertical line" },
  { t: "box", icon: "▭", title: "Box" },
  { t: "range", icon: "⇕", title: "Price range (Δ pts, %, bars)" },
  { t: "up", icon: "▲", title: "Marker up" },
  { t: "down", icon: "▼", title: "Marker down" },
  { t: "text", icon: "T", title: "Text note" },
];
const TWO_CLICK: ReadonlySet<Tool> = new Set<Tool>(["trend", "ray", "box", "range"]);

function niceStep(span: number, target: number): number {
  const raw = span / Math.max(1, target);
  const p = Math.pow(10, Math.floor(Math.log10(raw)));
  const m = raw / p;
  return (m < 1.5 ? 1 : m < 3.5 ? 2 : m < 7.5 ? 5 : 10) * p;
}

function loadDrawings(key: string): Drawing[] {
  try {
    const s = localStorage.getItem(key);
    return s ? (JSON.parse(s) as Drawing[]) : [];
  } catch {
    return [];
  }
}

function distToSeg(px: number, py: number, x1: number, y1: number, x2: number, y2: number): number {
  const dx = x2 - x1;
  const dy = y2 - y1;
  const L = dx * dx + dy * dy;
  const t = L === 0 ? 0 : Math.max(0, Math.min(1, ((px - x1) * dx + (py - y1) * dy) / L));
  return Math.hypot(px - (x1 + t * dx), py - (y1 + t * dy));
}

export function EodChart({ eod }: { eod: Eod }): React.JSX.Element {
  const bars = eod.bars;
  const n = bars.length;
  const host = useRef<HTMLDivElement>(null);
  const svgRef = useRef<SVGSVGElement>(null);
  const [size, setSize] = useState({ w: 800, h: 400 });
  const [view, setView] = useState<View>({ i0: -0.5, i1: Math.max(1, n) + 4, ylo: null, yhi: null });
  // live session: when the view shows the newest bar, a new bar scrolls it along (TradingView's
  // right-edge follow); a view panned back into history stays where the owner left it
  const prevN = useRef(n);
  useEffect(() => {
    const grew = n - prevN.current;
    if (grew > 0) {
      setView((v) => (v.i1 >= prevN.current - 0.5 ? { ...v, i0: v.i0 + grew, i1: v.i1 + grew } : v));
    }
    prevN.current = n;
  }, [n]);
  const [mouse, setMouse] = useState<{ x: number; y: number } | null>(null);
  const [tool, setTool] = useState<Tool>("cursor");
  const [magnet, setMagnet] = useState(true);
  const storeKey = `galadriel.drawings.${eod.session?.date ?? "none"}`;
  const [drawings, setDrawings] = useState<Drawing[]>(() => loadDrawings(storeKey));
  const [draft, setDraft] = useState<Drawing | null>(null);
  const [sel, setSel] = useState<string | null>(null);
  const drag = useRef<DragKind | null>(null);

  useEffect(() => {
    try {
      localStorage.setItem(storeKey, JSON.stringify(drawings));
    } catch {
      /* storage unavailable: drawings live for this page only */
    }
  }, [drawings, storeKey]);

  // measure the HOST; the absolutely positioned SVG inside cannot feed back into its size
  useEffect(() => {
    const el = host.current;
    if (!el) return;
    const ro = new ResizeObserver(() => {
      const w = Math.max(320, Math.floor(el.clientWidth));
      const h = Math.max(240, Math.floor(el.clientHeight));
      setSize((s) => (s.w === w && s.h === h ? s : { w, h }));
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
  const deltaTop = priceH + GAP;
  const deltaMid = deltaTop + DELTA_H / 2;
  const span = view.i1 - view.i0;
  const i0 = Math.max(0, Math.floor(view.i0));
  const i1 = Math.min(n, Math.ceil(view.i1));
  const vis: EodBar[] = bars.slice(i0, i1);
  const autoHi = vis.length ? Math.max(...vis.map((b) => b.h)) : 1;
  const autoLo = vis.length ? Math.min(...vis.map((b) => b.l)) : 0;
  const pad = (autoHi - autoLo) * 0.08 || 1;
  const yhi = view.yhi ?? autoHi + pad;
  const ylo = view.ylo ?? autoLo - pad;
  const auto = view.ylo === null;

  const x = useCallback((i: number): number => ((i - view.i0) / span) * plotW, [view.i0, span, plotW]);
  const y = useCallback((p: number): number => ((yhi - p) / (yhi - ylo)) * priceH, [yhi, ylo, priceH]);
  const iAt = (px: number): number => view.i0 + (px / plotW) * span;
  const pAt = (py: number): number => yhi - (py / priceH) * (yhi - ylo);
  const bw = plotW / span;

  const snap = (px: number, py: number): Pt => {
    const i = iAt(px);
    const p = pAt(py);
    if (!magnet) return { i, p };
    const k = Math.round(i);
    const b = bars[k];
    if (!b) return { i, p };
    const best = [b.o, b.h, b.l, b.c].reduce((acc, v) => (Math.abs(y(v) - py) < Math.abs(y(acc) - py) ? v : acc), b.c);
    return Math.abs(y(best) - py) <= 14 ? { i: k, p: best } : { i, p };
  };

  // wheel must be a non-passive listener so the page never scrolls under the chart
  const wheelRef = useRef<(e: WheelEvent) => void>(() => undefined);
  const onWheel = (e: WheelEvent): void => {
    e.preventDefault();
    const el = svgRef.current;
    if (!el) return;
    const r = el.getBoundingClientRect();
    const px = e.clientX - r.left;
    const py = e.clientY - r.top;
    const k = e.deltaY > 0 ? 1.12 : 1 / 1.12;
    if (e.shiftKey || px > plotW) {
      const at = pAt(Math.min(py, priceH));
      setView((v) => ({ ...v, yhi: at + (yhi - at) * k, ylo: at - (at - ylo) * k }));
      return;
    }
    const at = iAt(px);
    setView((v) => {
      const s = Math.min(Math.max(8, (v.i1 - v.i0) * k), n + 40);
      const f = (at - v.i0) / (v.i1 - v.i0);
      return { ...v, i0: at - f * s, i1: at + (1 - f) * s };
    });
  };
  useEffect(() => {
    wheelRef.current = onWheel;
  });
  useEffect(() => {
    const el = svgRef.current;
    if (!el) return;
    const h = (e: WheelEvent): void => {
      wheelRef.current(e);
    };
    el.addEventListener("wheel", h, { passive: false });
    return () => {
      el.removeEventListener("wheel", h);
    };
  }, []);

  useEffect(() => {
    const k = (e: KeyboardEvent): void => {
      if ((e.key === "Delete" || e.key === "Backspace") && sel && !(e.target instanceof HTMLInputElement)) {
        setDrawings((d) => d.filter((z) => z.id !== sel));
        setSel(null);
      }
      if (e.key === "Escape") {
        setDraft(null);
        setTool("cursor");
      }
    };
    window.addEventListener("keydown", k);
    return () => {
      window.removeEventListener("keydown", k);
    };
  }, [sel]);

  const hitDrawing = (px: number, py: number): { id: string; handle?: "a" | "b" } | null => {
    for (const d of [...drawings].reverse()) {
      const ax = x(d.a.i);
      const ay = y(d.a.p);
      const bx = d.b ? x(d.b.i) : ax;
      const by = d.b ? y(d.b.p) : ay;
      if (d.id === sel) {
        if (Math.hypot(px - ax, py - ay) <= HIT_PX + 2) return { id: d.id, handle: "a" };
        if (d.b && Math.hypot(px - bx, py - by) <= HIT_PX + 2) return { id: d.id, handle: "b" };
      }
      let dist: number;
      if (d.type === "hline") dist = Math.abs(py - ay);
      else if (d.type === "vline") dist = Math.abs(px - ax);
      else if (d.type === "trend") dist = distToSeg(px, py, ax, ay, bx, by);
      else if (d.type === "ray") dist = distToSeg(px, py, ax, ay, bx + (bx - ax) * 50, by + (by - ay) * 50);
      else if (d.type === "box" || d.type === "range") {
        const inX = px >= Math.min(ax, bx) - HIT_PX && px <= Math.max(ax, bx) + HIT_PX;
        const inY = py >= Math.min(ay, by) - HIT_PX && py <= Math.max(ay, by) + HIT_PX;
        dist = inX && inY ? 0 : Infinity;
      } else dist = Math.hypot(px - ax, py - ay) - 4;
      if (dist <= HIT_PX) return { id: d.id };
    }
    return null;
  };

  const region = (px: number, py: number): "plot" | "price" | "time" | "delta" => {
    if (py > deltaTop + DELTA_H) return "time";
    if (px > plotW) return "price";
    if (py > priceH) return "delta";
    return "plot";
  };

  const onDown = (e: React.PointerEvent<SVGSVGElement>): void => {
    if (e.button !== 0) return;
    const r = e.currentTarget.getBoundingClientRect();
    const px = e.clientX - r.left;
    const py = e.clientY - r.top;
    const reg = region(px, py);
    e.currentTarget.setPointerCapture(e.pointerId);
    if (reg === "price") {
      drag.current = { k: "yscale", y: py, lo: ylo, hi: yhi };
      return;
    }
    if (reg === "time") {
      drag.current = { k: "xscale", x: px, v: view };
      return;
    }
    if (reg === "plot" && tool !== "cursor") {
      const pt = snap(px, py);
      const id = `d${String(Date.now())}${String(Math.round(Math.random() * 1e6))}`;
      if (TWO_CLICK.has(tool)) {
        if (draft) {
          setDrawings((d) => [...d, { ...draft, b: pt }]);
          setSel(draft.id);
          setDraft(null);
          setTool("cursor");
        } else setDraft({ id, type: tool, a: pt, b: pt });
        return;
      }
      let text: string | undefined;
      if (tool === "text") {
        const t = window.prompt("Note text");
        if (!t) return;
        text = t;
      }
      setDrawings((d) => [...d, text === undefined ? { id, type: tool, a: pt } : { id, type: tool, a: pt, text }]);
      setSel(id);
      setTool("cursor");
      return;
    }
    if (reg === "plot") {
      const hit = hitDrawing(px, py);
      if (hit) {
        setSel(hit.id);
        const d = drawings.find((z) => z.id === hit.id);
        if (d) {
          drag.current = hit.handle
            ? { k: "handle", id: d.id, which: hit.handle }
            : { k: "move", id: d.id, start: { i: iAt(px), p: pAt(py) }, orig: d };
        }
        return;
      }
      setSel(null);
    }
    drag.current = { k: "pan", x: px, y: py, v: view, lo: ylo, hi: yhi };
  };

  const onMove = (e: React.PointerEvent<SVGSVGElement>): void => {
    const r = e.currentTarget.getBoundingClientRect();
    const px = e.clientX - r.left;
    const py = e.clientY - r.top;
    setMouse({ x: px, y: py });
    if (draft) setDraft({ ...draft, b: snap(px, py) });
    const d = drag.current;
    if (!d) return;
    if (d.k === "pan") {
      const di = (-(px - d.x) / plotW) * (d.v.i1 - d.v.i0);
      const dy = py - d.y;
      const dp = (dy / priceH) * (d.hi - d.lo);
      const keepAuto = d.v.ylo === null && Math.abs(dy) < 4;
      setView({ i0: d.v.i0 + di, i1: d.v.i1 + di, ylo: keepAuto ? null : d.lo + dp, yhi: keepAuto ? null : d.hi + dp });
    } else if (d.k === "yscale") {
      const k = Math.exp((py - d.y) / 150);
      const mid = (d.lo + d.hi) / 2;
      setView((v) => ({ ...v, ylo: mid - (mid - d.lo) * k, yhi: mid + (d.hi - mid) * k }));
    } else if (d.k === "xscale") {
      const k = Math.exp(-(px - d.x) / 200);
      const s = Math.min(Math.max(8, (d.v.i1 - d.v.i0) * k), n + 40);
      setView((v) => ({ ...v, i0: d.v.i1 - s, i1: d.v.i1 }));
    } else if (d.k === "move") {
      const di = iAt(px) - d.start.i;
      const dp = pAt(py) - d.start.p;
      const o = d.orig;
      setDrawings((all) =>
        all.map((z) =>
          z.id === d.id ? { ...z, a: { i: o.a.i + di, p: o.a.p + dp }, ...(o.b ? { b: { i: o.b.i + di, p: o.b.p + dp } } : {}) } : z,
        ),
      );
    } else {
      const pt = snap(px, py);
      setDrawings((all) => all.map((z) => (z.id === d.id ? { ...z, [d.which]: pt } : z)));
    }
  };

  const onUp = (): void => {
    drag.current = null;
  };

  const resetAll = (): void => {
    setView({ i0: -0.5, i1: Math.max(1, n) + 4, ylo: null, yhi: null });
  };
  const onDouble = (e: React.MouseEvent<SVGSVGElement>): void => {
    const r = e.currentTarget.getBoundingClientRect();
    const px = e.clientX - r.left;
    const py = e.clientY - r.top;
    const reg = region(px, py);
    if (reg === "price") setView((v) => ({ ...v, ylo: null, yhi: null }));
    else if (reg === "time") setView((v) => ({ ...v, i0: -0.5, i1: Math.max(1, n) + 4 }));
    else if (reg === "plot" && !hitDrawing(px, py)) resetAll();
  };

  const curve = eod.vwap_curve?.values ?? [];
  const zones = useMemo(() => (eod.levels ?? []).slice(0, MAX_ZONES), [eod.levels]);
  const showBubbles = eod.display?.show_bubbles ?? false;
  const tIndex = useMemo(() => new Map(bars.map((b, i) => [b.t, i])), [bars]);
  const dmax = Math.max(1, ...vis.map((b) => Math.abs(b.delta ?? 0)));
  const prof = eod.profile;
  const pmax = Math.max(1, ...prof.map((p) => p.buy + p.sell + p.uncl));
  const bmax = Math.max(1, ...(eod.bubbles ?? []).map((b) => b.vol));

  if (n === 0) return <div className="placeholder">No archived bars for {eod.session?.date ?? "—"}</div>;

  const pStep = niceStep(yhi - ylo, Math.max(4, Math.round(priceH / 45)));
  const pTicks: number[] = [];
  for (let p = Math.ceil(ylo / pStep) * pStep; p <= yhi; p += pStep) pTicks.push(p);
  const tStep = Math.max(1, Math.round(niceStep(span, Math.max(4, Math.round(plotW / 90)))));
  const tTicks: number[] = [];
  for (let i = Math.ceil(Math.max(0, view.i0) / tStep) * tStep; i < Math.min(n, view.i1); i += tStep) tTicks.push(i);

  const inChart = mouse !== null && mouse.x >= 0 && mouse.x <= plotW && mouse.y <= deltaTop + DELTA_H;
  const hRaw = inChart ? Math.round(iAt(mouse.x)) : n - 1;
  const hIdx = Math.min(n - 1, Math.max(0, hRaw));
  const hb = bars[hIdx];
  const crossOk = inChart && hRaw >= 0 && hRaw < n;
  const crossP = mouse !== null && mouse.y >= 0 && mouse.y <= priceH && mouse.x <= plotW ? pAt(mouse.y) : null;
  const vAt = curve[hIdx];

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

  const renderDrawing = (d: Drawing, preview: boolean): React.JSX.Element => {
    const ax = x(d.a.i);
    const ay = y(d.a.p);
    const bx = d.b ? x(d.b.i) : ax;
    const by = d.b ? y(d.b.p) : ay;
    const cls = `drw${d.id === sel ? " sel" : ""}${preview ? " preview" : ""}`;
    let body: React.JSX.Element;
    switch (d.type) {
      case "trend":
        body = <line x1={ax} y1={ay} x2={bx} y2={by} />;
        break;
      case "ray":
        body = <line x1={ax} y1={ay} x2={bx + (bx - ax) * 50} y2={by + (by - ay) * 50} />;
        break;
      case "hline":
        body = (
          <>
            <line x1={0} x2={plotW} y1={ay} y2={ay} />
            <text x={plotW - 4} y={ay - 3} textAnchor="end" className="drw-label">
              {d.a.p.toFixed(1)}
            </text>
          </>
        );
        break;
      case "vline":
        body = <line x1={ax} x2={ax} y1={0} y2={priceH} />;
        break;
      case "box":
        body = <rect x={Math.min(ax, bx)} y={Math.min(ay, by)} width={Math.abs(bx - ax)} height={Math.abs(by - ay)} className="drw-box" />;
        break;
      case "range": {
        const dp = (d.b?.p ?? d.a.p) - d.a.p;
        const nb = Math.round((d.b?.i ?? d.a.i) - d.a.i);
        body = (
          <>
            <rect
              x={Math.min(ax, bx)}
              y={Math.min(ay, by)}
              width={Math.abs(bx - ax)}
              height={Math.abs(by - ay)}
              className={`drw-range ${dp >= 0 ? "up" : "down"}`}
            />
            <text x={(ax + bx) / 2} y={Math.min(ay, by) - 4} textAnchor="middle" className="drw-label">
              {`${dp >= 0 ? "+" : ""}${dp.toFixed(1)} pts (${((dp / d.a.p) * 100).toFixed(2)}%) · ${String(nb)} bars`}
            </text>
          </>
        );
        break;
      }
      case "up":
        body = <path d={`M ${String(ax)} ${String(ay + 2)} l -6 11 h 12 z`} className="drw-mk up" />;
        break;
      case "down":
        body = <path d={`M ${String(ax)} ${String(ay - 2)} l -6 -11 h 12 z`} className="drw-mk down" />;
        break;
      case "text":
        body = (
          <text x={ax} y={ay} className="drw-text">
            {d.text}
          </text>
        );
        break;
    }
    return (
      <g key={d.id + (preview ? "-p" : "")} className={cls}>
        {body}
        {d.id === sel && !preview ? (
          <>
            <circle cx={ax} cy={ay} r={4} className="handle" />
            {d.b ? <circle cx={bx} cy={by} r={4} className="handle" /> : null}
          </>
        ) : null}
      </g>
    );
  };

  const pick = (t: Tool): void => {
    setTool(t);
    setDraft(null);
  };

  return (
    <div className="eod-chart-wrap">
      <div className="chart-tools" role="toolbar" aria-label="Drawing tools">
        {TOOLS.map((t) => (
          <button
            key={t.t}
            type="button"
            title={t.title}
            className={tool === t.t ? "on" : ""}
            onClick={() => {
              pick(t.t);
            }}
          >
            {t.icon}
          </button>
        ))}
        <span className="sep" />
        <button
          type="button"
          title="Magnet: snap to open/high/low/close"
          className={magnet ? "on" : ""}
          onClick={() => {
            setMagnet((m) => !m);
          }}
        >
          ⊙
        </button>
        <button
          type="button"
          title="Delete selected (Delete key)"
          disabled={!sel}
          onClick={() => {
            setDrawings((d) => d.filter((z) => z.id !== sel));
            setSel(null);
          }}
        >
          ⌫
        </button>
        <button
          type="button"
          title="Remove all drawings"
          disabled={drawings.length === 0}
          onClick={() => {
            setDrawings([]);
            setSel(null);
          }}
        >
          ✕
        </button>
        <button type="button" title="Reset view (or double-click the chart)" onClick={resetAll}>
          ⟲
        </button>
      </div>
      <div className="chart-main">
        <div className="chart-legend">
          <b>NIFTY FUT · 1m · {eod.session?.date}</b>
          {hb ? (
            <span>
              {" "}
              {hb.t.slice(11, 16)} O <i>{hb.o.toFixed(1)}</i> H <i>{hb.h.toFixed(1)}</i> L <i>{hb.l.toFixed(1)}</i> C{" "}
              <i className={hb.c >= hb.o ? "up" : "down"}>{hb.c.toFixed(1)}</i> Vol <i>{hb.v === null ? "—" : hb.v.toLocaleString("en-IN")}</i> Δ{" "}
              <i className={(hb.delta ?? 0) < 0 ? "down" : "up"}>{hb.delta === null ? "—" : `${hb.delta > 0 ? "+" : ""}${hb.delta.toLocaleString("en-IN")}`}</i> VWAP{" "}
              <i className="vw">{vAt === null || vAt === undefined ? "—" : vAt.toFixed(1)}</i>
            </span>
          ) : null}
        </div>
        <div ref={host} className="chart-host">
          <svg
            ref={svgRef}
            className={`eod-chart tool-${tool}`}
            width={W}
            height={H}
            onPointerDown={onDown}
            onPointerMove={onMove}
            onPointerUp={onUp}
            onPointerLeave={() => {
              setMouse(null);
            }}
            onDoubleClick={onDouble}
            onContextMenu={(e) => {
              e.preventDefault();
              setDraft(null);
              setTool("cursor");
            }}
          >
            <defs>
              <clipPath id="plot-clip">
                <rect x={0} y={0} width={plotW} height={priceH} />
              </clipPath>
              <clipPath id="delta-clip">
                <rect x={0} y={deltaTop} width={plotW} height={DELTA_H} />
              </clipPath>
              <clipPath id="prof-clip">
                <rect x={plotW} y={0} width={PROF_W} height={priceH} />
              </clipPath>
            </defs>
            <rect x={0} y={0} width={W} height={H} className="bg" />
            {pTicks.map((p) => (
              <g key={`p${String(p)}`}>
                <line x1={0} x2={plotW} y1={y(p)} y2={y(p)} className="grid" />
                <text x={plotW + PROF_W + 6} y={y(p) + 3} className="tick">
                  {p.toFixed(pStep < 1 ? 1 : 0)}
                </text>
              </g>
            ))}
            {tTicks.map((i) => (
              <line key={`g${String(i)}`} x1={x(i)} x2={x(i)} y1={0} y2={priceH} className="grid" />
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
                    return (
                      <circle
                        key={`${bb.t}-${String(bb.price)}`}
                        cx={x(i)}
                        cy={y(bb.price + 2.5)}
                        r={3 + 9 * Math.sqrt(bb.vol / bmax)}
                        className={`bubble ${bb.side === "BUY" ? "buy" : "sell"}`}
                      />
                    );
                  })
                : null}
              {drawings.map((d) => renderDrawing(d, false))}
              {draft ? renderDrawing(draft, true) : null}
            </g>
            <g clipPath="url(#prof-clip)">
              {prof.map((p) => {
                const w = ((p.buy + p.sell + p.uncl) / pmax) * (PROF_W - 6);
                return <rect key={p.price} x={plotW + PROF_W - w} y={y(p.price + 5)} width={w} height={Math.max(1, y(p.price) - y(p.price + 5) - 1)} className="prof" />;
              })}
            </g>
            <line x1={plotW + PROF_W} x2={plotW + PROF_W} y1={0} y2={deltaTop + DELTA_H} className="axis" />
            <line x1={0} x2={W} y1={deltaTop + DELTA_H} y2={deltaTop + DELTA_H} className="axis" />
            <line x1={0} x2={plotW} y1={deltaMid} y2={deltaMid} className="axis" />
            <g clipPath="url(#delta-clip)">
              {vis.map((b, k) => {
                const i = i0 + k;
                if (b.delta === null) return null;
                const h = (Math.abs(b.delta) / dmax) * (DELTA_H / 2 - 2);
                return (
                  <rect
                    key={`d${b.t}`}
                    x={x(i) - bw * 0.35}
                    width={Math.max(1, bw * 0.7)}
                    y={b.delta >= 0 ? deltaMid - h : deltaMid}
                    height={h}
                    className={b.delta >= 0 ? "dl up" : "dl down"}
                  />
                );
              })}
            </g>
            <text x={4} y={deltaTop + 10} className="tick">
              Δ per bar{vis.every((b) => b.delta === null) ? " — none archived" : ""}
            </text>
            {tTicks.map((i) => (
              <text key={`t${String(i)}`} x={x(i)} y={H - 6} textAnchor="middle" className="tick">
                {bars[i]?.t.slice(11, 16)}
              </text>
            ))}
            {crossOk && hb ? (
              <g pointerEvents="none">
                <line x1={x(hIdx)} x2={x(hIdx)} y1={0} y2={deltaTop + DELTA_H} className="crosshair" />
                <rect x={x(hIdx) - 22} y={deltaTop + DELTA_H + 2} width={44} height={16} className="axis-tag" />
                <text x={x(hIdx)} y={deltaTop + DELTA_H + 14} textAnchor="middle" className="axis-tag-t">
                  {hb.t.slice(11, 16)}
                </text>
                {hb.delta !== null && mouse.y >= deltaTop ? (
                  <text x={x(hIdx) + 6} y={deltaTop + 22} className={`delta-tag ${hb.delta < 0 ? "down" : "up"}`}>
                    {`${hb.delta > 0 ? "+" : ""}${hb.delta.toLocaleString("en-IN")}`}
                  </text>
                ) : null}
              </g>
            ) : null}
            {crossP !== null && mouse !== null ? (
              <g pointerEvents="none">
                <line x1={0} x2={plotW} y1={mouse.y} y2={mouse.y} className="crosshair" />
                <rect x={plotW + PROF_W + 1} y={mouse.y - 8} width={AXIS_W - 2} height={16} className="axis-tag" />
                <text x={plotW + PROF_W + 6} y={mouse.y + 4} className="axis-tag-t">
                  {crossP.toFixed(1)}
                </text>
              </g>
            ) : null}
            <g
              className={`auto-btn${auto ? " on" : ""}`}
              onPointerDown={(e) => {
                e.stopPropagation();
                setView((v) => ({ ...v, ylo: null, yhi: null }));
              }}
            >
              <title>Auto-scale price</title>
              <rect x={W - AXIS_W + 4} y={H - TIME_H + 2} width={18} height={16} rx={3} />
              <text x={W - AXIS_W + 13} y={H - TIME_H + 14} textAnchor="middle">
                A
              </text>
            </g>
          </svg>
        </div>
        <div className="chart-foot">
          VWAP curve: CANDLE-tier ({eod.vwap_curve?.method ?? "—"}); archived exact session VWAP{" "}
          {(eod.indicators?.vwap ?? null) === null ? "—" : (eod.indicators?.vwap ?? 0).toFixed(2)}. Zones merged per Options §4.10
          {eod.options.snapshot_ts ? " incl. the option chain" : " (no option chain stored for this day)"}.
        </div>
      </div>
    </div>
  );
}
