import type { Frame } from "../types";

/** UI_SPEC §4: Connect to Fyers, status, token validity. The token itself never reaches the browser. */
export function AuthPage({
  frame,
}: {
  frame: Frame | null;
}): React.JSX.Element {
  const f = frame?.fyers;
  return (
    <div className="card padded">
      <h2>Authentication</h2>
      <p>
        Redirect URL registered with Fyers:{" "}
        <code>https://trade.blemai.app/fyers/callback</code>. Fyers requires the
        full 2FA sign-in once every 15 days; in between the token renews itself
        each morning; Telegram reminds you at 08:45 if there is no valid token.
      </p>
      <p className={f?.connected ? "ok" : "bad"}>
        {f?.connected
          ? "✓ Connected to Fyers"
          : "✖ Not connected — the app cannot trade or read market data"}
      </p>
      {f?.issued ? (
        <table className="tbl kv">
          <tbody>
            <tr>
              <td>App</td>
              <td>
                {f.app ?? "—"} ({f.profile ?? "—"})
              </td>
            </tr>
            <tr>
              <td>Token issued</td>
              <td>{f.issued_at?.replace("T", " ").slice(0, 19) ?? f.issued}</td>
            </tr>
            <tr>
              <td>Valid until</td>
              <td>
                {f.valid_until?.replace("T", " ").slice(0, 16)} IST (Fyers ends
                every token at 06:30)
              </td>
            </tr>
            <tr>
              <td>START today</td>
              <td className={f.start_ok ? "ok" : "bad"}>
                {f.start_ok
                  ? "✓ token valid through 15:45 — START will pass the token check"
                  : f.auto_renew
                    ? `✖ this token ends ${f.valid_until?.slice(11, 16) ?? "06:30"} IST, before 15:45 — the 08:35 auto-renewal will replace it before the open`
                    : `✖ this token ends ${f.valid_until?.slice(11, 16) ?? "06:30"} IST, before 15:45 (Fyers ends every token at 06:30, so a sign-in before 06:30 does not last the day) — sign in again after 06:30`}
              </td>
            </tr>
            {f.connected && (f.minutes_left ?? 999) <= 60 ? (
              <tr>
                <td>Expiry</td>
                <td className="bad">Expires in {f.minutes_left} min</td>
              </tr>
            ) : null}
            <tr>
              <td>Daily auto-renewal</td>
              <td className={f.auto_renew ? "ok" : "bad"}>
                {f.auto_renew
                  ? `✓ on — the recorder renews the token by itself each morning before the open; full sign-in again by ${f.refresh_valid_until?.replace("T", " ").slice(0, 16) ?? "—"} IST (${String(f.refresh_days_left ?? "—")} days left)`
                  : !f.refresh_valid_until
                    ? "✖ off — sign in once more to store a 15-day refresh token"
                    : "✖ off — the 15-day refresh token is stored, but renewing it needs your 4-digit Fyers PIN: add the line FYERS_PIN=<your PIN> to /etc/galadriel/env on the server (only you enter it; it never reaches the browser). Without it, sign in each morning after 06:30"}
              </td>
            </tr>
            {f.auto_renew && (f.refresh_days_left ?? 99) <= 2 ? (
              <tr>
                <td>Refresh token</td>
                <td className="bad">
                  Expires in {String(f.refresh_days_left)} days — sign in again
                  to keep data starting at 09:15
                </td>
              </tr>
            ) : null}
          </tbody>
        </table>
      ) : null}
      <p className="muted">
        Market data is recorded automatically from the pre-open to the close,
        and the dashboard shows it live — no START needed. With auto-renewal on,
        the token is renewed before the 09:00 pre-open, so order flow, candles
        and the option chain start at 09:15. If the feeds ever start late,
        futures candles and option OI for the missed minutes are filled from
        Fyers history; tick-by-tick depth and trade flow cannot be recovered
        after the fact.
      </p>
      <a className="btn start" href="/fyers/login">
        Connect to Fyers
      </a>
    </div>
  );
}
