import { useEffect, useState } from "react";
import type { Frame } from "./types";

const POLL_MS = 2000;

/**
 * The newest frame from /ws (coalesced by the gateway; frames are never queued here either — each one
 * replaces the last). Reconnects with backoff; a 4401 close means the session expired → login page.
 *
 * While the socket is down, /api/state is polled every POLL_MS so status (Fyers, recorder, engine) never
 * freezes at its last value — a socket that cannot upgrade (proxy, server without a WebSocket library)
 * once left the dashboard showing "Fyers not connected" after a successful sign-in.
 */
export function useFrame(): { frame: Frame | null; connected: boolean } {
  const [frame, setFrame] = useState<Frame | null>(null);
  const [connected, setConnected] = useState(false);
  useEffect(() => {
    let ws: WebSocket | null = null;
    let wait = 1000;
    let timer = 0;
    let poll = 0;
    let closed = false;
    const fetchState = async (): Promise<void> => {
      try {
        const r = await fetch("/api/state", {
          cache: "no-store",
          credentials: "same-origin",
        });
        if (r.status === 401) {
          location.href = `/login?next=${encodeURIComponent(location.pathname)}`;
          return;
        }
        if (r.ok && !closed) setFrame((await r.json()) as Frame);
      } catch {
        /* offline: keep the last frame; the socket retry and the next poll continue */
      }
    };
    const startPoll = (): void => {
      if (poll || closed) return;
      void fetchState();
      poll = window.setInterval(() => void fetchState(), POLL_MS);
    };
    const stopPoll = (): void => {
      window.clearInterval(poll);
      poll = 0;
    };
    const open = (): void => {
      const proto = location.protocol === "https:" ? "wss" : "ws";
      ws = new WebSocket(`${proto}://${location.host}/ws`);
      ws.onopen = () => {
        wait = 1000;
        setConnected(true);
        stopPoll();
      };
      ws.onmessage = (e: MessageEvent<string>) => {
        setFrame(JSON.parse(e.data) as Frame);
      };
      ws.onclose = (e: CloseEvent) => {
        setConnected(false);
        if (e.code === 4401) {
          location.href = `/login?next=${encodeURIComponent(location.pathname)}`;
          return;
        }
        if (!closed) {
          startPoll();
          timer = window.setTimeout(open, wait);
          wait = Math.min(wait * 2, 15_000);
        }
      };
    };
    open();
    // returning from the Fyers sign-in tab: refresh at once instead of waiting for the next frame
    const onVisible = (): void => {
      if (document.visibilityState === "visible") void fetchState();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      closed = true;
      window.clearTimeout(timer);
      stopPoll();
      document.removeEventListener("visibilitychange", onVisible);
      ws?.close();
    };
  }, []);
  return { frame, connected };
}
