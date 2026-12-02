"""Dashboard login setup (BUILD_PLAN 11.1) — run ON THE VPS by the owner; prints lines for /etc/galadriel/env.

    sudo -u galadriel bash -lc 'cd ~/galadriel && .venv/bin/python tools/dashboard_setup.py'

Asks for the password twice (not echoed; at least 14 characters), prints its scrypt hash and a new TOTP
secret with its otpauth:// URI. Add DASHBOARD_PASSWORD_HASH and DASHBOARD_TOTP_SECRET to the env file with
nano, add the secret to an authenticator app (Google Authenticator, Authy, 1Password: "enter a setup key"),
then restart the gateway. Never paste either value into a chat.
"""

from __future__ import annotations

import base64
import getpass
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gateway.auth import hash_password


def main() -> int:
    p1 = getpass.getpass("Dashboard password (min 14 chars): ")
    if len(p1) < 14:
        print("too short", file=sys.stderr)
        return 2
    if getpass.getpass("Again: ") != p1:
        print("passwords differ", file=sys.stderr)
        return 2
    totp = base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")
    print("\nAdd these two lines to /etc/galadriel/env (sudo nano /etc/galadriel/env):\n")
    print(f"DASHBOARD_PASSWORD_HASH={hash_password(p1)}")
    print(f"DASHBOARD_TOTP_SECRET={totp}")
    print("\nAuthenticator app: add an account with this setup key (time-based, 6 digits):")
    print(f"  {totp}")
    print(f"  otpauth://totp/Galadriel:owner?secret={totp}&issuer=Galadriel")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
