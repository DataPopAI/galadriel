/**
 * Agent-network background: a randomly moving mesh of points (owner change 2026-12-02, replacing the
 * rotating pixel orb of UI_SPEC §1.5).
 *
 * Points drift in random directions while the whole cloud slowly rotates about its centre; any two closer
 * than `linkDist` are joined by a line whose opacity falls with distance, so the mesh continuously
 * re-forms. It moves ALL the time (owner, 2026-12-02); the pace still carries information:
 *   TRADING / ACCUMULATING / ARMED  → fast drift and rotation
 *   READY / PREPARING               → medium
 *   STOPPED / BOOT                  → slow idle drift
 *   HARD_HALT                       → slow, colour shifted toward red
 * Capped at 30 fps (ORB_MAX_FPS), paused while the tab is hidden, and held still under the OS
 * reduced-motion setting. Drawn on its own canvas behind the graph at low opacity, so desk circles and
 * labels stay readable. Pure rendering: it never reads or changes trading state beyond the rung it is given.
 */

export type Rung =
  | "BOOT"
  | "PREPARING"
  | "READY"
  | "ACCUMULATING"
  | "ARMED"
  | "TRADING"
  | "STOPPED"
  | "HARD_HALT";

export interface MeshOptions {
  readonly points: number;
  readonly linkDist: number; // px
  readonly maxFps: number;
  readonly opacity: number;
  readonly rng: () => number;
}

export interface MeshPoint {
  x: number;
  y: number;
  vx: number;
  vy: number;
}

export const DEFAULT_MESH: MeshOptions = {
  points: 64,
  linkDist: 70,
  maxFps: 30,
  opacity: 0.35,
  rng: Math.random,
};

/** Pixels per second for each state. */
export function speedFor(rung: Rung): number {
  switch (rung) {
    case "TRADING":
    case "ACCUMULATING":
    case "ARMED":
      return 24;
    case "READY":
    case "PREPARING":
      return 14;
    case "BOOT":
    case "STOPPED":
    case "HARD_HALT":
      return 9;
  }
}

/** Radians per second the whole cloud turns about its centre — never zero. */
export function spinFor(rung: Rung): number {
  return speedFor(rung) >= 24 ? 0.12 : speedFor(rung) >= 14 ? 0.07 : 0.04;
}

/** RGB of points and links: sky blue, shifted to red under a hard halt. */
export function colourFor(rung: Rung): readonly [number, number, number] {
  return rung === "HARD_HALT" ? [239, 68, 68] : [56, 189, 248];
}

export function seedPoints(
  n: number,
  w: number,
  h: number,
  rng: () => number,
): MeshPoint[] {
  const pts: MeshPoint[] = [];
  for (let i = 0; i < n; i++) {
    const a = rng() * Math.PI * 2;
    pts.push({ x: rng() * w, y: rng() * h, vx: Math.cos(a), vy: Math.sin(a) });
  }
  return pts;
}

/**
 * Advance every point by `dt` seconds at `speed` px/s. Headings wander a little each step (a random walk
 * on the direction), and points reflect off the edges, so the mesh never settles into a pattern.
 */
export function step(
  pts: MeshPoint[],
  dt: number,
  speed: number,
  w: number,
  h: number,
  rng: () => number,
  spin = 0,
): void {
  if (dt <= 0) return;
  const cx = w / 2;
  const cy = h / 2;
  const ca = Math.cos(spin * dt);
  const sa = Math.sin(spin * dt);
  for (const p of pts) {
    if (spin !== 0) {
      const rx = p.x - cx;
      const ry = p.y - cy;
      p.x = cx + rx * ca - ry * sa;
      p.y = cy + rx * sa + ry * ca;
    }
    const turn = (rng() - 0.5) * 0.6 * dt * 4;
    const c = Math.cos(turn);
    const s = Math.sin(turn);
    const vx = p.vx * c - p.vy * s;
    const vy = p.vx * s + p.vy * c;
    p.vx = vx;
    p.vy = vy;
    p.x += p.vx * speed * dt;
    p.y += p.vy * speed * dt;
    if (p.x < 0) {
      p.x = -p.x;
      p.vx = Math.abs(p.vx);
    } else if (p.x > w) {
      p.x = 2 * w - p.x;
      p.vx = -Math.abs(p.vx);
    }
    if (p.y < 0) {
      p.y = -p.y;
      p.vy = Math.abs(p.vy);
    } else if (p.y > h) {
      p.y = 2 * h - p.y;
      p.vy = -Math.abs(p.vy);
    }
  }
}

/** Pairs of point indices closer than `dist`, with a link opacity in (0, 1]. */
export function links(
  pts: readonly MeshPoint[],
  dist: number,
): [number, number, number][] {
  const out: [number, number, number][] = [];
  const d2 = dist * dist;
  for (let i = 0; i < pts.length; i++) {
    const a = pts[i];
    if (a === undefined) continue;
    for (let j = i + 1; j < pts.length; j++) {
      const b = pts[j];
      if (b === undefined) continue;
      const dx = a.x - b.x;
      const dy = a.y - b.y;
      const q = dx * dx + dy * dy;
      if (q < d2) out.push([i, j, 1 - Math.sqrt(q) / dist]);
    }
  }
  return out;
}

/** Mounts the mesh on a canvas. Returns a controller to feed the rung and to stop it. */
export function mountAgentMesh(
  canvas: HTMLCanvasElement,
  initial: Rung,
  opts: MeshOptions = DEFAULT_MESH,
): { setRung: (r: Rung) => void; destroy: () => void } {
  const ctx = canvas.getContext("2d");
  let rung: Rung = initial;
  let raf = 0;
  let last = 0;
  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)");
  const minFrameMs = 1000 / opts.maxFps;
  let w = canvas.clientWidth || canvas.width;
  let h = canvas.clientHeight || canvas.height;
  const pts = seedPoints(opts.points, w, h, opts.rng);

  const resize = (): void => {
    const dpr = window.devicePixelRatio || 1;
    w = canvas.clientWidth || w;
    h = canvas.clientHeight || h;
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
    ctx?.setTransform(dpr, 0, 0, dpr, 0, 0);
  };

  const draw = (): void => {
    if (!ctx) return;
    const [r, g, b] = colourFor(rung);
    ctx.clearRect(0, 0, w, h);
    ctx.lineWidth = 1;
    for (const [i, j, a] of links(pts, opts.linkDist)) {
      const p = pts[i];
      const q = pts[j];
      if (p === undefined || q === undefined) continue;
      ctx.strokeStyle = `rgba(${String(r)},${String(g)},${String(b)},${String(a * opts.opacity)})`;
      ctx.beginPath();
      ctx.moveTo(p.x, p.y);
      ctx.lineTo(q.x, q.y);
      ctx.stroke();
    }
    ctx.fillStyle = `rgba(${String(r)},${String(g)},${String(b)},${String(Math.min(1, opts.opacity * 2))})`;
    for (const p of pts) {
      ctx.beginPath();
      ctx.arc(p.x, p.y, 1.6, 0, Math.PI * 2);
      ctx.fill();
    }
  };

  const frame = (t: number): void => {
    raf = 0;
    if (document.hidden) return; // resumed by visibilitychange
    if (t - last >= minFrameMs) {
      const dt = last === 0 ? 0 : Math.min(0.1, (t - last) / 1000);
      last = t;
      // reduced motion (an OS accessibility setting) slows the mesh to a crawl, never stops it
      const k = reduced.matches ? 0.25 : 1;
      step(pts, dt, speedFor(rung) * k, w, h, opts.rng, spinFor(rung) * k);
      draw();
    }
    raf = requestAnimationFrame(frame);
  };

  const kick = (): void => {
    if (raf === 0 && !document.hidden) {
      last = 0;
      raf = requestAnimationFrame(frame);
    }
  };

  const onVis = (): void => {
    if (!document.hidden) kick();
  };
  resize();
  draw();
  kick();
  window.addEventListener("resize", resize);
  document.addEventListener("visibilitychange", onVis);
  return {
    setRung: (r: Rung) => {
      rung = r;
      draw();
      kick();
    },
    destroy: () => {
      if (raf !== 0) cancelAnimationFrame(raf);
      window.removeEventListener("resize", resize);
      document.removeEventListener("visibilitychange", onVis);
    },
  };
}
