import { useEffect, useState } from "react";
import { useFrame } from "./useFrame";
import type { Frame } from "./types";
import { TopBar } from "./components/TopBar";
import { CriticalBanner } from "./components/CriticalBanner";
import { Dashboard } from "./pages/Dashboard";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { AuthPage } from "./pages/AuthPage";
import { ItDeskPage } from "./pages/ItDeskPage";
import { OptionsEod } from "./pages/EodPages";
import { SwingOptions } from "./swing/SwingOptions";
import { SwingPicks } from "./swing/SwingPicks";
import { JournalPage } from "./pages/JournalPage";
import { SettingsPage } from "./pages/SettingsPage";
import { useEod } from "./eod/useEod";

/** UI_SPEC §0: pages (the Strategy tester was removed 2026-12-19), left navigation, top bar, critical banner on every page, heartbeat from the shell. */
const PAGES = [
  { path: "/", label: "Dashboard", icon: "◧" },
  { path: "/options", label: "Options", icon: "⛓" },
  { path: "/journal", label: "Trading Journal", icon: "☰" },
  { path: "/auth", label: "Authentication", icon: "⚿" },
  { path: "/it", label: "IT Desk", icon: "⚙" },
  { path: "/settings", label: "Risk & Settings", icon: "⚖" },
] as const;

function usePath(): [string, (p: string) => void] {
  const [path, setPath] = useState(location.pathname);
  useEffect(() => {
    const on = (): void => {
      setPath(location.pathname);
    };
    window.addEventListener("popstate", on);
    return () => {
      window.removeEventListener("popstate", on);
    };
  }, []);
  return [
    path,
    (p: string) => {
      history.pushState(null, "", p);
      setPath(p);
    },
  ];
}

/** After the Fyers PIN the callback returns here with ?fyers=<outcome> (owner 2026-12-12: no blank page). */
const FYERS_OUTCOME: Record<string, [string, string]> = {
  signed_in: [
    "ok",
    "Signed in to Fyers. Today's token is stored: recording, charts and analysis start within a minute. Trading itself still needs START.",
  ],
  exchange_failed: [
    "bad",
    "Fyers sign-in failed while exchanging the code. Open Authentication and sign in again.",
  ],
  no_code: [
    "bad",
    "Fyers did not return an authorisation code. Open Authentication and sign in again.",
  ],
};

function useFyersOutcome(): [[string, string] | null, () => void] {
  const [msg, setMsg] = useState<[string, string] | null>(() => {
    const k = new URLSearchParams(location.search).get("fyers");
    return k ? (FYERS_OUTCOME[k] ?? null) : null;
  });
  useEffect(() => {
    if (new URLSearchParams(location.search).has("fyers")) {
      history.replaceState(null, "", location.pathname); // the outcome is shown once, not kept in the URL
    }
  }, []);
  return [
    msg,
    () => {
      setMsg(null);
    },
  ];
}

function navDot(label: string, f: Frame | null): string | null {
  if (label === "Authentication") return f?.fyers.connected ? null : "red";
  if (label === "IT Desk")
    return f && (f.engine?.critical?.length ?? 0) > 0 ? "red" : null;
  return null;
}

export function App(): React.JSX.Element {
  const { frame, connected } = useFrame();
  const { eod, error: eodError } = useEod();
  const [path, go] = usePath();
  const [collapsed, setCollapsed] = useState(false);
  const [fyersMsg, clearFyers] = useFyersOutcome();

  useEffect(() => {
    // the heartbeat lives in a worker so rendering can never starve it
    const w = new Worker(new URL("./heartbeat.worker.ts", import.meta.url), {
      type: "module",
    });
    return () => {
      w.terminate();
    };
  }, []);

  let page: React.JSX.Element | null;
  switch (path) {
    case "/auth":
      page = <AuthPage frame={frame} />;
      break;
    case "/it":
      page = <ItDeskPage frame={frame} connected={connected} />;
      break;
    case "/options": {
      // owner 2026-12-22 12:44: the Options page shows the stock on the dashboard's chart ("NIFTY": the Nifty chain)
      let sel = "NIFTY";
      try {
        sel =
          window.localStorage.getItem("galadriel.swing.selected") ?? "NIFTY";
      } catch {
        /* storage blocked: the Nifty chain */
      }
      page =
        sel === "NIFTY" ? (
          <OptionsEod eod={eod} error={eodError} />
        ) : (
          <div className="swing-opt-page card">
            <SwingPicks key={`sp-${sel}`} name={sel} />
            <SwingOptions key={`so-${sel}`} name={sel} />
          </div>
        );
      break;
    }
    case "/system": // merged into the dashboard (owner 2026-12-12 09:51)
      page = null;
      break;
    case "/journal":
      page = <JournalPage />;
      break;
    case "/settings":
      page = <SettingsPage />;
      break;
    default:
      page = null;
  }

  return (
    <div className={`shell ${collapsed ? "collapsed" : ""}`}>
      <nav className="nav">
        <button
          className="nav-toggle"
          onClick={() => {
            setCollapsed(!collapsed);
          }}
          aria-label="Collapse navigation"
        >
          ☰
        </button>
        {PAGES.map((p) => {
          const dot = navDot(p.label, frame);
          return (
            <a
              key={p.path}
              href={p.path}
              className={path === p.path ? "active" : ""}
              onClick={(e) => {
                e.preventDefault();
                go(p.path);
              }}
            >
              <span className="icon">{p.icon}</span>
              <span className="label">{p.label}</span>
              {dot ? (
                <span className={`dot ${dot}`} title="needs attention" />
              ) : null}
            </a>
          );
        })}
      </nav>
      <main>
        <TopBar frame={frame} connected={connected} />
        <CriticalBanner frame={frame} connected={connected} />
        {fyersMsg ? (
          <div className={`fyers-banner ${fyersMsg[0]}`} role="status">
            {fyersMsg[1]}{" "}
            <button onClick={clearFyers} aria-label="Dismiss">
              ×
            </button>
          </div>
        ) : null}
        {/* the dashboard stays mounted on every tab (owner 2026-12-06): its chart keeps zoom, timeframe,
            layers and drawings instead of resetting when the owner browses elsewhere */}
        <section className="page" hidden={page !== null}>
          <ErrorBoundary name="The dashboard">
            <Dashboard frame={frame} eod={eod} eodError={eodError} />
          </ErrorBoundary>
        </section>
        {page !== null ? (
          <section className="page">
            <ErrorBoundary key={path} name="This page">
              {page}
            </ErrorBoundary>
          </section>
        ) : null}
      </main>
    </div>
  );
}
