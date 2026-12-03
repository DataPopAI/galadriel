"""Owner rule 2026-12-03: data from the open with no blanks — refresh-token renewal and late-start
option OI back-fill."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from engine.opt.filters import OiWindow
from engine.plumbing.fyers_auth import AuthError, TokenRecord, TokenStore, refresh_access

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def ns(y: int, mo: int, d: int, h: int, mi: int) -> int:
    return int(dt.datetime(y, mo, d, h, mi, tzinfo=IST).timestamp() * 1e9)


class _Resp:
    def __init__(self, body: Any) -> None:
        self.body = body

    def json(self) -> Any:
        return self.body


def test_refresh_access_builds_the_request_and_keeps_the_refresh_token() -> None:
    sent: dict[str, Any] = {}

    def post(url: str, json: Any, timeout: float) -> _Resp:
        sent.update(url=url, body=json, timeout=timeout)
        return _Resp({"s": "ok", "access_token": "NEW"})

    rec = TokenRecord("APP-100", "OLD", ns(2026, 12, 2, 9, 0), "PROD", "RT", ns(2026, 12, 1, 9, 0))
    new = refresh_access(rec, "SECRET", "1234", ns(2026, 12, 3, 8, 50), post)
    assert sent["url"].endswith("/api/v3/validate-refresh-token")
    assert sent["body"] == {"grant_type": "refresh_token", "refresh_token": "RT", "pin": "1234",
                            "appIdHash": hashlib.sha256(b"APP-100:SECRET").hexdigest()}  # fmt: skip
    assert (new.access_token, new.refresh_token, new.refresh_issued_at_ns) == ("NEW", "RT", rec.refresh_issued_at_ns)
    assert new.expires_at == dt.datetime(2026, 12, 4, 6, 30, tzinfo=IST)


def test_refresh_access_refusals() -> None:
    def post(url: str, json: Any, timeout: float) -> _Resp:
        return _Resp({"s": "error", "code": -17, "message": "invalid pin"})

    rec = TokenRecord("APP-100", "OLD", ns(2026, 12, 2, 9, 0), "PROD", "RT", ns(2026, 12, 1, 9, 0))
    with pytest.raises(AuthError, match="invalid pin"):
        refresh_access(rec, "S", "0000", ns(2026, 12, 3, 8, 50), post)
    with pytest.raises(AuthError, match="15 days"):
        refresh_access(rec, "S", "1", ns(2026, 12, 16, 9, 1), post)
    with pytest.raises(AuthError, match="no refresh token"):
        refresh_access(TokenRecord("A", "T", 1, "PROD"), "S", "1", ns(2026, 12, 3, 8, 50), post)


def test_old_token_files_still_load(tmp_path: Path) -> None:
    store = TokenStore(tmp_path / "t.enc", "x" * 32)
    old = {"app_id": "A", "access_token": "T", "issued_at_ns": 5, "profile": "PROD"}
    store.path.write_bytes(store._f.encrypt(json.dumps(old).encode()))
    rec = store.load()
    assert rec is not None
    assert rec.refresh_token is None
    assert rec.refresh_expires_at is None


def test_oi_window_seed_merges_earlier_minutes() -> None:
    w = OiWindow(900)
    w.add("S", 500.0, 2000.0)  # first live poll, late
    w.seed("S", [(1000.0, 400.0), (1060.0, 400.0), (1120.0, 450.0)])
    assert list(w.q["S"]) == [(1000.0, 400.0), (1120.0, 450.0), (2000.0, 500.0)]
    assert w.change("S", 2000.0) == (100.0, 400.0)


def test_renew_if_due(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from engine.plumbing import fyers_auth, token_renew

    store = TokenStore(tmp_path / "t.enc", "x" * 32)
    now = dt.datetime(2026, 12, 4, 8, 35, tzinfo=IST)
    rec = TokenRecord("APP-100", "OLD", ns(2026, 12, 3, 9, 58), "PROD", "RT", ns(2026, 12, 3, 9, 58))
    store.save(rec)
    monkeypatch.delenv("FYERS_PIN", raising=False)
    monkeypatch.setenv("FYERS_SECRET_ID", "S")
    assert token_renew.renew_if_due(store, now) == "not_configured"
    monkeypatch.setenv("FYERS_PIN", "1234")
    fake = lambda *a, **k: _Resp({"s": "ok", "access_token": "NEW"})  # noqa: E731
    monkeypatch.setattr(token_renew, "refresh_access",
                        lambda r, s, p, n: fyers_auth.refresh_access(r, s, p, n, fake))  # fmt: skip
    assert token_renew.renew_if_due(store, now) == "renewed"
    got = store.load()
    assert got is not None
    assert got.access_token == "NEW"
    assert token_renew.renew_if_due(store, now) == "valid"
