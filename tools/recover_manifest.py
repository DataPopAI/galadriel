"""Rebuild a session's manifest.json when the recorder could not write it (hung close, kill, crash).

    uv run python tools/recover_manifest.py /var/lib/galadriel/recordings/2026-12-02

Reads every ``*.galrec`` stream: the session META (last META record of the tbt stream), record counts and
bytes, and the GAP_START/GAP_END markers. The manifest says ``"recovered": true`` with the reason, so
nothing downstream mistakes it for a clean close. Refuses to overwrite an existing manifest.
"""

from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.plumbing.recorder import Kind, read_stream

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def rebuild(session: Path, reason: str) -> dict[str, Any]:
    out = session / "manifest.json"
    if out.exists():
        raise SystemExit(f"{out} exists; not overwriting")
    meta: dict[str, Any] = {}
    streams: dict[str, dict[str, int]] = {}
    gaps: dict[str, list[dict[str, Any]]] = {}
    last_ns = 0
    for p in sorted(session.glob("*.galrec")):
        name = p.stem
        n = raw = 0
        for r in read_stream(p):
            n += 1
            raw += len(r.payload)
            last_ns = max(last_ns, r.local_ns)
            if r.kind == Kind.META and name == "tbt":
                body = r.json()
                if "event" not in body:
                    meta = body
            elif r.kind in (Kind.GAP_START, Kind.GAP_END):
                ts = dt.datetime.fromtimestamp(r.local_ns / 1e9, IST).isoformat()
                gaps.setdefault(name, []).append({"ts": ts, "start": r.kind == Kind.GAP_START, **r.json()})
        streams[name] = {"records": n, "bytes_raw": raw, "bytes_disk": p.stat().st_size}
    manifest = {
        **meta,
        "ended_ist": dt.datetime.fromtimestamp(last_ns / 1e9, IST).isoformat() if last_ns else None,
        "streams": streams,
        "gaps": gaps,
        "recovered": True,
        "recovered_reason": reason,
        "recovered_at": dt.datetime.now(IST).isoformat(timespec="seconds"),
    }
    out.write_text(json.dumps(manifest, indent=2, default=str))
    return manifest


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    m = rebuild(Path(sys.argv[1]), sys.argv[2] if len(sys.argv) > 2 else "recorder did not close cleanly")
    print(json.dumps({"streams": m["streams"], "gaps": {k: len(v) for k, v in m["gaps"].items()}}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
