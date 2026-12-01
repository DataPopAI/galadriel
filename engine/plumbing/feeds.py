"""Feed clients: TBT 50-level depth, data socket and order socket (BUILD_PLAN 4.3).

**TBT depth** is consumed with our own websocket client rather than the SDK's ``FyersTbtSocket``:
the SDK merges diffs into a book that cannot tell an unchanged level from a zero quantity, retries
only a handful of times, and exposes no raw bytes. Here every binary frame is handed to the recorder
**exactly as received**, then decoded with the SDK's own protobuf schema for exchange time, the
snapshot flag and server errors. The book itself is rebuilt in Phase 6 from these same frames.

The **data** and **order** sockets use the SDK classes (their binary protocol is the SDK's to own);
each decoded message is recorded as JSON with its exchange time where it carries one.
"""

from __future__ import annotations

import contextlib
import json
import logging
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

import websocket
from fyers_apiv3.FyersWebsocket import data_ws, order_ws, tbt_ws
from fyers_apiv3.FyersWebsocket import msg_pb2 as protomsg

__all__ = ["DataFeed", "FeedStats", "OrderFeed", "TbtFeed", "TbtFrame", "decode_tbt", "to_ns"]

log = logging.getLogger("galadriel.feeds")
PING_SEC = 10.0


def to_ns(t: float | int | None) -> int:
    """Exchange timestamps arrive in seconds, milliseconds or microseconds; normalise to ns by magnitude.

    Integer arithmetic for integer inputs, so a millisecond stamp converts exactly.
    """
    if not t:
        return 0
    if isinstance(t, float) and not t.is_integer():
        v = t
        scale = 1 if v > 1e17 else 1_000 if v > 1e14 else 1_000_000 if v > 1e11 else 1_000_000_000
        return round(v * scale)
    i = int(t)
    if i > 10**17:
        return i
    if i > 10**14:
        return i * 1_000
    if i > 10**11:
        return i * 1_000_000
    return i * 1_000_000_000


@dataclass
class FeedStats:
    connected: bool = False
    messages: int = 0
    last_msg_mono: float | None = None
    last_exch_ns: int = 0
    connects: int = 0
    disconnects: int = 0
    errors: list[str] = field(default_factory=list)

    def seen(self, exch_ns: int) -> None:
        self.messages += 1
        self.last_msg_mono = time.monotonic()
        if exch_ns:
            self.last_exch_ns = exch_ns


@dataclass(frozen=True)
class TbtFrame:
    snapshot: bool
    error: str | None
    tickers: tuple[str, ...]
    exch_ns: int  # latest feed_time across the frame's feeds


def decode_tbt(raw: bytes) -> TbtFrame:
    msg = protomsg.SocketMessage()
    msg.ParseFromString(raw)
    if msg.error:
        return TbtFrame(False, msg.msg or "error", (), 0)
    tickers = []
    exch = 0
    for _, feed in msg.feeds.items():
        tickers.append(feed.ticker)
        if feed.HasField("feed_time"):
            exch = max(exch, to_ns(feed.feed_time.value))
    return TbtFrame(bool(msg.snapshot), None, tuple(tickers), exch)


RawSink = Callable[[int, int, bytes], None]  # (local_ns, exch_ns, raw)
EventSink = Callable[[str, str], None]  # (event, detail)


class TbtFeed:
    """TBT 50-level depth. ``resync_pending`` holds each ticker until a snapshot arrives after (re)connect."""

    def __init__(
        self,
        socket_token: str,
        tickers: Iterable[str],
        on_raw: RawSink,
        on_event: EventSink,
        channel: str = "1",
        url_resolver: Callable[[str], str] = tbt_ws.getUrl,
    ) -> None:
        self._token = socket_token
        self.tickers = tuple(tickers)
        self._on_raw = on_raw
        self._on_event = on_event
        self._channel = channel
        self._url_resolver = url_resolver
        self.stats = FeedStats()
        self.resync_pending: set[str] = set(self.tickers)
        self._ws: websocket.WebSocketApp | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    # -- lifecycle -----------------------------------------------------------------------------

    def start(self) -> None:
        self._stop.clear()
        url = self._url_resolver(self._token)
        self._ws = websocket.WebSocketApp(
            url,
            header={"authorization": self._token},
            on_open=self._on_open,
            on_message=self._on_message,
            on_error=self._on_error,
            on_close=self._on_close,
        )
        self._thread = threading.Thread(target=self._ws.run_forever, name="tbt-ws", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._ws is not None:
            self._ws.close()

    def restart(self) -> None:
        self.stop()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self.resync_pending = set(self.tickers)
        self.start()

    # -- websocket callbacks -----------------------------------------------------------------------

    def _on_open(self, ws: websocket.WebSocketApp) -> None:
        self.stats.connected = True
        self.stats.connects += 1
        self.resync_pending = set(self.tickers)
        ws.send(
            json.dumps(
                {
                    "type": 1,
                    "data": {"subs": 1, "symbols": list(self.tickers), "mode": "depth", "channel": self._channel},
                }
            )
        )
        ws.send(json.dumps({"type": 2, "data": {"resumeChannels": [self._channel], "pauseChannels": []}}))
        threading.Thread(target=self._ping, args=(ws,), name="tbt-ping", daemon=True).start()
        self._on_event("CONNECTED", f"tbt {len(self.tickers)} tickers")

    def _ping(self, ws: websocket.WebSocketApp) -> None:
        while not self._stop.is_set() and ws.sock is not None and ws.sock.connected:
            try:
                ws.send("ping")
            except Exception as exc:  # a dead socket ends the ping loop; on_close handles the rest
                log.debug("tbt ping failed: %r", exc)
                return
            self._stop.wait(PING_SEC)

    def _on_message(self, ws: websocket.WebSocketApp, message: bytes | str) -> None:
        local_ns = time.time_ns()
        if isinstance(message, str):
            if message != "pong":
                self._on_event("TEXT", message[:200])
            return
        try:
            frame = decode_tbt(message)
        except Exception as exc:  # undecodable: still recorded raw, flagged
            self._on_raw(local_ns, 0, message)
            self._on_event("DECODE_ERROR", repr(exc))
            return
        self._on_raw(local_ns, frame.exch_ns, message)
        self.stats.seen(frame.exch_ns)
        if frame.error:
            self.stats.errors.append(frame.error)
            self._on_event("SERVER_ERROR", frame.error)
        elif frame.snapshot:
            self.resync_pending -= set(frame.tickers)

    def _on_error(self, ws: websocket.WebSocketApp, err: object) -> None:
        self.stats.errors.append(repr(err))
        self._on_event("ERROR", repr(err)[:200])

    def _on_close(self, ws: websocket.WebSocketApp, code: object, reason: object) -> None:
        self.stats.connected = False
        self.stats.disconnects += 1
        self._on_event("CLOSED", f"{code} {reason}")


JsonSink = Callable[[int, int, Any], None]  # (local_ns, exch_ns, message)


def _exch_ns(msg: Any) -> int:
    if isinstance(msg, dict):
        for key in ("exch_feed_time", "last_traded_time", "feed_time", "timestamp"):
            if msg.get(key):
                return to_ns(msg[key])
    return 0


class DataFeed:
    """Data socket (SymbolUpdate): futures, spot index, VIX, option quotes."""

    def __init__(
        self, socket_token: str, symbols: Iterable[str], on_json: JsonSink, on_event: EventSink, log_dir: str
    ) -> None:
        self.symbols = list(symbols)
        self._on_json = on_json
        self._on_event = on_event
        self.stats = FeedStats()
        self._sock = data_ws.FyersDataSocket(
            access_token=socket_token,
            log_path=log_dir,
            litemode=False,
            write_to_file=False,
            reconnect=True,
            reconnect_retry=50,
            on_connect=self._on_connect,
            on_close=self._on_close,
            on_error=self._on_error,
            on_message=self._on_message,
        )

    def start(self) -> None:
        self._sock.connect()

    def stop(self) -> None:
        self._sock.close_connection()

    def _on_connect(self) -> None:
        self.stats.connected = True
        self.stats.connects += 1
        self._sock.subscribe(symbols=self.symbols, data_type="SymbolUpdate")
        self._on_event("CONNECTED", f"data {len(self.symbols)} symbols")

    def _on_message(self, msg: Any) -> None:
        local_ns = time.time_ns()
        exch = _exch_ns(msg)
        self._on_json(local_ns, exch, msg)
        self.stats.seen(exch)

    def _on_error(self, msg: Any) -> None:
        self.stats.errors.append(str(msg)[:200])
        self._on_event("ERROR", str(msg)[:200])

    def _on_close(self, msg: Any) -> None:
        self.stats.connected = False
        self.stats.disconnects += 1
        self._on_event("CLOSED", str(msg)[:200])


class OrderFeed:
    """Order socket: orders, trades, positions, general. Recorded now; consumed by Execution in Phase 10."""

    def __init__(self, socket_token: str, on_json: JsonSink, on_event: EventSink, log_dir: str) -> None:
        self._on_json = on_json
        self._on_event = on_event
        self.stats = FeedStats()
        self._sock = order_ws.FyersOrderSocket(
            access_token=socket_token,
            write_to_file=False,
            log_path=log_dir,
            on_connect=self._on_connect,
            on_close=self._on_close,
            on_error=self._on_error,
            on_general=self._on_message,
            on_orders=self._on_message,
            on_positions=self._on_message,
            on_trades=self._on_message,
            reconnect=True,
            reconnect_retry=50,
        )

    def start(self) -> None:
        self._sock.connect()

    def stop(self) -> None:
        with contextlib.suppress(AttributeError):  # the SDK joins a thread it never started
            self._sock.close_connection()

    def _on_connect(self) -> None:
        self.stats.connected = True
        self.stats.connects += 1
        self._sock.subscribe(data_type="OnOrders,OnTrades,OnPositions,OnGeneral")
        self._on_event("CONNECTED", "order socket")

    def _on_message(self, msg: Any) -> None:
        local_ns = time.time_ns()
        self._on_json(local_ns, _exch_ns(msg), msg)
        self.stats.seen(0)

    def _on_error(self, msg: Any) -> None:
        self.stats.errors.append(str(msg)[:200])
        self._on_event("ERROR", str(msg)[:200])

    def _on_close(self, msg: Any) -> None:
        self.stats.connected = False
        self.stats.disconnects += 1
        self._on_event("CLOSED", str(msg)[:200])
