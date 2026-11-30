/**
 * Placeholder entry for the Galadriel dashboard. The React + Vite app arrives in BUILD_PLAN
 * Phase 11; until then this keeps the strict TypeScript and ESLint gates honest in CI.
 *
 * The browser never holds a Supabase key: every read goes through the gateway (BUILD_PLAN 2.7).
 */

export type Mode = "PAPER" | "LIVE";

export interface SessionBadge {
  readonly mode: Mode;
  readonly configHash: string;
}

export function badgeText(b: SessionBadge): string {
  return `${b.mode} · config ${b.configHash.slice(0, 8)}`;
}
