import { useEffect, useRef } from "react";
import { mountAgentMesh, type Rung } from "../agentMesh";
import type { DeskHealth } from "../types";

/**
 * UI_SPEC §1.5: one circle per desk on the real data-flow graph, ring colour from each desk's own health
 * block, over the moving point mesh (motion tied to the readiness rung).
 */

// The coordinated system as it runs (owner brief 2026-12-12; docs/ORCHESTRATOR.md): the three specialists
// (Orderbook, Indicators, Options) report on ONE market snapshot to the Strategies agent and to the central
// Decision engine; Memory gives context (no vote) to both; Strategies proposes the setup; the Decision engine
// (code) decides; Risk approval (code) checks every entry; Execution (PAPER broker) fills; the position
// Supervisor with the trade-management engine manages and exits through Execution. IT = system health only.
const NODES: readonly { id: string; label: string; x: number; y: number }[] = [
  { id: "Orderbook", label: "Orderbook", x: 0.1, y: 0.3 },
  { id: "Indicators", label: "Indicators", x: 0.1, y: 0.56 },
  { id: "Options", label: "Options", x: 0.1, y: 0.82 },
  { id: "Memory", label: "Memory", x: 0.4, y: 0.24 },
  { id: "Strategies", label: "Strategies", x: 0.4, y: 0.87 },
  { id: "Router", label: "Day-type router", x: 0.4, y: 0.56 },
  { id: "Decision", label: "Decision", x: 0.62, y: 0.56 },
  { id: "Risk", label: "Risk", x: 0.8, y: 0.3 },
  { id: "Execution", label: "Execution", x: 0.9, y: 0.62 },
  { id: "Supervisor", label: "Supervisor", x: 0.72, y: 0.88 },
  { id: "IT", label: "IT", x: 0.93, y: 0.13 },
];

const EDGES: readonly [string, string][] = [
  ["Orderbook", "Decision"],
  ["Indicators", "Decision"],
  ["Options", "Decision"],
  ["Orderbook", "Strategies"],
  ["Indicators", "Strategies"],
  ["Options", "Strategies"],
  ["Memory", "Strategies"],
  ["Memory", "Decision"],
  ["Strategies", "Decision"],
  ["Indicators", "Router"],
  ["Router", "Strategies"],
  ["Router", "Decision"],
  ["Decision", "Risk"],
  ["Risk", "Execution"],
  ["Execution", "Supervisor"],
];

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
  const ctl = useRef<ReturnType<typeof mountAgentMesh> | null>(null);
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
  const pos = (id: string): { x: number; y: number } =>
    NODES.find((n) => n.id === id) ?? { x: 0, y: 0 };
  return (
    <div className="agents">
      <h3 className="agents-title">AI Agents · coordinated system</h3>
      <canvas ref={canvas} className="mesh" />
      <svg className="graph" viewBox="0 0 100 100" preserveAspectRatio="none">
        {EDGES.map(([a, b]) => (
          <line
            key={`${a}-${b}`}
            x1={pos(a).x * 100}
            y1={pos(a).y * 100}
            x2={pos(b).x * 100}
            y2={pos(b).y * 100}
          />
        ))}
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
