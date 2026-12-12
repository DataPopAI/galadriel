"""The Fyers order client for the agents' LIVE broker (agents/live_broker.py). The broker SDK lives only here and in
engine/exe (lint GAL003). Built only after every LIVE gate has passed (agents/runner.make_broker)."""

from __future__ import annotations

import os
from typing import Any

from engine.plumbing.fyers_auth import TokenStore
from engine.plumbing.paths import sdk_log_dir, token_path

__all__ = ["order_client"]


def order_client() -> Any:
    """A synchronous FyersModel on today's stored access token; RuntimeError when there is none."""
    from fyers_apiv3 import fyersModel  # noqa: PLC0415

    rec = TokenStore(token_path(), os.environ.get("DASHBOARD_LOGIN_SECRET", "")).load()
    if rec is None:
        raise RuntimeError("no Fyers access token today")
    return fyersModel.FyersModel(client_id=rec.app_id, token=rec.access_token, is_async=False,
                                 log_path=str(sdk_log_dir()))  # fmt: skip
