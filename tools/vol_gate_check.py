"""Read-only: the IVP / VRP history the live gates will use for a session, and a sample reading.

uv run python tools/vol_gate_check.py [YYYY-MM-DD] [IV_ATM_PCT] [VIX]
"""

from __future__ import annotations

import datetime as dt
import os
import statistics
import sys

import psycopg

from engine.opt.vol_history import VolGate, load_vol_history


def main(day: dt.date, iv: float | None, vix: float | None) -> None:
    with psycopg.connect(os.environ["ENGINE_DSN"]) as conn:
        h = load_vol_history(conn, day)
    for k, v in h.items():
        if v:
            print(f"{k}: {len(v)} sessions, min {min(v):.2f} median {statistics.median(v):.2f} max {max(v):.2f}")
        else:
            print(f"{k}: none")
    if iv is not None:
        print("reading:", VolGate(h).read(iv, vix, []))


if __name__ == "__main__":
    a = sys.argv[1:]
    main(dt.date.fromisoformat(a[0]) if a else dt.date.today(), float(a[1]) if len(a) > 1 else None,
         float(a[2]) if len(a) > 2 else None)  # fmt: skip
