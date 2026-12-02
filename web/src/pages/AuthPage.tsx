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
      {f?.issued ? <p>Token issued {f.issued} · valid until {f.valid_until}</p> : null}
      <a className="btn start" href="/fyers/login">
        Connect to Fyers
      </a>
    </div>
  );
}
