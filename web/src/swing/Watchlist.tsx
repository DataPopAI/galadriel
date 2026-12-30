import { useState } from "react";
import { fmt, useSwingPoll, type WatchStock } from "./useSwing";

/** The swing watchlist (owner 2026-12-21 13:55): one row per stock with only its liquidity meter (High / Medium /
 *  Low, graded daily after the session from futures turnover, spread and top-5 depth); hover for the reason.
 *  "NIFTY (intraday)" opens the previous intraday view. Clicking a row loads its chart, options and order book. */
/** The S / R letter: the stock's own, else (boxed, a trap at a level today) the letter of that level. */
function letterOf(s: WatchStock): string {
  return s.sr?.flag ?? s.trap_marks?.at(-1)?.letter ?? "";
}

/** Today's shortlist order (owner 2026-12-30): ready, wait, faded, given up, not listed. */
function tickRank(t: string | null | undefined): number {
  return t === "green"
    ? 4
    : t === "amber"
      ? 3
      : t === "red"
        ? 2
        : t === "gray"
          ? 1
          : 0;
}

export function Watchlist({
  selected,
  onSelect,
}: {
  selected: string;
  onSelect: (name: string) => void;
}): React.JSX.Element {
  const [body, err] = useSwingPoll<{ stocks: WatchStock[] }>(
    "/api/swing/watchlist",
    10_000, // the S / R letters follow the price (owner 2026-12-28)
  );
  const [q, setQ] = useState("");
  // owner 2026-12-28: the liquidity header sorts — High → Low, then Low → High, then the list's own order
  // owner 2026-12-30: the Selected header sorts the shortlisted (✓) stocks first, best score first
  const [sort, setSort] = useState<"none" | "desc" | "asc" | "sel">("none");
  const all = body?.stocks ?? [];
  const f = q.trim().toUpperCase();
  const found = f ? all.filter((s) => s.name.includes(f)) : all;
  const rank = (s: WatchStock): number =>
    s.liquidity === "HIGH"
      ? 3
      : s.liquidity === "MEDIUM"
        ? 2
        : s.liquidity === "LOW"
          ? 1
          : 0;
  const shown =
    sort === "none"
      ? found
      : sort === "sel"
        ? [...found].sort(
            (a, b) =>
              tickRank(b.pick?.tick) - tickRank(a.pick?.tick) ||
              (b.pick?.score ?? -1) - (a.pick?.score ?? -1),
          )
        : [...found].sort((a, b) =>
            sort === "desc" ? rank(b) - rank(a) : rank(a) - rank(b),
          );
  // owner 2026-12-23: Tier A streams the 50-level TBT order book (Prime's 15 slots); Tier B has everything else
  const groups: readonly [string, string, readonly WatchStock[]][] = [
    [
      "TBT order book",
      "50-level depth, order flow and the full S/R confirmation",
      shown.filter((s) => (s.tier ?? "A") === "A"),
    ],
    [
      "Other F&O",
      "no TBT depth (Prime allows 15): order flow from the data socket; levels, options and picks the same",
      shown.filter((s) => s.tier === "B"),
    ],
  ];
  return (
    <div className="watchlist">
      <div className="wl-head">
        <span>Watchlist</span>
        <button
          type="button"
          className={`wl-sort${sort === "sel" ? " on" : ""}`}
          title={
            sort === "sel"
              ? "Green ✓ ready, amber ✓ wait, red ✓ momentum faded, gray ✓ opening move given up (click: the list's own order)"
              : "Sort today's shortlist to the top: green ✓ ready, amber ✓ wait, red ✓ momentum faded, gray ✓ opening move given up"
          }
          onClick={() => {
            setSort((v) => (v === "sel" ? "none" : "sel"));
          }}
        >
          selected <span aria-hidden="true">{sort === "sel" ? "▼" : "⇅"}</span>
        </button>
        <button
          type="button"
          className={`wl-sort${sort === "desc" || sort === "asc" ? " on" : ""}`}
          title={
            sort === "desc"
              ? "Sorted High → Low liquidity (click: Low → High)"
              : sort === "asc"
                ? "Sorted Low → High liquidity (click: the list's own order)"
                : "Sort by liquidity, High → Low"
          }
          onClick={() => {
            setSort((v) =>
              v === "desc" ? "asc" : v === "asc" ? "none" : "desc",
            );
          }}
        >
          liquidity{" "}
          <span aria-hidden="true">
            {sort === "desc" ? "▼" : sort === "asc" ? "▲" : "⇅"}
          </span>
        </button>
      </div>
      <button
        type="button"
        className={`wl-row nifty${selected === "NIFTY" ? " sel" : ""}`}
        onClick={() => {
          onSelect("NIFTY");
        }}
      >
        <span className="wl-name">NIFTY (intraday)</span>
        <span className="muted">index view</span>
      </button>
      {err ? <div className="wl-err">watchlist: {err}</div> : null}
      {body === null && !err ? (
        <div className="muted wl-err">loading…</div>
      ) : null}
      <input
        className="wl-search"
        type="search"
        placeholder={`search ${String(all.length)} stocks`}
        value={q}
        onChange={(e) => {
          setQ(e.target.value);
        }}
      />
      {groups.map(([title, why, list]) =>
        list.length ? (
          <div key={title} className="wl-group">
            <div className="wl-ghead" title={why}>
              {title} <span className="muted">({list.length})</span>
            </div>
            {list.map((s) => {
              const g = s.liquidity;
              const lvl =
                g === "HIGH" ? 3 : g === "MEDIUM" ? 2 : g === "LOW" ? 1 : 0;
              return (
                <button
                  type="button"
                  key={s.name}
                  className={`wl-row${selected === s.name ? " sel" : ""}`}
                  onClick={() => {
                    onSelect(s.name);
                  }}
                  title={
                    g
                      ? `Liquidity ${g} (${s.liquidity_date ?? ""}): ${s.liquidity_why ?? ""}`
                      : "Liquidity not graded yet: the first grade is written after the session's store"
                  }
                >
                  {/* owner 2026-12-28: S (green) / R (bold) — the side of its S/R the price last touched, crossed
                      or came near; it changes only when the opposite side is met */}
                  <span
                    className={`wl-sr ${letterOf(s) === "S" ? "s" : letterOf(s) === "R" ? "r" : ""}${s.trap_marks?.length ? " boxed" : ""}`}
                    title={
                      (s.sr
                        ? `${s.sr.flag === "S" ? "Support" : "Resistance"} ${fmt(s.sr.level)} met (${s.sr.how}) at ${fmt(s.sr.price)}, ${new Date(s.sr.ts * 1000).toLocaleTimeString("en-GB", { timeZone: "Asia/Kolkata", hour12: false })} IST; held since ${new Date(s.sr.since * 1000).toLocaleString("en-GB", { timeZone: "Asia/Kolkata", hour12: false })} IST`
                        : "No support or resistance met yet") +
                      (s.trap_marks?.length
                        ? ` — BOXED: trap at a level today: ${s.trap_marks
                            .map(
                              (m) =>
                                `${m.kind === "BUYER" ? "buyer" : "seller"} trap at ${m.letter === "S" ? "support" : "resistance"} ${fmt(m.level)} (${m.t.slice(11, 16)}${m.pattern ? `, ${m.pattern}` : ""})`,
                            )
                            .join("; ")}`
                        : "")
                    }
                  >
                    {letterOf(s)}
                  </span>
                  {/* owner 2026-12-30: ✓ = on today's day-trade shortlist (engine/opt/shortlist.py) */}
                  <span
                    className={`wl-pick ${s.pick?.tick ?? ""}`}
                    title={
                      s.pick
                        ? s.pick.why
                        : "No shortlist reading yet (live quotes and levels needed)"
                    }
                  >
                    {s.pick?.tick ? "✓" : ""}
                  </span>
                  <span className="wl-name">{s.name}</span>
                  {/* owner 2026-12-28: CE (green) / PE (red) — the side whose option premiums hold up today; the
                      side decaying more is the weak one */}
                  <span
                    className={`wl-bias ${s.bias?.strong === "CE" ? "ce" : s.bias?.strong === "PE" ? "pe" : ""}`}
                    title={
                      s.bias
                        ? `Premiums today vs yesterday's close, ${s.bias.expiry} expiry, 5 strikes either side of the money: calls ${s.bias.ce_pct > 0 ? "+" : ""}${fmt(s.bias.ce_pct, 1)} %, puts ${s.bias.pe_pct > 0 ? "+" : ""}${fmt(s.bias.pe_pct, 1)} % — ${s.bias.strong === "CE" ? "puts decaying more: call side strong" : s.bias.strong === "PE" ? "calls decaying more: put side strong" : "within 5 points: balanced"}${s.bias.ts ? ` (chain ${s.bias.ts.slice(11, 19)} IST)` : ""}. For a buyer: ${s.bias.strong === "CE" ? "consider buying a call" : s.bias.strong === "PE" ? "consider buying a put" : "no side"} (Galadriel only buys options)`
                        : "No live option chain yet"
                    }
                  >
                    {s.bias?.strong ?? ""}
                  </span>
                  {s.change_pct !== null ? (
                    <span
                      className={`wl-chg ${s.change_pct >= 0 ? "up" : "down"}`}
                    >
                      {s.change_pct >= 0 ? "+" : ""}
                      {fmt(s.change_pct)}%
                    </span>
                  ) : null}
                  <span
                    className={`liq-meter l${String(lvl)}`}
                    aria-label={`liquidity ${g ?? "unknown"}`}
                  >
                    <i />
                    <i />
                    <i />
                    <b>
                      {g ? `${g.slice(0, 1)}${g.slice(1).toLowerCase()}` : "—"}
                    </b>
                  </span>
                </button>
              );
            })}
          </div>
        ) : null,
      )}
    </div>
  );
}
