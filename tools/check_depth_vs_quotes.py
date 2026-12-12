"""Compare, in saved live views, each option's own depth book (opt_depth) with the data-socket quote and the chain row
of the SAME symbol (trade-price audit 2026-12-13). A large, systematic gap means the depth book is not that symbol's.

    python -m tools.check_depth_vs_quotes <view.json> [<view.json> ...]
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def main() -> int:
    for f in sys.argv[1:]:
        v = json.loads(Path(f).read_text())
        rows = {str(r.get("symbol")): r for r in (v.get("options") or {}).get("rows") or []}
        q = v.get("quotes") or {}
        print(f, "data_ts", (v.get("live") or {}).get("data_ts"))
        for sym, dp in sorted((v.get("opt_depth") or {}).items()):
            qq, rr = q.get(sym) or {}, rows.get(sym) or {}
            print(
                f"  {sym:28s} depth b/a {dp.get('bid')}/{dp.get('ask')} age {dp.get('age_sec')} valid {dp.get('valid')}"
                f" | quote b/a/ltp {qq.get('bid')}/{qq.get('ask')}/{qq.get('ltp')} | chain b/a/ltp "
                f"{rr.get('bid')}/{rr.get('ask')}/{rr.get('ltp')} exp {rr.get('expiry')}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
