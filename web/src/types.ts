/**
 * The gateway's display frame (gateway/app.py `frame()`), refreshed every UI_PUBLISH_MS over /ws.
 * `engine` is the engine's latest-value buffer (engine/plumbing/latest.py) or null when no engine is
 * running — the UI must say so, never show a null engine as a quiet market.
 */

import type { Rung } from "./agentMesh";

export type Mode = "PAPER" | "LIVE";

export interface Position {
  readonly group_id?: string;
  readonly symbol?: string;
  readonly lots?: number;
  readonly entry?: number;
  readonly mark?: number;
  readonly open_r?: number;
  readonly stop_underlying?: number;
  readonly stop_premium?: number;
  readonly strategy_id?: string;
  readonly mode?: Mode;
}

export interface Opportunity {
  readonly id: string;
  readonly ts: string;
  readonly strategy_id: string;
  readonly direction: "CE" | "PE";
  readonly relation?: string;
  readonly signal_price?: number;
  readonly level_id?: string;
  readonly level_price?: number;
  readonly status?: string;
}

export interface PnlBlock {
  readonly trades?: number;
  readonly won?: number;
  readonly net?: number;
  readonly r?: number;
}

export interface TerminalLine {
  readonly ts: string;
  readonly mode?: Mode;
  readonly category: string;
  readonly severity?: "INFO" | "WARN" | "ERROR";
  readonly message: string;
}

export interface DeskHealth {
  readonly status: "OK" | "DEGRADED" | "FAULT" | "IDLE";
  readonly age_sec?: number;
}

export interface EngineSnapshot {
  readonly ts: string;
  readonly rung?: Rung;
  readonly mode?: Mode;
  readonly effective_mode?: Mode;
  readonly arm_state?: string;
  readonly blocking?: string;
  readonly price?: number;
  readonly auction_state?: string;
  readonly iv_atm?: number;
  readonly ivp?: number;
  readonly positions?: readonly Position[];
  readonly pnl_today?: { readonly LIVE?: PnlBlock; readonly PAPER?: PnlBlock };
  readonly opportunities?: readonly Opportunity[];
  readonly terminal?: readonly TerminalLine[];
  readonly desks?: Readonly<Record<string, DeskHealth>>;
  readonly stats?: Readonly<Record<string, number | string | null>>;
  readonly critical?: readonly string[];
}

/** One desk's own input check (owner 2026-12-04): DATA UPDATE FAILED when not ok in market hours. */
export interface DeskData {
  readonly ok: boolean;
  readonly age_sec: number | null;
  readonly reason: string;
}

/** Market-data health (gateway `data_status`): the live view's status, lag, each desk's check, Refresh. */
export interface DataStatus {
  readonly status:
    "PRE_OPEN" | "WAITING" | "LIVE" | "CATCHING_UP" | "STALLED" | "CLOSED";
  readonly phase: "PRE_OPEN" | "OPEN" | "CLOSED";
  readonly lag_sec: number | null;
  readonly backlog_sec: number | null;
  readonly recording_age_sec: number | null;
  readonly data_ts: string | null;
  readonly desks: Readonly<Record<string, DeskData>>;
  readonly lagging: boolean;
  readonly failed: readonly string[];
  readonly refresh: {
    readonly request: {
      readonly id: number | null;
      readonly ts: string;
    } | null;
    readonly recorder: {
      readonly ts: string;
      readonly actions: readonly string[];
    } | null;
    readonly services: {
      readonly ts: string;
      readonly actions: readonly string[];
    } | null;
    /** The automatic data watchdog's newest check (every 15 s in market hours). */
    readonly watchdog: {
      readonly ts: string;
      readonly status: string | null;
      readonly actions: readonly string[];
    } | null;
  };
}

export interface Frame {
  readonly ts: string;
  /** Market-data health; absent from an older gateway. */
  readonly data?: DataStatus;
  readonly engine: EngineSnapshot | null;
  /** The trading engine as it runs now: the AI agent service (galadriel-agents); null = not running. */
  readonly agents?: AgentsStatus | null;
  readonly recorder: {
    readonly active: boolean;
    readonly last_write: string | null;
    readonly token_today: boolean;
  };
  readonly fyers: {
    readonly connected: boolean;
    readonly issued?: string;
    readonly issued_at?: string;
    readonly valid_until?: string;
    readonly app?: string;
    readonly profile?: string;
    readonly start_ok?: boolean;
    readonly minutes_left?: number;
    readonly refresh_valid_until?: string | null;
    readonly refresh_days_left?: number | null;
    readonly auto_renew?: boolean;
    readonly pin_configured?: boolean;
  };
}

export interface AgentsStatus {
  readonly ts: string;
  readonly rung: "PREPARING" | "STOPPED" | "ARMED" | "TRADING";
  readonly armed: boolean;
  readonly mode: string;
  readonly configured: boolean | null;
  readonly view_ok: boolean | null;
  readonly last_error: string | null;
  readonly models: {
    readonly desks: string;
    readonly execution: string;
  } | null;
  readonly decision: string | null;
  readonly decision_ts: string | null;
  readonly position: string | null;
  readonly trades_today: number;
  readonly exec_calls_today: number | null;
}
