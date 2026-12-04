import { useEffect, useState } from "react";
import type { Frame } from "../types";

/**
 * UI_SPEC §0 top bar: START / STOP · PAPER / LIVE (switch and effective mode) · readiness rung · session
 * clock with the next deadline · Fyers dot. STOP asks for an in-page confirmation (no browser dialogs).
 * The PAPER/LIVE switch is display-only until the engine (Phase 10) exposes its confirmed switch.
 */

const DEADLINES: readonly [string, string][] = [
  ["09:15", "open"],
  ["09:35", "arming"],
  ["15:23", "flat start"],
  ["15:29", "hard flat"],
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
      </div>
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
    </header>
  );
}
