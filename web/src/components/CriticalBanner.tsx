import type { Frame } from "../types";

/** UI_SPEC §0: shown on every page while any critical condition exists; cannot be dismissed. */
export function CriticalBanner({
  frame,
  connected,
}: {
  frame: Frame | null;
  connected: boolean;
}): React.JSX.Element | null {
  const items: string[] = [];
  if (!connected) items.push("Gateway stream disconnected — reconnecting");
  if (frame && !frame.fyers.connected)
    items.push(
      "Fyers not connected — the app cannot trade or read market data",
    );
  for (const c of frame?.engine?.critical ?? []) items.push(c);
  if (items.length === 0) return null;
  return (
    <div className="banner" role="alert">
      {items.map((t) => (
        <div key={t}>🔴 {t}</div>
      ))}
    </div>
  );
}
