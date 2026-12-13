import { useEffect, useRef, useState } from "react";
import { mountAgentMesh, type Rung } from "../agentMesh";
import type { DeskHealth } from "../types";

/**
 * UI_SPEC §1.5: one circle per stage of the real data flow, ring colour from each desk's own health block, over the
 * moving point mesh (motion tied to the readiness rung).
 *
 * Owner 2026-12-14 03:25 asked whether the diagram shows the real communication. It did not fully (Memory → Decision
 * and Indicators → Router were wrong; MRTIE, selection, trade quality, day context and learning were missing; the
 * lines had no direction). Every arrow below is a call path in agents/orchestrator.py (docs/ORCHESTRATOR.md §26):
 *
 *  - The three specialists (Orderbook, Indicators, Options; boxed) never talk to each other. Their reports go to
 *    MRTIE (market-state fusion, `mrtie.update`), the selection engine (`select(..., reports)`), the Strategies
 *    agent (payload), the Decision engine (`decide(snap, reports, …)`) and the Supervisor (`supervisor.reports`,
 *    exit evidence only, never orders).
 *  - MRTIE's shared market state goes back to the specialists as context (`market_state_context`), to Strategies
 *    and to selection (`trend=`).
 *  - Memory gives context to the specialists (`memory_context`), Strategies (payload `memory`) and selection
 *    (`memory=` strategy evidence, `perf_stats`). It does not reach the Decision engine.
 *  - The day-type router works on price bars and blocks plans (`blocked = "ROUTER: …"`) before selection and the
 *    Strategies agent see them.
 *  - Selection → Strategies (payload `selection_engine`) and → Decision (`selected=`). Strategies → trade quality
 *    (its p_win) and → Decision (`setup`). Trade quality → Decision (`quality=`; a STATISTICAL_VETO skips a choice).
 *  - Day context (VIX expected range, measured gamma, opening range) → Strategies (payload), → Risk (size factor)
 *    and → Supervisor (exit engine).
 *  - Decision → Risk approval → Execution (PAPER broker) → Supervisor, which exits through Execution.
 *  - Closed trades and the counterfactual ledger → Learning, which moves the Decision engine's desk weights and the
 *    day-context factors / expected-range multiplier. IT = system health only (no data edge).
 */

type Kind = "data" | "context" | "order" | "learn";
interface N {
  id: string;
  label: string;
  x: number;
  y: number;
}
const NODES: readonly N[] = [
  { id: "Memory", label: "Memory", x: 0.1, y: 0.11 },
  { id: "Orderbook", label: "Orderbook", x: 0.1, y: 0.33 },
  { id: "Indicators", label: "Indicators", x: 0.1, y: 0.51 },
  { id: "Options", label: "Options", x: 0.1, y: 0.69 },
  { id: "Router", label: "Day-type router", x: 0.1, y: 0.9 },
  { id: "MRTIE", label: "MRTIE market state", x: 0.34, y: 0.2 },
  { id: "Strategies", label: "Strategies", x: 0.34, y: 0.55 },
  { id: "DayContext", label: "Day context VIX·γ", x: 0.34, y: 0.86 },
  { id: "Selection", label: "Selection", x: 0.57, y: 0.2 },
  { id: "Quality", label: "Trade quality", x: 0.57, y: 0.55 },
  { id: "Learning", label: "Learning", x: 0.57, y: 0.9 },
  { id: "Decision", label: "Decision", x: 0.79, y: 0.33 },
  { id: "Risk", label: "Risk", x: 0.92, y: 0.53 },
  { id: "Execution", label: "Execution", x: 0.92, y: 0.78 },
  { id: "Supervisor", label: "Supervisor", x: 0.7, y: 0.78 },
  { id: "IT", label: "IT", x: 0.93, y: 0.1 },
];
// "SPEC" = the boxed group of the three specialists
const SPEC = ["Orderbook", "Indicators", "Options"];
const EDGES: readonly [string, string, Kind, number?][] = [
  ["SPEC", "MRTIE", "data"],
  ["SPEC", "Selection", "data"],
  ["SPEC", "Strategies", "data"],
  ["SPEC", "Decision", "data"],
  ["SPEC", "Supervisor", "data"],
  ["MRTIE", "SPEC", "context"],
  ["MRTIE", "Strategies", "context"],
  ["MRTIE", "Selection", "context"],
  ["Memory", "SPEC", "context"],
  ["Memory", "Strategies", "context"],
  ["Memory", "Selection", "context"],
  ["Router", "Strategies", "data"],
  ["Router", "Selection", "data", -70], // bent: it would hide behind Router → Strategies
  ["DayContext", "Strategies", "context"],
  ["DayContext", "Risk", "data"],
  ["DayContext", "Supervisor", "data"],
  ["Selection", "Strategies", "data"],
  ["Selection", "Decision", "data"],
  ["Strategies", "Quality", "data"],
  ["Strategies", "Decision", "data"],
  ["Quality", "Decision", "data"],
  ["Decision", "Risk", "order"],
  ["Risk", "Execution", "order"],
  ["Execution", "Supervisor", "order"],
  ["Supervisor", "Execution", "order"],
  ["Supervisor", "Learning", "learn"],
  ["Learning", "Decision", "learn"],
  ["Learning", "DayContext", "learn"],
];
const R = 27; // node radius in px (50px circle + border)
const COL: Record<Kind, string> = {
  data: "#7dd3fc",
  context: "#a78bfa",
  order: "#34d399",
  learn: "#fbbf24",
};

/** Owner 2026-12-12 10:18: a circle blinks ONLY when something is wrong with it during market hours (red = fault,
 * amber = degraded); a healthy circle is steady green, and outside market hours nothing blinks. */
function ring(h: DeskHealth | undefined, marketOpen: boolean): string {
  if (h?.status === "FAULT") return marketOpen ? "red blink" : "red";
  if (h?.status === "DEGRADED") return marketOpen ? "amber blink" : "amber";
  return "green";
}

export function AgentNetwork({
  rung,
  desks,
  marketOpen,
}: {
  rung: Rung;
  desks: Readonly<Record<string, DeskHealth>> | undefined;
  marketOpen: boolean;
}): React.JSX.Element {
  const canvas = useRef<HTMLCanvasElement>(null);
  const box = useRef<HTMLDivElement>(null);
  const ctl = useRef<ReturnType<typeof mountAgentMesh> | null>(null);
  const [size, setSize] = useState({ w: 600, h: 640 });
  useEffect(() => {
    if (!canvas.current) return;
    ctl.current = mountAgentMesh(canvas.current, "STOPPED");
    return () => {
      ctl.current?.destroy();
    };
  }, []);
  useEffect(() => {
    ctl.current?.setRung(rung);
  }, [rung]);
  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const ro = new ResizeObserver((es) => {
      const r = es[0]?.contentRect;
      if (r) setSize({ w: Math.max(200, r.width), h: Math.max(200, r.height) });
    });
    ro.observe(el);
    return () => {
      ro.disconnect();
    };
  }, []);
  const { w, h } = size;
  const px = (id: string): { x: number; y: number } => {
    const n = NODES.find((k) => k.id === id);
    return n ? { x: n.x * w, y: n.y * h } : { x: 0, y: 0 };
  };
  // the specialists' box (px)
  const sp = SPEC.map(px);
  const gx0 = Math.min(...sp.map((p) => p.x)) - R - 8;
  const gx1 = Math.max(...sp.map((p) => p.x)) + R + 8;
  const gy0 = Math.min(...sp.map((p) => p.y)) - R - 6;
  const gy1 = Math.max(...sp.map((p) => p.y)) + R + 6;
  /** where an edge leaves / enters the box or a node, toward point o */
  const anchor = (
    id: string,
    o: { x: number; y: number },
  ): { x: number; y: number } => {
    if (id === "SPEC") {
      if (o.x < gx1) return { x: (gx0 + gx1) / 2, y: gy0 }; // Memory sits above the box
      return { x: gx1, y: Math.min(Math.max(o.y, gy0 + 12), gy1 - 12) };
    }
    const c = px(id);
    const d = Math.hypot(o.x - c.x, o.y - c.y) || 1;
    return {
      x: c.x + ((o.x - c.x) / d) * (R + 2),
      y: c.y + ((o.y - c.y) / d) * (R + 2),
    };
  };
  const centre = (id: string): { x: number; y: number } =>
    id === "SPEC" ? { x: gx1, y: (gy0 + gy1) / 2 } : px(id);
  const paired = new Set(EDGES.map(([a, b]) => `${a}>${b}`));
  return (
    <div className="agents" ref={box}>
      <h3 className="agents-title">AI Agents · coordinated system</h3>
      <canvas ref={canvas} className="mesh" />
      <svg
        className="graph"
        width={w}
        height={h}
        viewBox={`0 0 ${String(w)} ${String(h)}`}
      >
        <defs>
          {(Object.keys(COL) as Kind[]).map((k) => (
            <marker
              key={k}
              id={`arr-${k}`}
              viewBox="0 0 10 10"
              refX={9}
              refY={5}
              markerWidth={7}
              markerHeight={7}
              markerUnits="userSpaceOnUse"
              orient="auto-start-reverse"
            >
              <path d="M0,0 L10,5 L0,10 z" fill={COL[k]} />
            </marker>
          ))}
        </defs>
        <rect
          x={gx0}
          y={gy0}
          width={gx1 - gx0}
          height={gy1 - gy0}
          rx={10}
          fill="none"
          stroke="#94a3b8"
          strokeOpacity={0.5}
          strokeDasharray="4 3"
        />
        <text x={gx0 + 4} y={gy1 + 11} fontSize={9} fill="#94a3b8">
          specialists (never talk to each other)
        </text>
        {EDGES.map(([a, b, k, bendAt]) => {
          const ca = centre(a);
          const cb = centre(b);
          const p = anchor(a, cb);
          const q = anchor(b, ca);
          // a pair running both ways bends apart; others are straight
          const bend = bendAt ?? (paired.has(`${b}>${a}`) ? 14 : 0);
          const mx = (p.x + q.x) / 2;
          const my = (p.y + q.y) / 2;
          const L = Math.hypot(q.x - p.x, q.y - p.y) || 1;
          const cx = mx + (-(q.y - p.y) / L) * bend;
          const cy = my + ((q.x - p.x) / L) * bend;
          return (
            <path
              key={`${a}-${b}`}
              d={`M${String(p.x)},${String(p.y)} Q${String(cx)},${String(cy)} ${String(q.x)},${String(q.y)}`}
              fill="none"
              stroke={COL[k]}
              strokeOpacity={k === "order" ? 0.9 : 0.6}
              strokeWidth={k === "order" ? 2 : 1.2}
              strokeDasharray={
                k === "context" ? "5 3" : k === "learn" ? "2 3" : undefined
              }
              markerEnd={`url(#arr-${k})`}
            />
          );
        })}
        <g
          fontSize={9}
          transform={`translate(${String(w - 150)}, ${String(h - 50)})`}
        >
          {(
            [
              ["data", "reports / plans"],
              ["context", "context (no vote)"],
              ["order", "order path"],
              ["learn", "learning from outcomes"],
            ] as [Kind, string][]
          ).map(([k, t], i) => (
            <g key={k} transform={`translate(0, ${String(i * 11)})`}>
              <line
                x1={0}
                x2={18}
                y1={-3}
                y2={-3}
                stroke={COL[k]}
                strokeWidth={k === "order" ? 2 : 1.2}
                strokeDasharray={
                  k === "context" ? "5 3" : k === "learn" ? "2 3" : undefined
                }
              />
              <text x={22} y={0} fill="#94a3b8">
                {t}
              </text>
            </g>
          ))}
        </g>
      </svg>
      {NODES.map((n) => (
        <div
          key={n.id}
          className={`node ${ring(desks?.[n.id], marketOpen)}`}
          style={{
            left: `${String(n.x * 100)}%`,
            top: `${String(n.y * 100)}%`,
          }}
        >
          <span>{n.label}</span>
        </div>
      ))}
    </div>
  );
}
