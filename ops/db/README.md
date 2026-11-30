# Database operations

Migrations live in `migrations/` and are applied with:

```bash
set -a; . /etc/galadriel/env; set +a          # SUPABASE_DSN (owner connection)
uv run python tools/migrate.py status
uv run python tools/migrate.py apply
```

A migration is never edited after it is applied (the runner refuses on a checksum change);
fix forward with a new numbered file. Every migration that creates a table ends with
`SELECT galadriel.apply_access();` so the table gets row-level security and the role policies.

## Roles (BUILD_PLAN 2.7)

`0001` creates `galadriel_engine` and `galadriel_gateway` without LOGIN. Passwords are set once on
the server, generated there and written straight into `/etc/galadriel/env` as `ENGINE_DSN` and
`GATEWAY_DSN` — they are never printed, committed or sent anywhere:

```bash
sudo -u galadriel bash ops/db/set_role_passwords.sh
```

The owner connection (`SUPABASE_DSN`) is used only for migrations. The engine connects as
`galadriel_engine`, the gateway as `galadriel_gateway`, and the browser never holds a key.
