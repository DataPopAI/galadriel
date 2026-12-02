"""Diagnose TBT sequence steps in a recording (Orderbook assumption A1).

    uv run python tools/tbt_diag.py /var/lib/galadriel/recordings/2026-12-02

Prints, per step size, how frames around the step look: the inter-frame gap, whether the frame or its
predecessor was a snapshot, which top-level fields the message carried, and whether a feed without depth
(skipped by ``decode_depth``) carried a sequence number — the evidence needed to tell a lost packet from a
sequence counter that also counts frames the decoder ignores.
"""

from __future__ import annotations

import collections
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.plumbing.recorder import Kind, read_stream
from engine.plumbing.tbt_decode import pm  # the SDK protobuf, via plumbing (GAL003)


def main() -> int:
    session = Path(sys.argv[1])
    prev_seq: dict[str, int] = {}
    prev_ns: dict[str, int] = {}
    steps: collections.Counter[int] = collections.Counter()
    gap_ms: dict[int, list[float]] = collections.defaultdict(list)
    shapes: collections.Counter[str] = collections.Counter()
    nodepth_seq = 0
    kinds: collections.Counter[str] = collections.Counter()
    samples: list[dict[str, object]] = []
    last_gap_marker = None
    complete: collections.Counter[str] = collections.Counter()  # frames whose every level carries price, qty and nord
    for rec in read_stream(session / "tbt.galrec"):
        kinds[rec.kind.name] += 1
        if rec.kind in (Kind.GAP_START, Kind.GAP_END, Kind.META):
            last_gap_marker = (rec.kind.name, rec.local_ns)
            continue
        if rec.kind is not Kind.RAW:
            continue
        m = pm.SocketMessage()
        m.ParseFromString(rec.payload)
        top = ",".join(sorted(f.name for f, _ in m.ListFields() if f.name != "feeds"))
        for tk, f in m.feeds.items():
            fields = ",".join(sorted(x.name for x, _ in f.ListFields()))
            shapes[f"top[{top}] feed[{fields}]"] += 1
            seq = int(f.sequence_no) if f.sequence_no else None
            if f.HasField("depth"):
                rows = list(f.depth.bids) + list(f.depth.asks)
                full = all(r.HasField("price") and r.HasField("qty") and r.HasField("nord") for r in rows)
                complete[f"{len(rows)}_levels_{'all_fields' if full else 'partial'}"] += 1
            if not f.HasField("depth") and seq is not None:
                nodepth_seq += 1
            if seq is None:
                continue
            p = prev_seq.get(tk)
            if p is not None:
                st = seq - p
                key = max(min(st, 5), -1)
                steps[key] += 1
                dt_ms = (rec.local_ns - prev_ns[tk]) / 1e6
                gap_ms[key].append(dt_ms)
                if st != 1 and len(samples) < 25:
                    samples.append(
                        {
                            "step": st,
                            "seq": seq,
                            "dt_ms": round(dt_ms, 1),
                            "snapshot": bool(f.snapshot or m.snapshot),
                            "has_depth": f.HasField("depth"),
                            "levels": (len(f.depth.bids) + len(f.depth.asks)) if f.HasField("depth") else 0,
                            "after_marker": last_gap_marker,
                        }
                    )
            prev_seq[tk], prev_ns[tk] = seq, rec.local_ns

    def q(xs: list[float]) -> list[float] | None:
        if not xs:
            return None
        s = sorted(xs)
        return [round(s[int(f * (len(s) - 1))], 1) for f in (0.1, 0.5, 0.9, 0.99)]

    print(
        json.dumps(
            {
                "record_kinds": dict(kinds),
                "steps": {str(k): v for k, v in sorted(steps.items())},
                "inter_frame_ms_p10_p50_p90_p99_by_step": {str(k): q(v) for k, v in sorted(gap_ms.items())},
                "feeds_without_depth_carrying_seq": nodepth_seq,
                "frame_completeness": dict(complete.most_common(8)),
                "message_shapes": dict(shapes.most_common(12)),
                "samples": samples,
            },
            indent=1,
            default=str,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
