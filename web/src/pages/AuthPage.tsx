import type { Frame } from "../types";

/** UI_SPEC §4: Connect to Fyers, status, token validity. The token itself never reaches the browser. */
export function AuthPage({ frame }: { frame: Frame | null }): React.JSX.Element {
  const f = frame?.fyers;
  return (
    <div className="card padded">
      <h2>Authentication</h2>
      <p>
        Redirect URL registered with Fyers: <code>https://trade.blemai.app/fyers/callback</code>. Fyers requires 2FA once a
        day; Telegram reminds you at 08:45 if you have not signed in.
      </p>
      <p className={f?.connected ? "ok" : "bad"}>{f?.connected ? "✓ Connected to Fyers" : "✖ Not connected — the app cannot trade or read market data"}</p>
      {f?.issued ? (
        <table className="tbl kv">
          <tbody>
            <tr><td>App</td><td>{f.app ?? "—"} ({f.profile ?? "—"})</td></tr>
            <tr><td>Token issued</td><td>{f.issued_at?.replace("T", " ").slice(0, 19) ?? f.issued}</td></tr>
            <tr><td>Valid until</td><td>{f.valid_until?.replace("T", " ").slice(0, 16)} IST (Fyers ends every token at 06:30)</td></tr>
            <tr>
              <td>START today</td>
              <td className={f.start_ok ? "ok" : "bad"}>{f.start_ok ? "✓ token valid through 15:45 — START will pass the token check" : "✖ this token would fail START (not valid through 15:45): sign in again"}</td>
            </tr>
            {f.connected && (f.minutes_left ?? 999) <= 60 ? <tr><td>Expiry</td><td className="bad">Expires in {f.minutes_left} min</td></tr> : null}
          </tbody>
        </table>
      ) : null}
      <p className="muted">
        Market data is recorded automatically from your sign-in to the close, and the dashboard shows it live — no START
        needed. Data before the sign-in is not available (Fyers sockets need today&apos;s token).
      </p>
      <a className="btn start" href="/fyers/login">
        Connect to Fyers
      </a>
    </div>
  );
}
