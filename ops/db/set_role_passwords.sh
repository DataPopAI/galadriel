#!/usr/bin/env bash
# Give galadriel_engine / galadriel_gateway a login password and record their DSNs in
# /etc/galadriel/env as ENGINE_DSN / GATEWAY_DSN. Run on the VPS as the galadriel user, from the
# repo. Idempotent: a DSN already present is kept. Passwords are generated here and never printed.
set -euo pipefail
cd "$(dirname "$0")/../.."
exec uv run --no-sync python - <<'PY'
import os
import re
import secrets
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import psycopg
from psycopg import sql

ENV_FILE = Path("/etc/galadriel/env")
text = ENV_FILE.read_text(encoding="utf-8")
env = dict(re.findall(r"^([A-Z_]+)=(.*)$", text, flags=re.M))
owner = env.get("SUPABASE_DSN")
if not owner:
    raise SystemExit("SUPABASE_DSN missing from /etc/galadriel/env")

u = urlsplit(owner)
host = u.hostname or ""
if u.port:
    host = f"{host}:{u.port}"
os.umask(0o077)

for role, var in (("galadriel_engine", "ENGINE_DSN"), ("galadriel_gateway", "GATEWAY_DSN")):
    if env.get(var):
        print(f"{var} already set; kept")
        continue
    pw = secrets.token_hex(24)
    with psycopg.connect(owner, autocommit=True) as c:
        c.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(sql.Identifier(role), sql.Literal(pw)))
    dsn = urlunsplit((u.scheme, f"{role}:{pw}@{host}", u.path, u.query, ""))
    text = re.sub(rf"^{var}=.*\n?", "", text, flags=re.M)
    if not text.endswith("\n"):
        text += "\n"
    text += f"{var}={dsn}\n"
    ENV_FILE.write_text(text, encoding="utf-8")
    print(f"{var} written")
PY
