"""Print what a replayed / live view holds for the coordinated system (read-only).

    python -m tools.view_summary <view.json>

The SIM tracker's trades on the shared position rules, the 3 + 3 confluence zones, the futures buildup and the
signal outcomes, so a replay of a recorded day can be checked in one screen.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def main() -> int:
    v = json.loads(Path(sys.argv[1]).read_text())
    print("summary:", json.dumps(v.get("signals_summary"), default=str)[:400])
    for o in v.get("signals") or []:
        if o.get("kind") != "SIGNAL":
            continue
        print(f"{str(o.get('ts'))[11:16]} {o.get('strategy')} {o.get('side')} {o.get('strike')} x{o.get('lots')} "
              f"@{o.get('entry_premium')} -> {o.get('status')} {str(o.get('exit_ts'))[11:16]} "
              f"net {o.get('pnl_net')} stop_fut {(o.get('mgmt') or {}).get('stop_fut')}")  # fmt: skip
    for z in v.get("sr_zones") or []:
        c = z.get("confirmation") or {}
        print(f"{z.get('label')} {z.get('price')} {z.get('strength')} score {z.get('score')} {c.get('state')} "
              f"{'; '.join(z.get('sources') or [])[:90]}")  # fmt: skip
    print("fut_buildup:", json.dumps(v.get("fut_buildup"), default=str)[:300])
    return 0


if __name__ == "__main__":
    sys.exit(main())
