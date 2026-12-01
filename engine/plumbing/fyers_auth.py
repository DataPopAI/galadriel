"""Fyers login and token handling (BUILD_PLAN 4.1; Execution §6.2B.1.1 step 1; TELEGRAM_SPEC §0.1).

Flow: the owner opens ``/fyers/login`` → Fyers login with daily 2FA → Fyers redirects to
``FYERS_REDIRECT_URL`` with ``auth_code`` and our ``state`` → the server exchanges the code for an
access token (the app secret never leaves the server) → the token is stored **encrypted** at rest
(Fernet, key derived from DASHBOARD_LOGIN_SECRET with HKDF) in a mode-600 file.

``auth_check()`` is START step 1 and a HALT on failure: the token must not have passed its expiry and
must still be accepted by Fyers (a profile call), re-checked on any 401. **Fyers access tokens expire
daily at 06:30 IST** (Fyers docs, validate-authcode; FyersDev/fyers-skills references/auth.md): a token
issued before 06:30 dies at 06:30 the same morning, one issued after 06:30 lives until 06:30 the next
day. The owner's daily login therefore belongs after 06:30 (the 08:45 routine, BUILD_PLAN 13.2).
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import os
import secrets
import time
from dataclasses import dataclass
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fyers_apiv3 import fyersModel

from engine.plumbing.clock import IST

__all__ = [
    "AuthError",
    "LoginState",
    "TokenRecord",
    "TokenStore",
    "auth_check",
    "exchange_auth_code",
    "login_url",
]

STATE_TTL_SEC = 600
TOKEN_EXPIRY_IST = dt.time(6, 30)  # Fyers: access tokens expire daily at 06:30 IST


class AuthError(RuntimeError):
    """START step 1 failed: no usable Fyers token. The engine halts; it never trades unauthenticated."""


@dataclass(frozen=True)
class TokenRecord:
    app_id: str
    access_token: str
    issued_at_ns: int
    profile: str  # FYERS_APP_PROFILE the token was issued under (DEV | PROD)

    @property
    def issued_date_ist(self) -> dt.date:
        return dt.datetime.fromtimestamp(self.issued_at_ns / 1e9, tz=IST).date()

    @property
    def expires_at(self) -> dt.datetime:
        """The first 06:30 IST strictly after issue — when Fyers invalidates every token."""
        issued = dt.datetime.fromtimestamp(self.issued_at_ns / 1e9, tz=IST)
        cut = dt.datetime.combine(issued.date(), TOKEN_EXPIRY_IST, IST)
        return cut if issued < cut else cut + dt.timedelta(days=1)

    @property
    def socket_token(self) -> str:
        """The ``APP_ID:ACCESS_TOKEN`` form the Fyers sockets expect."""
        return f"{self.app_id}:{self.access_token}"


def _fernet(master_secret: str) -> Fernet:
    if len(master_secret) < 32:
        raise AuthError("DASHBOARD_LOGIN_SECRET missing or too short to derive the token key")
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=b"galadriel", info=b"fyers-token-v1").derive(
        master_secret.encode()
    )
    return Fernet(base64.urlsafe_b64encode(key))


class TokenStore:
    """Encrypted, mode-600 storage for today's access token."""

    def __init__(self, path: Path, master_secret: str) -> None:
        self.path = path
        self._f = _fernet(master_secret)

    def save(self, rec: TokenRecord) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        blob = self._f.encrypt(json.dumps(rec.__dict__).encode())
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(blob)
        os.replace(tmp, self.path)

    def load(self) -> TokenRecord | None:
        if not self.path.exists():
            return None
        try:
            data = json.loads(self._f.decrypt(self.path.read_bytes()))
        except (InvalidToken, ValueError):
            return None
        return TokenRecord(**data)


class LoginState:
    """One-time ``state`` values for the OAuth redirect, so a forged callback is refused."""

    def __init__(self) -> None:
        self._issued: dict[str, float] = {}

    def issue(self, now: float | None = None) -> str:
        t = time.monotonic() if now is None else now
        self._issued = {s: ts for s, ts in self._issued.items() if t - ts < STATE_TTL_SEC}
        s = secrets.token_urlsafe(24)
        self._issued[s] = t
        return s

    def consume(self, state: str, now: float | None = None) -> bool:
        t = time.monotonic() if now is None else now
        ts = self._issued.pop(state, None)
        return ts is not None and t - ts < STATE_TTL_SEC


def login_url(app_id: str, redirect_url: str, state: str) -> str:
    url = fyersModel.SessionModel(
        client_id=app_id, redirect_uri=redirect_url, response_type="code", state=state
    ).generate_authcode()
    return str(url)


def exchange_auth_code(app_id: str, secret: str, redirect_url: str, auth_code: str, profile: str) -> TokenRecord:
    """Server-side exchange of the one-time ``auth_code`` for today's access token."""
    session = fyersModel.SessionModel(
        client_id=app_id,
        secret_key=secret,
        redirect_uri=redirect_url,
        response_type="code",
        grant_type="authorization_code",
    )
    session.set_token(auth_code)
    resp = session.generate_token()
    token = resp.get("access_token") if isinstance(resp, dict) else None
    if not token:
        msg = resp.get("message") if isinstance(resp, dict) else resp
        raise AuthError(f"token exchange refused by Fyers: {msg}")
    return TokenRecord(app_id=app_id, access_token=str(token), issued_at_ns=time.time_ns(), profile=profile)


def auth_check(rec: TokenRecord | None, now_ns: int, *, live_probe: bool = True, log_dir: str = "") -> str:
    """START step 1 / any 401: returns the account's display name, or raises AuthError (HALT)."""
    if rec is None:
        raise AuthError("no Fyers token: open https://trade.blemai.app/fyers/login and sign in")
    now = dt.datetime.fromtimestamp(now_ns / 1e9, tz=IST)
    if now >= rec.expires_at:
        raise AuthError(
            f"Fyers token expired at {rec.expires_at:%Y-%m-%d %H:%M} IST (tokens die daily at 06:30); "
            "sign in again after 06:30 at https://trade.blemai.app/fyers/login"
        )
    if not live_probe:
        return "(not probed)"
    model = fyersModel.FyersModel(client_id=rec.app_id, token=rec.access_token, is_async=False, log_path=log_dir)
    resp = model.get_profile()
    if not isinstance(resp, dict) or resp.get("s") != "ok":
        raise AuthError(f"Fyers rejected the token: {resp.get('message') if isinstance(resp, dict) else resp}")
    data = resp.get("data") or {}
    return str(data.get("name") or data.get("fy_id") or "ok")
