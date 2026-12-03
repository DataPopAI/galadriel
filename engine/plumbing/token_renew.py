"""Morning token renewal (owner rule 2026-12-03: data from the open, no blanks).

Run by ``galadriel-token.timer`` at 08:35 IST on weekdays — after Fyers' 06:30 expiry, before the
08:45 Telegram reminder, the 08:50 recorder and the 09:00 pre-open. Renews the access token from the
stored 15-day refresh token with the owner's ``FYERS_PIN`` (fyers_auth.refresh_access). Exit codes:
0 renewed or already valid · 2 not configured (no refresh token or no FYERS_PIN) · 1 Fyers refused
(never retried automatically: a wrong PIN must not be hammered — the owner signs in at /fyers/login).
"""

from __future__ import annotations

import datetime as dt
import logging
import os
import sys

from engine.plumbing.clock import IST
from engine.plumbing.fyers_auth import AuthError, TokenStore, refresh_access
from engine.plumbing.paths import token_path

log = logging.getLogger("galadriel.token")

__all__ = ["renew_if_due"]


def renew_if_due(store: TokenStore, now: dt.datetime | None = None) -> str:
    """'valid' · 'renewed' · 'not_configured' · raises AuthError on a refusal."""
    now = now or dt.datetime.now(IST)
    rec = store.load()
    if rec is not None and now < rec.expires_at:
        return "valid"
    pin, secret = os.environ.get("FYERS_PIN"), os.environ.get("FYERS_SECRET_ID")
    if rec is None or not rec.refresh_token or not pin or not secret:
        return "not_configured"
    new = refresh_access(rec, secret, pin, int(now.timestamp() * 1e9))
    store.save(new)
    return "renewed"


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s", stream=sys.stderr)
    store = TokenStore(token_path(), os.environ["DASHBOARD_LOGIN_SECRET"])
    try:
        out = renew_if_due(store)
    except AuthError as exc:
        log.error("token renewal refused (sign in at /fyers/login): %s", exc)
        return 1
    rec = store.load()
    log.info("token %s; valid until %s; refresh token until %s", out,
             None if rec is None else rec.expires_at, None if rec is None else rec.refresh_expires_at)  # fmt: skip
    return 2 if out == "not_configured" else 0


if __name__ == "__main__":
    raise SystemExit(main())
