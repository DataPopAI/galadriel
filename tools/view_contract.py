"""View contract check: every nested field the agents / MRTIE / selection read, looked up in a real live view.

    python -m tools.view_contract [/var/lib/galadriel/live_view.json]

Prints, per consumer, each path with its type and a sample, and lists MISSING paths (absent key) and EMPTY paths
(present but None / empty) — the places where information is silently lost between the live view and the agents.
Exit code 1 when a path marked required is missing. Read-only.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

# (consumer, path, required) — "[]" walks into the first element of a list
PATHS: list[tuple[str, str, bool]] = [
    ("all", "bars[].t", True), ("all", "bars[].o", True), ("all", "bars[].c", True), ("all", "bars[].v", True),
    ("all", "bars[].delta", False), ("all", "bars[].forming", True),
    ("mrtie/orderbook", "orderbook.last_price", True), ("mrtie/orderbook", "orderbook.atr_1m", False),
    ("mrtie/orderbook", "orderbook.cvd.session", False), ("mrtie/orderbook", "orderbook.cvd.slope", False),
    ("mrtie/orderbook", "orderbook.cvd.quality", False), ("mrtie/orderbook", "orderbook.imbalance.flow_FI_60s", False),
    ("mrtie/orderbook", "orderbook.imbalance.I5", False), ("mrtie/orderbook", "orderbook.imbalance.ofi_window", False),
    ("mrtie/orderbook", "orderbook.absorption", False), ("mrtie/orderbook", "orderbook.absorption[].side", False),
    ("mrtie/orderbook", "orderbook.absorption[].ts", False),
    ("mrtie/options", "options.rows[].strike", True), ("mrtie/options", "options.rows[].type", True),
    ("mrtie/options", "options.rows[].oi_change", False), ("mrtie/options", "options.rows[].ltp_ch", False),
    ("mrtie/options", "options.desk.atm_strike", True), ("mrtie/options", "options.desk.iv_atm", False),
    ("mrtie/options", "options.desk.writers.nwb", False), ("mrtie/options", "options.desk.pcr_change", False),
    ("mrtie/options", "fut_buildup.15m.class", False), ("mrtie/options", "fut_buildup.15m.significant", False),
    ("mrtie/indicators", "ind_live.vwap.value", True), ("mrtie/indicators", "ind_live.vwap.band_state", False),
    ("mrtie/indicators", "ind_live.vwap.slope", False), ("risk", "ind_live.auction.profile_shape", False),
    ("risk", "vol_gate.effective_ivp", False), ("risk", "vol_gate.vrp_pctile", False),
    ("plans", "strategies", True), ("plans", "key_levels", False), ("plans", "trade_levels", False),
    ("plans", "sr_zones", False), ("plans", "quotes", False), ("plans", "opt_depth", False),
    ("direction", "previous", False), ("direction", "indicators", False),
]  # fmt: skip


def get(d: Any, path: str) -> tuple[bool, Any]:
    cur = d
    for part in path.split("."):
        lst = part.endswith("[]")
        key = part[:-2] if lst else part
        if not isinstance(cur, dict) or key not in cur:
            return False, None
        cur = cur[key]
        if lst:
            if not isinstance(cur, list) or not cur:
                return True, None
            cur = next((x for x in cur if isinstance(x, dict)), cur[0])
    return True, cur


def main() -> int:
    p = Path(sys.argv[1] if len(sys.argv) > 1 else "/var/lib/galadriel/live_view.json")
    view = json.loads(p.read_text())
    missing = empty = 0
    bad_required = False
    print(f"view {p} ts={view.get('live', {}).get('ts') if isinstance(view.get('live'), dict) else None}")
    for who, path, req in PATHS:
        ok, v = get(view, path)
        if not ok:
            missing += 1
            bad_required |= req
            state = "MISSING"
        elif v in (None, [], {}, ""):
            empty += 1
            state = "EMPTY"
        else:
            state = "ok"
        sample = json.dumps(v, default=str)[:60] if ok else ""
        print(f"{state:8} {'REQ' if req else '   '} {who:18} {path:40} {sample}")
    print(f"missing {missing}, empty {empty}, of {len(PATHS)} paths")
    return 1 if bad_required else 0


if __name__ == "__main__":
    sys.exit(main())
