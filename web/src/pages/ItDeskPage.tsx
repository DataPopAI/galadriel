import type { Frame } from "../types";

/** UI_SPEC §5 (first part): feeds and processes as the gateway sees them; desk rows once the engine runs. */
export function ItDeskPage({ frame, connected }: { frame: Frame | null; connected: boolean }): React.JSX.Element {
  const rows: [string, boolean | null, string][] = [
    ["Gateway stream", connected, connected ? "live" : "reconnecting"],
    ["Fyers token", frame ? frame.fyers.connected : null, frame?.fyers.valid_until ? `valid until ${frame.fyers.valid_until}` : "none"],
    ["Recorder", frame ? frame.recorder.active : null, frame?.recorder.last_write ? `last write ${frame.recorder.last_write}` : "no data today"],
    ["Engine", frame ? frame.engine !== null : null, frame?.engine ? `rung ${frame.engine.rung ?? "?"}` : "not running (Phase 10)"],
  ];
  const desks = Object.entries(frame?.engine?.desks ?? {});
  return (
    <div className="card padded">
      <h2>IT Desk</h2>
      <table className="health">
        <tbody>
          {rows.map(([k, ok, detail]) => (
            <tr key={k}>
              <td>{ok === null ? "⚪" : ok ? "🟢" : "🔴"}</td>
              <td>{k}</td>
              <td>{detail}</td>
            </tr>
          ))}
          {desks.map(([k, h]) => (
            <tr key={k}>
              <td>{h.status === "OK" ? "🟢" : h.status === "FAULT" ? "🔴" : h.status === "DEGRADED" ? "🟡" : "⚪"}</td>
              <td>{k} desk</td>
              <td>
                {h.status}
                {h.age_sec !== undefined ? ` · last publish ${String(h.age_sec)} s ago` : ""}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
