"""Dashboard login — single owner, strong password + TOTP (BUILD_PLAN 11.1; UI_SPEC §0).

* Password: scrypt hash in ``DASHBOARD_PASSWORD_HASH`` (``scrypt:n:r:p:salt_hex:hash_hex`` — no dollar
  signs, so sourcing the env file in bash cannot mangle it), made on the VPS by
  ``tools/dashboard_setup.py``. The password itself is never stored or sent anywhere else.
* TOTP: RFC 6238 (SHA-1, 30 s, 6 digits) on ``DASHBOARD_TOTP_SECRET`` (base32), ±1 step for clock drift;
  a code is accepted once.
* Session: a signed cookie ``gal_session = exp.nonce.hmac`` (HMAC-SHA256 with ``DASHBOARD_LOGIN_SECRET``),
  HttpOnly, Secure, SameSite=Strict, ``SESSION_HOURS`` long.
* Lockout: 5 failed attempts in 15 minutes lock the login for 15 minutes.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from collections import deque
from dataclasses import dataclass, field

__all__ = [
    "LoginGuard",
    "hash_password",
    "make_session",
    "totp_now",
    "verify_password",
    "verify_session",
    "verify_totp",
]

COOKIE = "gal_session"
SESSION_HOURS = 12
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**15, 8, 1


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    h = hashlib.scrypt(password.encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, maxmem=2**26)
    return f"scrypt:{SCRYPT_N}:{SCRYPT_R}:{SCRYPT_P}:{salt.hex()}:{h.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        kind, n, r, p, salt, want = stored.split(":")
    except ValueError:
        return False
    if kind != "scrypt":
        return False
    got = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p), maxmem=2**26)
    return hmac.compare_digest(got.hex(), want)


def _hotp(key: bytes, counter: int) -> str:
    mac = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    o = mac[-1] & 0x0F
    code = (struct.unpack(">I", mac[o : o + 4])[0] & 0x7FFFFFFF) % 1_000_000
    return f"{code:06d}"


def _key(secret_b32: str) -> bytes:
    s = secret_b32.replace(" ", "").upper()
    return base64.b32decode(s + "=" * (-len(s) % 8))


def totp_now(secret_b32: str, t: float | None = None) -> str:
    return _hotp(_key(secret_b32), int((time.time() if t is None else t) // 30))


@dataclass
class LoginGuard:
    """Lockout after repeated failures, and one-time use of each TOTP step."""

    max_fail: int = 5
    window_sec: float = 900
    fails: deque[float] = field(default_factory=deque)
    locked_until: float = 0.0
    used_steps: set[int] = field(default_factory=set)

    def locked(self, now: float) -> bool:
        return now < self.locked_until

    def fail(self, now: float) -> None:
        self.fails.append(now)
        while self.fails and now - self.fails[0] > self.window_sec:
            self.fails.popleft()
        if len(self.fails) >= self.max_fail:
            self.locked_until = now + self.window_sec
            self.fails.clear()

    def ok(self) -> None:
        self.fails.clear()


def verify_totp(secret_b32: str, code: str, guard: LoginGuard, t: float | None = None) -> bool:
    now = time.time() if t is None else t
    key = _key(secret_b32)
    step = int(now // 30)
    for s in (step - 1, step, step + 1):
        if s not in guard.used_steps and hmac.compare_digest(_hotp(key, s), code.strip()):
            guard.used_steps = {x for x in guard.used_steps if x >= step - 2} | {s}
            return True
    return False


def _sig(secret: str, body: str) -> str:
    return hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()


def make_session(secret: str, now: float | None = None) -> str:
    exp = int((time.time() if now is None else now) + SESSION_HOURS * 3600)
    body = f"{exp}.{secrets.token_hex(12)}"
    return f"{body}.{_sig(secret, body)}"


def verify_session(secret: str, cookie: str | None, now: float | None = None) -> bool:
    if not cookie or cookie.count(".") != 2:
        return False
    exp, nonce, sig = cookie.split(".")
    if not hmac.compare_digest(sig, _sig(secret, f"{exp}.{nonce}")):
        return False
    try:
        return int(exp) > (time.time() if now is None else now)
    except ValueError:
        return False
