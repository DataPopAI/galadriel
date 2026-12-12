import { useCallback, useEffect, useState } from "react";
import { num } from "../eod/useEod";

/**
 * UI_SPEC §6 Risk & Settings: risk state, owner actions (clear the kill switch, clear a halt with a logged
 * reason, set the monthly goal), acknowledgements, Telegram (status, test message, outbox), and the
 * read-only active configuration with its hash. Every action asks for an in-page confirmation (no browser
 * dialogs, UI_SPEC §7) and enters the engine's one command queue; it applies at the next START.
 */

interface Risk {
  capital: { paper: number | null; live: string };
  sizing: {
    policy: string;
    max_trade_risk_pct: number;
    cash_reserve_pct: number;
  };
  limits: {
    daily: number;
    weekly: number;
    monthly: number;
    pcts: Record<string, number>;
    max_drawdown_pct: number;
    flags: string[];
  } | null;
  kill_switch: boolean;
  halts: string;
  acks: Record<string, unknown>;
  goal: {
    month: string;
    label: string | null;
    target: number;
    realised: number;
    progress: number | null;
  } | null;
  commands: {
    id: number;
    ts: string;
    command: string;
    source: string;
    payload: unknown;
    consumed: string | null;
    result: string | null;
  }[];
  telegram: {
    running: boolean;
    backlog: number;
    last_sent: string | null;
    failures: {
      id: number;
      category: string;
      attempts: number;
      error: string;
    }[];
    notify_paper: boolean;
    notify_stop_moves: boolean;
  };
  config: {
    hash: string;
    groups: Record<string, { key: string; value: unknown }[]>;
  };
}

const HALTS = [
  "DAILY_LOSS",
  "WEEKLY_LOSS",
  "CONSECUTIVE_LOSS",
  "ADVERSE_REGIME",
  "MONTHLY_LOSS",
  "MAX_DRAWDOWN",
  "NEGATIVE_EXPECTANCY",
  "RECONCILIATION_FAILED",
  "STOP_DIVERGENCE",
  "HARD_FLAT_BREACH",
  "CAPITAL_UNKNOWN",
];
const ACKS: [string, string][] = [
  [
    "LIVE_TRADING_ENABLED",
    "Allow LIVE trading (refused in this PAPER-only build)",
  ],
  ["LIVE_UNCALIBRATED_ACK", "Allow LIVE before the ECS is calibrated"],
  ["RISK_OVERRIDE_ACK", "Accept loss limits above the spec defaults"],
  ["AGENT_VETO_MODE", "Legacy agent veto (retired: the trade-quality evaluator decides)"],
];

function inr(v: number | null | undefined): string {
  return v === null || v === undefined
    ? "—"
    : `₹${v.toLocaleString("en-IN", { maximumFractionDigits: 0 })}`;
}

async function post(url: string, body: unknown): Promise<string> {
  const r = await fetch(url, {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const b = (await r.json()) as {
    error?: string;
    id?: number;
    note?: string;
    outbox_id?: number | null;
  };
  return r.ok
    ? `Queued #${String(b.id ?? b.outbox_id ?? "?")}${b.note ? ` — ${b.note}` : ""}`
    : `Refused: ${b.error ?? String(r.status)}`;
}

interface Proposal {
  id: number;
  gate: string;
  strategy: string;
  change: string;
  status: "PENDING" | "APPROVED" | "REJECTED" | "REVOKED";
  created: string;
  evidence: {
    n: number;
    blocked_wins: number;
    saved_losses: number;
    timeouts: number;
    win_rate: number | null;
    ci95: [number, number];
  };
  history?: { ts: string; decision: string; source: string }[];
}

async function decideProposal(id: number, decision: string): Promise<string> {
  const r = await fetch(`/api/proposals/${String(id)}`, {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ decision, confirm: true }),
  });
  const b = (await r.json()) as { error?: string; note?: string };
  return r.ok ? (b.note ?? "Done") : `Refused: ${b.error ?? String(r.status)}`;
}

export function SettingsPage(): React.JSX.Element {
  const [props, setProps] = useState<Proposal[]>([]);
  const [d, setD] = useState<Risk | null>(null);
  const [note, setNote] = useState("");
  const [pending, setPending] = useState<{
    label: string;
    run: () => Promise<string>;
  } | null>(null);
  const [halt, setHalt] = useState({ kind: "DAILY_LOSS", reason: "" });
  const [goal, setGoal] = useState({
    month: new Date().toISOString().slice(0, 7),
    target: "",
    label: "",
  });
  const [veto, setVeto] = useState("OFF");
  const [q, setQ] = useState("");
  const load = useCallback(() => {
    void fetch("/api/proposals", {
      credentials: "same-origin",
      cache: "no-store",
    })
      .then(async (r) =>
        r.ok ? ((await r.json()) as { proposals: Proposal[] }).proposals : [],
      )
      .then(setProps)
      .catch(() => {
        setProps([]);
      });
    void fetch("/api/risk", { credentials: "same-origin", cache: "no-store" })
      .then(async (r) => (r.ok ? ((await r.json()) as Risk) : null))
      .then(setD)
      .catch(() => {
        setD(null);
      });
  }, []);
  useEffect(() => {
    load();
    const id = window.setInterval(load, 15_000); // risk state and proposals stay current
    return () => {
      window.clearInterval(id);
    };
  }, [load]);
  const ask = (label: string, run: () => Promise<string>): void => {
    setPending({ label, run });
  };
  const ackVal = (k: string): string => {
    const v = d?.acks[k];
    if (v !== null && typeof v === "object" && "value" in v)
      return `${JSON.stringify(v.value)} (requested)`;
    return JSON.stringify(v);
  };
  return (
    <div className="card padded settings">
      <h2>Risk &amp; Settings</h2>
      {pending ? (
        <div className="confirm-bar">
          {pending.label}?
          <button
            className="btn start"
            onClick={() => {
              const p = pending;
              setPending(null);
              void p.run().then((m) => {
                setNote(m);
                load();
              });
            }}
          >
            Confirm
          </button>
          <button
            className="btn"
            onClick={() => {
              setPending(null);
            }}
          >
            Cancel
          </button>
        </div>
      ) : null}
      {note ? <div className="eod-banner">{note}</div> : null}

      <h3>Rule proposals (weekend review)</h3>
      <p className="muted">
        Each weekend the system replays the week and checks every setup a gate
        refused against what price did next. When a gate clearly blocks winners
        (≥ 30 refusals, 95% interval of their win rate above the 40%
        break-even), it proposes relaxing it here. Nothing changes until you
        approve; an approval applies from the next plan and can be revoked.
        Telegram announces proposals and can reject, never approve.
      </p>
      {props.length === 0 ? (
        <p className="muted">No proposals yet.</p>
      ) : (
        <table className="tbl">
          <thead>
            <tr>
              <th>#</th>
              <th>Change</th>
              <th>Evidence</th>
              <th>Status</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {[...props].reverse().map((p) => (
              <tr key={p.id}>
                <td>{p.id}</td>
                <td>{p.change}</td>
                <td>
                  {`${String(p.evidence.n)} refused: ${String(p.evidence.blocked_wins)} would have won, ${String(p.evidence.saved_losses)} lost, ${String(p.evidence.timeouts)} no result; win rate ${String(p.evidence.win_rate)} (95% ${String(p.evidence.ci95[0])}–${String(p.evidence.ci95[1])})`}
                </td>
                <td>
                  {p.status}
                  {(() => {
                    const h = p.history?.at(-1);
                    return h ? ` · ${h.source} ${h.ts.slice(0, 16)}` : "";
                  })()}
                </td>
                <td>
                  {p.status === "PENDING" ? (
                    <>
                      <button
                        className="btn start"
                        onClick={() => {
                          ask(`Approve #${String(p.id)}: ${p.change}`, () =>
                            decideProposal(p.id, "APPROVE"),
                          );
                        }}
                      >
                        Approve
                      </button>{" "}
                      <button
                        className="btn"
                        onClick={() => {
                          ask(`Reject #${String(p.id)}`, () =>
                            decideProposal(p.id, "REJECT"),
                          );
                        }}
                      >
                        Reject
                      </button>
                    </>
                  ) : p.status === "APPROVED" ? (
                    <button
                      className="btn"
                      onClick={() => {
                        ask(`Revoke #${String(p.id)}: ${p.change}`, () =>
                          decideProposal(p.id, "REVOKE"),
                        );
                      }}
                    >
                      Revoke
                    </button>
                  ) : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      <h3>Risk state</h3>
      {!d ? (
        <p className="muted">Loading…</p>
      ) : (
        <table className="tbl kv">
          <tbody>
            <tr>
              <td>Sizing</td>
              <td>
                {d.sizing.policy}:{" "}
                {(100 - d.sizing.cash_reserve_pct * 100).toFixed(0)}% of
                available capital buys lots,{" "}
                {(d.sizing.cash_reserve_pct * 100).toFixed(0)}% kept for the
                stop-loss; loss at the stop ≤{" "}
                {(d.sizing.max_trade_risk_pct * 100).toFixed(0)}% of capital
              </td>
            </tr>
            <tr>
              <td>PAPER capital</td>
              <td>{inr(d.capital.paper)}</td>
            </tr>
            <tr>
              <td>LIVE capital</td>
              <td>{d.capital.live}</td>
            </tr>
            {d.limits ? (
              <>
                <tr>
                  <td>Daily loss limit</td>
                  <td>
                    {inr(d.limits.daily)} (
                    {((d.limits.pcts["daily"] ?? 0) * 100).toFixed(0)}%) — stops
                    trading for the day
                  </td>
                </tr>
                <tr>
                  <td>Weekly / monthly</td>
                  <td>
                    {inr(d.limits.weekly)} / {inr(d.limits.monthly)}
                  </td>
                </tr>
                <tr>
                  <td>Max drawdown (hard halt)</td>
                  <td>
                    {(d.limits.max_drawdown_pct * 100).toFixed(0)}% from peak
                  </td>
                </tr>
              </>
            ) : null}
            <tr>
              <td>Kill switch</td>
              <td className={d.kill_switch ? "down" : ""}>
                {d.kill_switch ? "ON" : "off"}
              </td>
            </tr>
            <tr>
              <td>Active halts &amp; multipliers</td>
              <td className="muted">{d.halts}</td>
            </tr>
          </tbody>
        </table>
      )}

      <h3>Owner actions</h3>
      <div className="actions">
        <button
          className="btn"
          onClick={() => {
            ask("Clear the kill switch", () =>
              post("/api/owner", {
                action: "CLEAR_KILL_SWITCH",
                confirm: true,
              }),
            );
          }}
        >
          Clear kill switch
        </button>
        <span className="group">
          <select
            value={halt.kind}
            onChange={(e) => {
              setHalt({ ...halt, kind: e.target.value });
            }}
          >
            {HALTS.map((h) => (
              <option key={h}>{h}</option>
            ))}
          </select>
          <input
            placeholder="reason (logged)"
            value={halt.reason}
            onChange={(e) => {
              setHalt({ ...halt, reason: e.target.value });
            }}
          />
          <button
            className="btn"
            onClick={() => {
              ask(`Clear halt ${halt.kind}`, () =>
                post("/api/owner", {
                  action: "CLEAR_HALT",
                  ...halt,
                  confirm: true,
                }),
              );
            }}
          >
            Clear halt
          </button>
        </span>
        <span className="group">
          <input
            type="month"
            value={goal.month}
            onChange={(e) => {
              setGoal({ ...goal, month: e.target.value });
            }}
          />
          <input
            placeholder="target ₹"
            inputMode="numeric"
            value={goal.target}
            onChange={(e) => {
              setGoal({ ...goal, target: e.target.value });
            }}
          />
          <input
            placeholder="label"
            value={goal.label}
            onChange={(e) => {
              setGoal({ ...goal, label: e.target.value });
            }}
          />
          <button
            className="btn"
            onClick={() => {
              ask(`Set the ${goal.month} goal to ₹${goal.target}`, () =>
                post("/api/owner", {
                  action: "SET_GOAL",
                  month: goal.month,
                  target_rupees: Number(goal.target),
                  label: goal.label,
                  confirm: true,
                }),
              );
            }}
          >
            Set goal
          </button>
        </span>
      </div>
      {d?.goal ? (
        <p>
          Goal {d.goal.month}: {inr(d.goal.realised)} of {inr(d.goal.target)}{" "}
          (LIVE realised)
        </p>
      ) : null}

      <h3>Acknowledgements</h3>
      <table className="tbl kv">
        <tbody>
          {ACKS.map(([k, label]) => (
            <tr key={k}>
              <td>
                {k}
                <div className="muted">{label}</div>
              </td>
              <td>{ackVal(k)}</td>
              <td>
                {k === "AGENT_VETO_MODE" ? (
                  <>
                    <select
                      value={veto}
                      onChange={(e) => {
                        setVeto(e.target.value);
                      }}
                    >
                      {["SHADOW", "ACTIVE", "OFF"].map((v) => (
                        <option key={v}>{v}</option>
                      ))}
                    </select>
                    <button
                      className="btn"
                      onClick={() => {
                        ask(`Set ${k} to ${veto}`, () =>
                          post("/api/owner", {
                            action: "ACK",
                            key: k,
                            value: veto,
                            confirm: true,
                          }),
                        );
                      }}
                    >
                      Set
                    </button>
                  </>
                ) : (
                  <>
                    <button
                      className="btn"
                      onClick={() => {
                        ask(`Set ${k} to true`, () =>
                          post("/api/owner", {
                            action: "ACK",
                            key: k,
                            value: true,
                            confirm: true,
                          }),
                        );
                      }}
                    >
                      true
                    </button>
                    <button
                      className="btn"
                      onClick={() => {
                        ask(`Set ${k} to false`, () =>
                          post("/api/owner", {
                            action: "ACK",
                            key: k,
                            value: false,
                            confirm: true,
                          }),
                        );
                      }}
                    >
                      false
                    </button>
                  </>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>

      <h3>Telegram</h3>
      {d ? (
        <table className="tbl kv">
          <tbody>
            <tr>
              <td>Bot</td>
              <td className={d.telegram.running ? "up" : "down"}>
                {d.telegram.running
                  ? "polling"
                  : "TELEGRAM_DOWN — check the bot token and owner ids in /etc/galadriel/env"}
              </td>
            </tr>
            <tr>
              <td>Outbox backlog</td>
              <td>
                {d.telegram.backlog} · last sent{" "}
                {d.telegram.last_sent?.slice(0, 19).replace("T", " ") ?? "—"}
              </td>
            </tr>
            <tr>
              <td>Notify paper trades / stop moves</td>
              <td>
                {String(d.telegram.notify_paper)} /{" "}
                {String(d.telegram.notify_stop_moves)} (config)
              </td>
            </tr>
            {d.telegram.failures.map((f) => (
              <tr key={f.id}>
                <td>
                  Failure #{f.id} {f.category}
                </td>
                <td>
                  {f.attempts} attempts: {f.error}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
      <button
        className="btn"
        onClick={() => {
          void post("/api/telegram/test", {}).then((m) => {
            setNote(m);
            load();
          });
        }}
      >
        Send test message
      </button>

      <h3>Recent commands</h3>
      <table className="tbl">
        <thead>
          <tr>
            <th>#</th>
            <th>Time</th>
            <th>Command</th>
            <th>From</th>
            <th>Details</th>
            <th>Engine result</th>
          </tr>
        </thead>
        <tbody>
          {(d?.commands ?? []).map((c) => (
            <tr key={c.id}>
              <td>{c.id}</td>
              <td>{c.ts.slice(0, 19).replace("T", " ")}</td>
              <td>{c.command}</td>
              <td>{c.source}</td>
              <td>{JSON.stringify(c.payload)}</td>
              <td>{c.consumed ? (c.result ?? "done") : "waiting for START"}</td>
            </tr>
          ))}
        </tbody>
      </table>

      <h3>
        Configuration{" "}
        <span className="muted">
          hash {d?.config.hash.slice(0, 12) ?? "—"} · read-only, changed in
          config and deployed outside market hours
        </span>
      </h3>
      <input
        className="search"
        placeholder="filter keys"
        value={q}
        onChange={(e) => {
          setQ(e.target.value.toUpperCase());
        }}
      />
      {Object.entries(d?.config.groups ?? {}).map(([g, items]) => {
        const shown = items.filter((i) => !q || i.key.includes(q));
        return shown.length ? (
          <details key={g} open={Boolean(q)}>
            <summary>
              {g} ({shown.length})
            </summary>
            <table className="tbl kv">
              <tbody>
                {shown.map((i) => (
                  <tr key={i.key}>
                    <td>{i.key}</td>
                    <td>
                      {typeof i.value === "object" && i.value !== null
                        ? JSON.stringify(i.value)
                        : num(i.value)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </details>
        ) : null;
      })}
    </div>
  );
}
