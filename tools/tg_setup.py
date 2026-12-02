"""Telegram one-time setup (TELEGRAM_SPEC §6): find the owner's user id and chat id.

    1. Create the bot in @BotFather, put TELEGRAM_BOT_TOKEN in /etc/galadriel/env (nano), restart the gateway.
    2. Open the bot in Telegram and send it any message (e.g. "Start").
    3. sudo -u galadriel bash -lc 'cd ~/galadriel && set -a && . /etc/galadriel/env && set +a && \
       .venv/bin/python tools/tg_setup.py'

Prints the private-chat senders the bot has seen (from.id, chat.id, username). Add the owner's pair to
/etc/galadriel/env as TELEGRAM_OWNER_USER_ID / TELEGRAM_OWNER_CHAT_ID and restart the gateway. Reads
pending updates without confirming them; prints no token.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gateway.telegram.api import BotApi


def main() -> int:
    tok = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    if not tok:
        print("tg_setup: TELEGRAM_BOT_TOKEN missing from the environment", file=sys.stderr)
        return 2
    api = BotApi(tok, timeout=15)
    me = api.get_me()
    print(f"bot: @{me.get('username')} (id {me.get('id')})")
    api.delete_webhook()
    seen = set()
    for u in api.get_updates(None, 0):
        m = u.get("message") or {}
        frm, chat = m.get("from") or {}, m.get("chat") or {}
        if chat.get("type") == "private" and (frm.get("id"), chat.get("id")) not in seen:
            seen.add((frm.get("id"), chat.get("id")))
            uid, cid, name = frm.get("id"), chat.get("id"), frm.get("username")
            print(f"TELEGRAM_OWNER_USER_ID={uid}  TELEGRAM_OWNER_CHAT_ID={cid}  (@{name})")
    if not seen:
        print("no private messages yet: send the bot a message in Telegram, then run this again")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
