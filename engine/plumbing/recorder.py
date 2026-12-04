"""Raw recorder (BUILD_PLAN 4.4; Execution §6.2B.1.3). The replay source for every later test.

Every raw depth, print and quote message is appended with its local receive time and, where the
message carries one, its exchange time. Footprint, true CVD and order-book history cannot be
rebuilt from candles later, so a session not recorded is lost for good.

On disk, per IST day and stream::

    recordings/2026-12-02/tbt.galrec      zstd frames, one per flush (~1 s); each frame independent
    recordings/2026-12-02/tbt.galrec.idx  one JSON line per frame: offset, length, first/last ns, count

Inside a frame, each record is ``<kind u8><local_ns i64><exch_ns i64><len u32><payload>``.
A crash loses at most the unflushed second; every complete frame stays readable. Gaps (socket
down while the market is open) are written as explicit GAP_START / GAP_END records, never inferred.
"""

from __future__ import annotations

import enum
import json
import os
import struct
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import zstandard

__all__ = ["Kind", "Record", "Recorder", "StreamWriter", "Tail", "decode_frame", "read_stream"]

HEADER = struct.Struct("<BqqI")
FLUSH_BYTES = 1 << 20


class Kind(enum.IntEnum):
    RAW = 1  # undecoded bytes exactly as received (TBT protobuf)
    JSON = 2  # a decoded SDK message (data / order sockets)
    GAP_START = 3
    GAP_END = 4
    META = 5  # session metadata: symbols, lot sizes, versions, config hash
    TEXT = 6  # a text frame from the server


@dataclass(frozen=True)
class Record:
    kind: Kind
    local_ns: int
    exch_ns: int  # 0 when the message carries no exchange time
    payload: bytes

    def json(self) -> Any:
        return json.loads(self.payload)


class StreamWriter:
    """One stream's file. Thread-safe: SDK callbacks arrive on their own threads."""

    def __init__(self, path: Path, level: int = 3) -> None:
        self.path = path
        self.idx_path = path.with_name(path.name + ".idx")
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._cctx = zstandard.ZstdCompressor(level=level)
        self._lock = threading.Lock()
        self._buf = bytearray()
        self._n = 0
        self._first_ns = 0
        self._last_ns = 0
        self.records = 0
        self.bytes_raw = 0
        self._fh = path.open("ab")
        self._idx = self.idx_path.open("a", encoding="utf-8")

    def append(self, kind: Kind, local_ns: int, exch_ns: int, payload: bytes) -> None:
        with self._lock:
            if self._n == 0:
                self._first_ns = local_ns
            self._last_ns = local_ns
            self._buf += HEADER.pack(int(kind), local_ns, exch_ns, len(payload))
            self._buf += payload
            self._n += 1
            self.records += 1
            self.bytes_raw += HEADER.size + len(payload)
            if len(self._buf) >= FLUSH_BYTES:
                self._flush_locked()

    def flush(self) -> None:
        with self._lock:
            self._flush_locked()

    def _flush_locked(self) -> None:
        if not self._n:
            return
        frame = self._cctx.compress(bytes(self._buf))
        offset = self._fh.tell()
        self._fh.write(frame)
        self._fh.flush()
        os.fsync(self._fh.fileno())
        self._idx.write(
            json.dumps({"o": offset, "l": len(frame), "f": self._first_ns, "t": self._last_ns, "n": self._n}) + "\n"
        )
        self._idx.flush()
        os.fsync(self._idx.fileno())
        self._buf.clear()
        self._n = 0

    def close(self) -> None:
        self.flush()
        with self._lock:
            self._fh.close()
            self._idx.close()


class Recorder:
    """All streams of one session, under ``root/<YYYY-MM-DD>/``."""

    def __init__(self, root: Path, session_date: str) -> None:
        self.dir = root / session_date
        self._streams: dict[str, StreamWriter] = {}
        self._lock = threading.Lock()

    def stream(self, name: str) -> StreamWriter:
        with self._lock:
            if name not in self._streams:
                self._streams[name] = StreamWriter(self.dir / f"{name}.galrec")
            return self._streams[name]

    def raw(self, stream: str, local_ns: int, exch_ns: int, payload: bytes) -> None:
        self.stream(stream).append(Kind.RAW, local_ns, exch_ns, payload)

    def json(self, stream: str, local_ns: int, exch_ns: int, obj: Any) -> None:
        self.stream(stream).append(Kind.JSON, local_ns, exch_ns, json.dumps(obj, default=str).encode())

    def text(self, stream: str, local_ns: int, text: str) -> None:
        self.stream(stream).append(Kind.TEXT, local_ns, 0, text.encode())

    def gap(self, stream: str, local_ns: int, start: bool, reason: str) -> None:
        kind = Kind.GAP_START if start else Kind.GAP_END
        self.stream(stream).append(kind, local_ns, 0, json.dumps({"reason": reason}).encode())

    def meta(self, stream: str, local_ns: int, obj: Any) -> None:
        self.stream(stream).append(Kind.META, local_ns, 0, json.dumps(obj, default=str).encode())

    def flush(self) -> None:
        for s in list(self._streams.values()):
            s.flush()

    def close(self) -> dict[str, dict[str, int]]:
        out = {}
        for name, s in self._streams.items():
            s.close()
            out[name] = {"records": s.records, "bytes_raw": s.bytes_raw, "bytes_disk": s.path.stat().st_size}
        return out


def read_stream(path: Path) -> Iterator[Record]:
    """Every record of a stream, in write order. A frame cut off by a crash ends the stream cleanly."""
    dctx = zstandard.ZstdDecompressor()
    idx_path = path.with_name(path.name + ".idx")
    with path.open("rb") as fh:
        frames: list[tuple[int, int]] = []
        if idx_path.exists():
            for line in idx_path.read_text(encoding="utf-8").splitlines():
                try:
                    d = json.loads(line)
                except ValueError:
                    break
                frames.append((int(d["o"]), int(d["l"])))
        for offset, length in frames:
            fh.seek(offset)
            blob = fh.read(length)
            if len(blob) != length:
                return
            yield from decode_frame(dctx.decompress(blob))


def decode_frame(data: bytes) -> Iterator[Record]:
    """The records of one decompressed frame, in write order."""
    pos = 0
    while pos < len(data):
        kind, local_ns, exch_ns, n = HEADER.unpack_from(data, pos)
        pos += HEADER.size
        yield Record(Kind(kind), local_ns, exch_ns, bytes(data[pos : pos + n]))
        pos += n


class Tail:
    """Follow a stream that is still being written: each ``poll`` returns the records of the frames
    flushed since the last call. Only whole index lines are read, so a half-written frame is never seen."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.idx_path = path.with_name(path.name + ".idx")
        self._pos = 0
        self._dctx = zstandard.ZstdDecompressor()

    def __getstate__(self) -> dict[str, object]:  # the decompressor is not picklable (live-view checkpoints)
        return {"path": self.path, "idx_path": self.idx_path, "_pos": self._pos}

    def __setstate__(self, st: dict[str, object]) -> None:
        self.__dict__.update(st)
        self._dctx = zstandard.ZstdDecompressor()

    def poll(self, max_frames: int | None = None) -> list[Record]:
        """``max_frames`` bounds memory while catching up on a long recording."""
        if not self.idx_path.exists() or not self.path.exists():
            return []
        out: list[Record] = []
        with self.idx_path.open("rb") as ih, self.path.open("rb") as fh:
            ih.seek(self._pos)
            for line in ih:
                if not line.endswith(b"\n"):
                    break
                try:
                    d = json.loads(line)
                    off, ln = int(d["o"]), int(d["l"])
                except (ValueError, KeyError):
                    break
                fh.seek(off)
                blob = fh.read(ln)
                if len(blob) != ln:
                    break
                out.extend(decode_frame(self._dctx.decompress(blob)))
                self._pos += len(line)
                if max_frames is not None:
                    max_frames -= 1
                    if max_frames <= 0:
                        break
        return out
