import "@fontsource/great-vibes/400.css";
import { useEffect, useState } from "react";
import type { Frame } from "../types";

/**
 * UI_SPEC §0 top bar: START / STOP · PAPER / LIVE (switch and effective mode) · readiness rung · session
 * clock with the next deadline · Fyers dot. STOP asks for an in-page confirmation (no browser dialogs).
 * The PAPER/LIVE switch is display-only until the engine (Phase 10) exposes its confirmed switch.
 */

// owner 2026-12-06 / 07: entries from 09:25; last entry 15:05 (owner 15:12, was 14:54); MIS square-off 15:20, flat by 15:15
const DEADLINES: readonly [string, string][] = [
  ["09:15", "open"],
  ["09:25", "entries open"],
  ["15:05", "last entry"],
  ["15:10", "flat start"],
  ["15:15", "hard flat"],
];

function nextDeadline(now: Date): string {
  const hm = now.toLocaleTimeString("en-GB", {
    timeZone: "Asia/Kolkata",
    hour: "2-digit",
    minute: "2-digit",
  });
  const d = DEADLINES.find(([t]) => t > hm);
  return d ? `${d[1]} ${d[0]}` : "session over";
}

/** The Refresh button (owner 2026-12-04): continue data fetching and fetch what was missed. */
async function refresh(): Promise<string> {
  const r = await fetch("/api/refresh", {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body: "{}",
  });
  const body = (await r.json()) as {
    id?: number;
    note?: string;
    error?: string;
  };
  return r.ok
    ? `REFRESH #${String(body.id ?? "?")}${body.note ? ` (${body.note})` : ": reconnecting feeds, fetching missed data"}`
    : `REFRESH failed: ${body.error ?? String(r.status)}`;
}

async function send(command: "START" | "STOP"): Promise<string> {
  const r = await fetch("/api/command", {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ command, confirm: command === "STOP" }),
  });
  const body = (await r.json()) as { id?: number; error?: string };
  return r.ok
    ? `${command} queued #${String(body.id ?? "?")}`
    : `${command} failed: ${body.error ?? String(r.status)}`;
}

const STATUS_TEXT: Readonly<Record<string, string>> = {
  LIVE: "DATA LIVE",
  PRE_OPEN: "PRE-OPEN",
  CLOSED: "MARKET CLOSED",
  CATCHING_UP: "DATA UPDATE FAILED · catching up",
  STALLED: "DATA UPDATE FAILED · stalled",
  WAITING: "WAITING FOR FYERS SIGN-IN",
};

/** WAITING means "no recording yet today". It is a sign-in problem only when there is no token that lasts the
 * session; otherwise the recorder simply has not started (08:50) — owner 2026-12-14 05:04. */
function waitingText(frame: Frame | null): string {
  const f = frame?.fyers;
  if (!f?.connected) return "WAITING FOR FYERS SIGN-IN";
  if (!f.start_ok)
    return f.auto_renew
      ? "SIGNED IN · TOKEN ENDS 06:30 · AUTO-RENEWS 08:35"
      : "TOKEN ENDS 06:30 · SIGN IN AGAIN AFTER 06:30";
  return "SIGNED IN · DATA STARTS AT 08:50";
}

function DataBadge({
  frame,
}: {
  frame: Frame | null;
}): React.JSX.Element | null {
  const d = frame?.data;
  if (!d) return null;
  const bad = d.lagging || d.failed.length > 0;
  const why = d.failed
    .map((k) => `${k}: ${d.desks[k]?.reason ?? "failed"}`)
    .join(" · ");
  return (
    <div
      className={`data-badge ${bad ? "bad" : d.status === "LIVE" ? "ok" : "idle"}`}
      title={
        why || (d.lag_sec !== null ? `data ${String(d.lag_sec)} s behind` : "")
      }
    >
      {bad && d.status === "LIVE"
        ? "DATA UPDATE FAILED"
        : d.status === "WAITING"
          ? waitingText(frame)
          : (STATUS_TEXT[d.status] ?? d.status)}
      {bad && d.failed.length > 0 && d.failed.length < 5
        ? ` · ${d.failed.join(", ")}`
        : ""}
    </div>
  );
}

export function TopBar({
  frame,
  connected,
}: {
  frame: Frame | null;
  connected: boolean;
}): React.JSX.Element {
  const [now, setNow] = useState(new Date());
  const [confirmStop, setConfirmStop] = useState(false);
  const [note, setNote] = useState("");
  useEffect(() => {
    const t = window.setInterval(() => {
      setNow(new Date());
    }, 1000);
    return () => {
      window.clearInterval(t);
    };
  }, []);
  const eng = frame?.engine ?? null;
  const ag = frame?.agents ?? null;
  const mode = eng?.mode ?? "PAPER";
  const eff = eng?.effective_mode ?? mode;
  return (
    <header className="topbar">
      <div className="controls">
        <button
          className="btn start"
          onClick={() => {
            void send("START").then(setNote);
          }}
        >
          START
        </button>
        {confirmStop ? (
          <span className="confirm">
            Flatten everything?
            <button
              className="btn stop"
              onClick={() => {
                setConfirmStop(false);
                void send("STOP").then(setNote);
              }}
            >
              Confirm STOP
            </button>
            <button
              className="btn"
              onClick={() => {
                setConfirmStop(false);
              }}
            >
              Cancel
            </button>
          </span>
        ) : (
          <button
            className="btn stop"
            onClick={() => {
              setConfirmStop(true);
            }}
          >
            STOP
          </button>
        )}
        <button
          className="btn refresh"
          title="Continue data fetching: reconnect silent feeds, restart stalled data services, fetch missed candles and option OI"
          onClick={() => {
            void refresh().then(setNote);
          }}
        >
          REFRESH
        </button>
      </div>
      <DataBadge frame={frame} />
      <div
        className={`mode ${mode.toLowerCase()}`}
        title="PAPER/LIVE switch (changes are made with confirmation, Phase 10)"
      >
        {mode}
        {eff !== mode ? <span className="eff"> · effective {eff}</span> : null}
      </div>
      <div
        className={`rung ${ag?.armed ? "armed" : ""}`}
        title={
          ag
            ? `AI agents (${ag.models?.desks ?? "?"} / ${ag.models?.execution ?? "?"}) · last decision ${ag.decision ?? "—"}${ag.position ? ` · ${ag.position}` : ""}${ag.last_error ? ` · ${ag.last_error}` : ""}`
            : "the AI agent service is not running (starts 08:56 on trading days)"
        }
      >
        {eng
          ? (eng.rung ?? "—")
          : ag
            ? `AI ENGINE ${ag.rung}${ag.position ? ` · ${ag.position}` : ""}`
            : "ENGINE NOT RUNNING"}
      </div>
      <div className="clock">
        {now.toLocaleTimeString("en-GB", { timeZone: "Asia/Kolkata" })} IST ·
        next: {nextDeadline(now)}
      </div>
      <div
        className="fyers"
        title={
          frame?.fyers.valid_until
            ? `valid until ${frame.fyers.valid_until}`
            : "no token"
        }
      >
        <span className={`dot ${frame?.fyers.connected ? "green" : "red"}`} />{" "}
        Fyers
      </div>
      <div className="link" title="gateway stream">
        <span className={`dot ${connected ? "green" : "amber"}`} />
      </div>
      {note ? <div className="note">{note}</div> : null}
      <div className="brand">
        <div className="brand-name">Galadriel</div>
        <div className="brand-sub">Created by Rushiraj Mungase</div>
      </div>
    </header>
  );
}
