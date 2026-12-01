# ops

Server configuration kept under version control. Nothing here is applied automatically.

| Path | On the VPS | Phase |
|---|---|---|
| `caddy/Caddyfile` | `/etc/caddy/Caddyfile` (auto-TLS; `/health` and `/fyers/*` to the gateway) | 0, 4, 11 |
| `systemd/` | `galadriel-gateway.service`, `galadriel-recorder.service` + `.timer` (weekdays 08:50 IST) | 4, 8+, 11 |
| `deploy.sh` | run as root: pull, sync, migrate, install units and Caddyfile, restart; refused 09:00–15:45 IST | 4, 13 |
| `db/` | migrations runbook and role passwords | 2 |

Secrets are never here: they live in `/etc/galadriel/env` (mode 600, owner `galadriel`).
The server pulls this repo read-only with its deploy key (`/home/galadriel/.ssh/github_deploy`).

## Daily routine from Phase 4

1. **By 09:00 IST** open <https://trade.blemai.app/fyers/login> and sign in to Fyers (with 2FA).
   The token is exchanged and stored encrypted on the server; the browser never sees the app secret.
2. The recorder (started 08:50 by the timer) picks the token up within a minute and records TBT
   depth, the data socket and the order socket until 15:50, into `/var/lib/galadriel/recordings/<date>/`.
3. Check: `journalctl -u galadriel-recorder -n 50` and `recordings/<date>/manifest.json`.
