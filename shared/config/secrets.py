"""Process secrets, read from the environment that systemd fills from /etc/galadriel/env.

Nothing here has a default and nothing is ever logged: `SecretStr` prints as '**********'.
A missing secret is `None`; each consumer decides whether it can run without it (Telegram
can be absent, the Fyers PROD secret cannot be absent in LIVE).
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Literal

from pydantic import BaseModel, ConfigDict, SecretStr

__all__ = ["Secrets", "read_secrets"]


class Secrets(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    FYERS_APP_PROFILE: Literal["DEV", "PROD"] | None = None
    FYERS_APP_ID: str | None = None
    FYERS_SECRET_ID: SecretStr | None = None
    XAI_API_KEY: SecretStr | None = None
    OPENAI_API_KEY: SecretStr | None = None  # embeddings only (EMBED_MODEL); restricted project key
    TELEGRAM_BOT_TOKEN: SecretStr | None = None
    TELEGRAM_OWNER_USER_ID: str | None = None
    TELEGRAM_OWNER_CHAT_ID: str | None = None
    SUPABASE_DSN: SecretStr | None = None
    DASHBOARD_LOGIN_SECRET: SecretStr | None = None

    def missing(self) -> list[str]:
        return [name for name in type(self).model_fields if getattr(self, name) is None]


def read_secrets(env: Mapping[str, str] | None = None) -> Secrets:
    src = os.environ if env is None else env
    values = {k: (src.get(k) or None) for k in Secrets.model_fields}
    return Secrets.model_validate(values)
