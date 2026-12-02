import { useEffect, useState } from "react";
import { useFrame } from "./useFrame";
import type { Frame } from "./types";
import { TopBar } from "./components/TopBar";
import { CriticalBanner } from "./components/CriticalBanner";
import { Dashboard } from "./pages/Dashboard";
import { AuthPage } from "./pages/AuthPage";
import { ItDeskPage } from "./pages/ItDeskPage";
import { Pending } from "./pages/Pending";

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
  const [path, go] = usePath();
  const [collapsed, setCollapsed] = useState(false);

  useEffect(() => {
    // the heartbeat lives in a worker so rendering can never starve it
    const w = new Worker(new URL("./heartbeat.worker.ts", import.meta.url), { type: "module" });
    return () => {
      w.terminate();
    };
  }, []);

  let page: React.JSX.Element;
  switch (path) {
    case "/auth":
      page = <AuthPage frame={frame} />;
      break;
    case "/it":
      page = <ItDeskPage frame={frame} connected={connected} />;
      break;
    case "/options":
      page = <Pending title="Options" what="the full option chain, greeks, writer columns and the IV smile" />;
      break;
    case "/journal":
      page = <Pending title="Trading Journal" what="Live / Paper / All trades with their reasons and P&L" />;
      break;
    case "/settings":
      page = <Pending title="Risk & Settings" what="risk state, halts, acknowledgements, configuration and Telegram" />;
      break;
    default:
      page = <Dashboard frame={frame} />;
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
        <section className="page">{page}</section>
      </main>
    </div>
  );
}
