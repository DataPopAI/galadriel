"""UI gateway — Phase 4 subset: health and the Fyers sign-in flow (BUILD_PLAN 4.1, 11.1).

    uv run uvicorn gateway.app:app --host 127.0.0.1 --port 8000      (Caddy proxies /fyers/* and /health)

The owner opens ``/fyers/login`` each morning; Fyers asks for credentials and 2FA and redirects to
``/fyers/callback``; the gateway exchanges the one-time code for today's token on the server and
stores it encrypted. The app secret never reaches the browser, and a callback whose ``state`` the
gateway did not issue in the last ten minutes is refused. The dashboard login (Phase 11) will sit in
front of these routes; until then they reveal nothing and can only start a Fyers sign-in.
"""

from __future__ import annotations

import html
import os
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Query
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from engine.plumbing.fyers_auth import AuthError, LoginState, TokenStore, exchange_auth_code, login_url
from engine.plumbing.paths import token_path


@asynccontextmanager
async def _lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Telegram runs in this process (TELEGRAM_SPEC §5); off when its secrets are absent (logged)."""
    svc = None
    if os.environ.get("GALADRIEL_TELEGRAM_OFF") != "1":
        from gateway.telegram.service import from_env  # noqa: PLC0415 - only the deployed gateway needs it
        from shared.config import startup  # noqa: PLC0415

        svc = from_env(startup())
        if svc is not None:
            svc.start()
    yield
    if svc is not None:
        svc.stop.set()


app = FastAPI(title="Galadriel gateway", docs_url=None, redoc_url=None, openapi_url=None, lifespan=_lifespan)
_states = LoginState()


def _env(name: str) -> str:
    v = os.environ.get(name, "")
    if not v:
        raise AuthError(f"{name} missing from the environment")
    return v


def _page(title: str, body: str, status: int = 200) -> HTMLResponse:
    doc = (
        "<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
        f"<title>{html.escape(title)}</title>"
        "<body style='font-family:system-ui;max-width:36rem;margin:3rem auto;padding:0 1rem'>"
        f"<h2>{html.escape(title)}</h2><p>{html.escape(body)}</p></body>"
    )
    return HTMLResponse(doc, status_code=status, headers={"Cache-Control": "no-store"})


@app.get("/health")
def health() -> JSONResponse:
    store = TokenStore(token_path(), os.environ.get("DASHBOARD_LOGIN_SECRET", "x" * 32))
    rec = store.load()
    today = time.strftime("%Y-%m-%d", time.localtime())
    return JSONResponse({"status": "ok", "fyers_token_today": bool(rec and str(rec.issued_date_ist) == today)})


@app.get("/fyers/login")
def fyers_login() -> RedirectResponse:
    url = login_url(_env("FYERS_APP_ID"), _env("FYERS_REDIRECT_URL"), _states.issue())
    return RedirectResponse(url, status_code=302, headers={"Cache-Control": "no-store"})


@app.get("/fyers/callback")
def fyers_callback(
    auth_code: str = Query(default=""), state: str = Query(default=""), s: str = Query(default="")
) -> HTMLResponse:
    if not _states.consume(state):
        return _page(
            "Sign-in refused", "This sign-in link was not started here or has expired. Open /fyers/login again.", 400
        )
    if s != "ok" or not auth_code:
        return _page("Sign-in failed", "Fyers did not return an authorisation code.", 400)
    try:
        rec = exchange_auth_code(
            _env("FYERS_APP_ID"),
            _env("FYERS_SECRET_ID"),
            _env("FYERS_REDIRECT_URL"),
            auth_code,
            os.environ.get("FYERS_APP_PROFILE", "PROD"),
        )
        TokenStore(token_path(), _env("DASHBOARD_LOGIN_SECRET")).save(rec)
    except AuthError as exc:
        return _page("Sign-in failed", str(exc), 502)
    return _page(
        "Signed in to Fyers",
        f"Today's token is stored ({rec.issued_date_ist}). "
        "The recorder picks it up within a minute. You can close this tab.",
    )
