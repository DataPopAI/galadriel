# ops

Server configuration kept under version control. Nothing here is applied automatically.

| Path | On the VPS | Phase |
|---|---|---|
| `caddy/Caddyfile` | `/etc/caddy/Caddyfile` (auto-TLS for `trade.blemai.app`) | 0 (placeholder), 11 (gateway proxy) |
| `systemd/` | `/etc/systemd/system/galadriel-*.service` | 4 (recorder), 8+ (engine), 11 (gateway) |
| `db/` | migrations runbook and role passwords | 2 |

Secrets are never here: they live in `/etc/galadriel/env` (mode 600, owner `galadriel`).
The server pulls this repo read-only with its deploy key (`/home/galadriel/.ssh/github_deploy`).
