"""Decode TBT depth frames into plain updates (plumbing: the only place the SDK's protobuf is read).

The Orderbook Desk consumes :class:`DepthUpdate` and never imports the broker SDK (spec-lint GAL003).
"""

from __future__ import annotations

from dataclasses import dataclass

from fyers_apiv3.FyersWebsocket import msg_pb2 as pm

from engine.plumbing.feeds import to_ns

__all__ = ["DepthUpdate", "LevelUpdate", "decode_depth", "pm"]


@dataclass(frozen=True, slots=True)
class LevelUpdate:
    side: str  # "BID" | "ASK"
    num: int
    price_paise: int | None  # None: field absent in this diff (unchanged)
    qty: int | None
    nord: int | None


@dataclass(frozen=True, slots=True)
class DepthUpdate:
    ticker: str
    snapshot: bool
    seq: int | None
    exch_ns: int
    tbq: int | None
    tsq: int | None
    levels: tuple[LevelUpdate, ...]


def decode_depth(raw: bytes) -> tuple[bool, list[DepthUpdate]]:
    """Decode one TBT frame into per-ticker updates. Returns ``(error, updates)``."""
    msg = pm.SocketMessage()
    msg.ParseFromString(raw)
    if msg.error:
        return True, []
    out = []
    for _, f in msg.feeds.items():
        if not f.HasField("depth"):
            continue
        lv: list[LevelUpdate] = []
        for side, rows in (("ASK", f.depth.asks), ("BID", f.depth.bids)):
            for i, r in enumerate(rows):
                lv.append(
                    LevelUpdate(
                        side,
                        r.num.value if r.HasField("num") else i,
                        r.price.value if r.HasField("price") else None,
                        r.qty.value if r.HasField("qty") else None,
                        r.nord.value if r.HasField("nord") else None,
                    )
                )
        out.append(
            DepthUpdate(
                f.ticker,
                bool(f.snapshot or msg.snapshot),
                int(f.sequence_no) if f.sequence_no else None,
                to_ns(f.feed_time.value) if f.HasField("feed_time") else 0,
                f.depth.tbq.value if f.depth.HasField("tbq") else None,
                f.depth.tsq.value if f.depth.HasField("tsq") else None,
                tuple(lv),
            )
        )
    return False, out
