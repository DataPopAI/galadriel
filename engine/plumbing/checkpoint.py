"""Live-view checkpoints (owner 2026-12-04 16:42): a restart must not replay the whole day.

Every ``CHECKPOINT_SEC`` the live view's complete state (desks, read positions in the recording, pending
records) is written to disk by a forked child process — copy-on-write, so the live loop never pauses. After a
restart the newest checkpoint of today is loaded and only the records written since it are read: the screens
are current again within seconds instead of the minutes a full replay takes.

A checkpoint is used only when it was written by the same code and the same configuration (a fingerprint of
every ``engine/`` source file + ``config_hash``); otherwise the day is replayed as before. The configuration
object itself is never stored: references to it are saved by name and re-bound to the running config.
"""

from __future__ import annotations

import hashlib
import io
import logging
import os
import pickle
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Any

__all__ = ["CHECKPOINT_SEC", "code_fingerprint", "load", "save_forked", "save_now"]

log = logging.getLogger("galadriel.live")

CHECKPOINT_SEC = 30.0
_ENGINE = Path(__file__).resolve().parents[1]


def code_fingerprint(cfg: Any) -> str:
    h = hashlib.sha256(str(getattr(cfg, "config_hash", "")).encode())
    for p in sorted(_ENGINE.rglob("*.py")):
        h.update(p.relative_to(_ENGINE).as_posix().encode())
        h.update(p.read_bytes())
    return h.hexdigest()[:16]


def _cfg_objects(cfg: Any) -> Iterator[tuple[str, Any]]:
    """Every object reachable inside the config (sections, mappingproxies, containers), with a path."""
    yield "cfg", cfg
    stack: list[tuple[str, Any]] = []
    for name in type(cfg).model_fields:
        stack.append((f"cfg.{name}", getattr(cfg, name)))
    while stack:
        path, obj = stack.pop()
        if isinstance(obj, (str, bytes, int, float, bool, type(None))):
            continue
        yield path, obj
        fields = getattr(type(obj), "model_fields", None)
        if fields is not None:
            stack.extend((f"{path}.{n}", getattr(obj, n)) for n in fields)
        elif isinstance(obj, (dict, types.MappingProxyType)):
            stack.extend((f"{path}[{k!r}]", v) for k, v in obj.items())
        elif isinstance(obj, (list, tuple)):
            stack.extend((f"{path}[{i}]", v) for i, v in enumerate(obj))


class _Pickler(pickle.Pickler):
    def __init__(self, f: io.BufferedWriter, cfg: Any) -> None:
        super().__init__(f, protocol=pickle.HIGHEST_PROTOCOL)
        self._ids = {id(o): p for p, o in _cfg_objects(cfg)}

    def persistent_id(self, obj: Any) -> str | None:
        return self._ids.get(id(obj))


class _Unpickler(pickle.Unpickler):
    def __init__(self, f: io.BufferedReader, cfg: Any) -> None:
        super().__init__(f)
        self._objs = dict(_cfg_objects(cfg))

    def persistent_load(self, pid: Any) -> Any:
        if pid not in self._objs:
            raise pickle.UnpicklingError(f"config object {pid} not in the running config")
        return self._objs[pid]


def save_now(obj: Any, cfg: Any, path: Path, fingerprint: str) -> None:
    tmp = path.with_suffix(".tmp")
    with tmp.open("wb") as f:
        f.write(fingerprint.encode() + b"\n")
        _Pickler(f, cfg).dump(obj)
    os.replace(tmp, path)


def save_forked(obj: Any, cfg: Any, path: Path, fingerprint: str) -> int | None:
    """Write the checkpoint from a forked child (the parent goes on at once). Returns the child pid, or None
    when fork is unavailable (then it is written in-process)."""
    if not hasattr(os, "fork"):
        save_now(obj, cfg, path, fingerprint)
        return None
    pid = os.fork()
    if pid == 0:  # child: a frozen copy of the state
        code = 0
        try:
            save_now(obj, cfg, path, fingerprint)
        except Exception:
            log.exception("checkpoint failed")
            code = 1
        os._exit(code)
    return pid


def reap(pid: int | None) -> int | None:
    """Collect a finished checkpoint child; returns the pid while it is still writing."""
    if pid is None:
        return None
    try:
        done, _ = os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        return None
    return None if done else pid


def load(path: Path, cfg: Any, fingerprint: str) -> Any | None:
    """The checkpoint, or None when absent, from other code / config, or unreadable."""
    try:
        with path.open("rb") as f:
            if f.readline().strip().decode() != fingerprint:
                log.info("checkpoint from other code or config: replaying the day")
                return None
            return _Unpickler(f, cfg).load()
    except FileNotFoundError:
        return None
    except Exception:
        log.exception("checkpoint unreadable: replaying the day")
        return None
