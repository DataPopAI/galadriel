"""Print selected dotted paths of a saved live view (read-only diagnostics).

    python -m tools.view_peek <view.json> options.vix options.desk.gamma bars.0 quotes~VIX
``a.b.0`` indexes lists; ``quotes~VIX`` prints every key of ``quotes`` containing VIX.
Values are truncated to 600 chars.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any


def get(v: Any, path: str) -> Any:
    if "~" in path:
        base, sub = path.split("~", 1)
        d = get(v, base) if base else v
        return {k: x for k, x in (d or {}).items() if sub in k} if isinstance(d, dict) else None
    for part in path.split("."):
        if isinstance(v, list):
            v = v[int(part)] if part.lstrip("-").isdigit() and len(v) > abs(int(part)) else None
        elif isinstance(v, dict):
            v = v.get(part)
        else:
            return None
    return v


def main() -> int:
    v = json.loads(Path(sys.argv[1]).read_text())
    for p in sys.argv[2:]:
        x = get(v, p)
        print(p, "=", json.dumps(x, default=str)[:600], f"(len {len(x)})" if isinstance(x, (list, dict)) else "")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
