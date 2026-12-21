"""BUILD_PLAN 11.1 — dashboard login (password + TOTP), session cookie, protected API, commands."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from gateway import auth


def test_password_hash_roundtrip_has_no_dollar_signs() -> None:
    h = auth.hash_password("correct horse battery staple")
    assert "$" not in h
    assert auth.verify_password("correct horse battery staple", h)
    assert not auth.verify_password("wrong", h)


def test_totp_rfc6238_vector_and_single_use() -> None:
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # RFC 6238 test key "12345678901234567890"
    assert auth.totp_now(secret, 59) == "287082"
    assert auth.totp_now(secret, 1111111109) == "081804"
    g = auth.LoginGuard()
    assert auth.verify_totp(secret, "081804", g, 1111111109)
    assert not auth.verify_totp(secret, "081804", g, 1111111109)  # replay refused


def test_session_cookie_signed_and_expiring() -> None:
    c = auth.make_session("k" * 32, 1000.0)
    assert auth.verify_session("k" * 32, c, 1001.0)
    assert not auth.verify_session("x" * 32, c, 1001.0)
    assert not auth.verify_session("k" * 32, c, 1000.0 + auth.SESSION_HOURS * 3600 + 1)
    assert not auth.verify_session("k" * 32, c[:-1] + ("0" if c[-1] != "0" else "1"), 1001.0)


def test_lockout_after_five_failures() -> None:
    g = auth.LoginGuard()
    for i in range(5):
        g.fail(100.0 + i)
    assert g.locked(110.0)
    assert not g.locked(100.0 + 900 + 10)


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("GALADRIEL_TELEGRAM_OFF", "1")
    monkeypatch.setenv("GALADRIEL_SWING_REFRESH_OFF", "1")
    monkeypatch.setenv("GALADRIEL_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("DASHBOARD_LOGIN_SECRET", "s" * 32)
    monkeypatch.setenv("DASHBOARD_PASSWORD_HASH", auth.hash_password("a very long password!"))
    monkeypatch.setenv("DASHBOARD_TOTP_SECRET", "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ")
    from gateway import app as gw

    gw._guard = auth.LoginGuard()
    return TestClient(gw.app, base_url="https://testserver")


def test_api_is_closed_until_login_then_open(client: TestClient, tmp_path: Path) -> None:
    assert client.get("/api/state").status_code == 401
    assert client.post("/api/heartbeat").status_code == 401
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"].startswith("/login")
    bad = client.post("/api/login", json={"password": "nope", "totp": "000000"})
    assert bad.status_code == 401
    code = auth.totp_now("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ", time.time())
    ok = client.post("/api/login", json={"password": "a very long password!", "totp": code})
    assert ok.status_code == 200
    st = client.get("/api/state")
    assert st.status_code == 200
    body = st.json()
    assert body["engine"] is None  # no engine running: shown as such, never as a quiet market
    assert client.post("/api/heartbeat").status_code == 204
    assert (tmp_path / "engine" / "dashboard_heartbeat").exists()
    assert client.post("/api/command", json={"command": "STOP"}).status_code == 400  # needs confirm
    assert client.post("/api/command", json={"command": "LIVE"}).status_code == 400


def test_asgi_server_has_a_websocket_implementation() -> None:
    """uvicorn without ``websockets``/``wsproto`` answers every /ws upgrade with a plain 200 and the
    dashboard never receives a frame (2026-12-02: Fyers showed 'not connected' with a valid token).
    TestClient does not need the library, so the gateway tests alone cannot catch this."""
    import importlib.util

    assert importlib.util.find_spec("websockets") is not None or importlib.util.find_spec("wsproto") is not None


def test_replays_endpoint_lists_newest_four_days_and_login_keeps_the_query(client: TestClient, tmp_path: Path) -> None:
    r = client.get("/?fyers=signed_in", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"] == "/login?next=/%3Ffyers%3Dsigned_in"  # the Fyers outcome survives the login
    assert client.get("/api/replays").status_code == 401
    code = auth.totp_now("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ", time.time())
    assert client.post("/api/login", json={"password": "a very long password!", "totp": code}).status_code == 200
    assert client.get("/api/replays").json() == {"replays": []}
    d = tmp_path / "replays"
    d.mkdir()
    for day in ("2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07", "2026-12-08"):
        (d / f"{day}.json").write_text(json.dumps({"day": day}))
        (d / f"{day}.signals.json").write_text("[]")
    (d / "2026-12-09.json").write_text("{broken")
    # files that are not day summaries never reach the dashboard (2026-12-12: view dumps blanked it)
    (d / "2026-12-10.view_1030.json").write_text(json.dumps({"bars": []}))
    (d / "2026-12-11.signals.json").write_text("[]")
    days = [x["day"] for x in client.get("/api/replays").json()["replays"]]
    assert days == ["2026-12-08", "2026-12-07", "2026-12-04", "2026-12-03"]  # newest four; the broken one skipped
