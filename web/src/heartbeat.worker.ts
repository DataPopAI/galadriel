/**
 * Dashboard heartbeat on its own timer in a Web Worker (SYSTEM_ARCHITECTURE §3.C.3): a page busy drawing
 * a dense chart must never look like "dashboard closed" to the engine (Execution §6.2B.6). Sends from the
 * app shell on ANY page. Interval: DASH_HEARTBEAT_SEC (10 s); the engine's timeout is 60 s.
 */

const EVERY_MS = 10_000;

async function beat(): Promise<void> {
  try {
    await fetch("/api/heartbeat", {
      method: "POST",
      credentials: "same-origin",
      keepalive: true,
    });
  } catch {
    // a missed beat is visible to the engine as absence; nothing to do here
  }
}

void beat();
setInterval(() => void beat(), EVERY_MS);
