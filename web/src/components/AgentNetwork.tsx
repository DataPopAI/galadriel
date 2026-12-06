import "@fontsource/great-vibes/400.css";
import { useEffect, useRef } from "react";
import { mountAgentMesh, type Rung } from "../agentMesh";
import type { DeskHealth } from "../types";

/**
 * UI_SPEC §1.5: one circle per desk on the real data-flow graph, ring colour from each desk's own health
 * block, over the moving point mesh (motion tied to the readiness rung).
 */

// The AI agent layer as it runs (AI_AGENTS_SPEC; owner 2026-12-07): five desk agents brief independently and
// each feeds the Execution agent directly; Execution decides and the Risk code checks and enforces. The IT
// desk is the system-health ring only (no agent), so it has no edge.
// desks on an arc centred on Execution, so every desk → Execution line is radial and none passes behind
// another desk's circle
const NODES: readonly { id: string; x: number; y: number }[] = [
  { id: "Orderbook", x: 0.27, y: 0.28 },
  { id: "Indicators", x: 0.17, y: 0.42 },
  { id: "Options", x: 0.13, y: 0.58 },
  { id: "Strategies", x: 0.17, y: 0.74 },
  { id: "Memory", x: 0.27, y: 0.88 },
  { id: "Execution", x: 0.6, y: 0.58 },
  { id: "Risk", x: 0.86, y: 0.58 },
  { id: "IT", x: 0.86, y: 0.86 },
];

const EDGES: readonly [string, string][] = [
  ["Orderbook", "Execution"],
  ["Indicators", "Execution"],
  ["Options", "Execution"],
  ["Strategies", "Execution"],
  ["Memory", "Execution"],
  ["Execution", "Risk"],
];

/** Owner request 2026-12-02: green blinks while the session is live and the desks are working
 * (rung ACCUMULATING / ARMED / TRADING); otherwise the green stays lit, steady. Faults keep red/amber. */
const WORKING: ReadonlySet<Rung> = new Set<Rung>([
  "ACCUMULATING",
  "ARMED",
  "TRADING",
]);
function ring(h: DeskHealth | undefined, working: boolean): string {
  if (h?.status === "FAULT") return "red blink";
  if (h?.status === "DEGRADED") return "amber";
  return working ? "green blink" : "green";
}

export function AgentNetwork({
  rung,
  desks,
}: {
  rung: Rung;
  desks: Readonly<Record<string, DeskHealth>> | undefined;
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
      <h3 className="agents-title">AI Agents</h3>
      <div className="brand">
        <div className="brand-name">Galadriel</div>
        <div className="brand-sub">Created by Rushiraj Mungase</div>
      </div>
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
          className={`node ${ring(desks?.[n.id], WORKING.has(rung))}`}
          style={{
            left: `${String(n.x * 100)}%`,
            top: `${String(n.y * 100)}%`,
          }}
        >
          <span>{n.id}</span>
        </div>
      ))}
    </div>
  );
}
