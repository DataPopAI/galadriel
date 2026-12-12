import { useEffect, useState } from "react";

/**
 * PAPER / LIVE trading switch (owner 2026-12-04). PAPER is always available; LIVE stays locked while
 * /api/mode lists any blocker (1-month PAPER trial, LIVE order path, LIVE_TRADING_ENABLED, PROD app).
 */

interface Mode {
  mode: "PAPER" | "LIVE";
  live_locked: boolean;
  blockers: string[];
  paper: {
    since: string;
    sessions: number;
    target_sessions: number;
    closed_trades: number;
    earliest_live: string;
  };
}

export function ModeSwitch(): React.JSX.Element {
  const [m, setM] = useState<Mode | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  useEffect(() => {
    const load = async (): Promise<void> => {
      try {
        const r = await fetch("/api/mode", {
          cache: "no-store",
          credentials: "same-origin",
        });
        if (r.ok) setM((await r.json()) as Mode);
      } catch {
        /* retry on next mount */
      }
    };
    void load();
    const id = setInterval(() => void load(), 60_000);
    return () => {
      clearInterval(id);
    };
  }, []);
  const choose = async (mode: "PAPER" | "LIVE"): Promise<void> => {
    const r = await fetch("/api/mode", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mode }),
    });
    const body = (await r.json()) as { error?: string; blockers?: string[] };
    setMsg(
      r.ok
        ? null
        : `${body.error ?? "refused"}: ${(body.blockers ?? []).join(" · ")}`,
    );
    setOpen(!r.ok);
  };
  const p = m?.paper;
  return (
    <span className="mode-switch">
      <button
        type="button"
        className={m?.mode !== "LIVE" ? "on" : ""}
        onClick={() => void choose("PAPER")}
      >
        PAPER
      </button>
      <button
        type="button"
        className={m?.mode === "LIVE" ? "on live" : "locked"}
        title={m?.blockers.join("\n") ?? ""}
        onClick={() => void choose("LIVE")}
      >
        LIVE{m?.live_locked !== false ? " 🔒" : ""}
      </button>
      {p ? (
        <span className="muted">
          {" "}
          PAPER trial day {p.sessions}/{p.target_sessions} · {p.closed_trades}{" "}
          trades · LIVE not before {p.earliest_live}
        </span>
      ) : null}
      {open && msg ? (
        <div className="mode-msg neg">
          {msg}{" "}
          <button
            type="button"
            onClick={() => {
              setOpen(false);
            }}
          >
            ok
          </button>
        </div>
      ) : null}
    </span>
  );
}
