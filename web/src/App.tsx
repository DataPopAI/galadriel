import { useEffect, useState } from "react";
import { useFrame } from "./useFrame";
import type { Frame } from "./types";
import { TopBar } from "./components/TopBar";
import { CriticalBanner } from "./components/CriticalBanner";
import { Dashboard } from "./pages/Dashboard";
import { AuthPage } from "./pages/AuthPage";
import { ItDeskPage } from "./pages/ItDeskPage";
import { OptionsEod } from "./pages/EodPages";
import { JournalPage } from "./pages/JournalPage";
import { SettingsPage } from "./pages/SettingsPage";
import { useEod } from "./eod/useEod";

/** UI_SPEC §0: six pages, left navigation, top bar, critical banner on every page, heartbeat from the shell. */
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

function navDot(label: string, f: Frame | null): string | null {
  if (label === "Authentication") return f?.fyers.connected ? null : "red";
  if (label === "IT Desk") return f && (f.engine?.critical?.length ?? 0) > 0 ? "red" : null;
  return null;
}

export function App(): React.JSX.Element {
  const { frame, connected } = useFrame();
  const { eod, error: eodError } = useEod();
  const [path, go] = usePath();
  const [collapsed, setCollapsed] = useState(false);

  useEffect(() => {
    // the heartbeat lives in a worker so rendering can never starve it
    const w = new Worker(new URL("./heartbeat.worker.ts", import.meta.url), { type: "module" });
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
    case "/options":
      page = <OptionsEod eod={eod} error={eodError} />;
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
              {dot ? <span className={`dot ${dot}`} title="needs attention" /> : null}
            </a>
          );
        })}
      </nav>
      <main>
        <TopBar frame={frame} connected={connected} />
        <CriticalBanner frame={frame} connected={connected} />
        {/* the dashboard stays mounted on every tab (owner 2026-12-06): its chart keeps zoom, timeframe,
            layers and drawings instead of resetting when the owner browses elsewhere */}
        <section className="page" hidden={page !== null}>
          <Dashboard frame={frame} eod={eod} eodError={eodError} />
        </section>
        {page !== null ? <section className="page">{page}</section> : null}
      </main>
    </div>
  );
}
