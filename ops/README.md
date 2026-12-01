# ops

Server configuration kept under version control. Nothing here is applied automatically.

| Path | On the VPS | Phase |
|---|---|---|
| `caddy/Caddyfile` | `/etc/caddy/Caddyfile` (auto-TLS; `/health` and `/fyers/*` to the gateway) | 0, 4, 11 |
| `systemd/` | `galadriel-gateway.service`, `galadriel-recorder.service` + `.timer` (weekdays 08:50 IST), `galadriel-postsession.service` + `.timer` (weekdays 16:00 IST) | 4, 6, 8+, 11 |
| `postsession.sh` | run by the post-session timer: `tools/ob_archive.py` for today, then `tools/upload_recordings.py` | 4, 6 |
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
4. At 16:00 the post-session timer archives the book (footprint, extreme cells, unfinished auctions,
   cluster zones, the §6.10 samples for tomorrow's prior) and copies every finished recording to
   Supabase Storage, verified by sha256; `recordings/<date>/.uploaded.json` marks a verified copy.
   Check: `journalctl -u galadriel-postsession -n 50`. Local recordings are never deleted automatically.

## Off-server recordings (Supabase Storage, S3 API)

Add to `/etc/galadriel/env` with `sudo nano` (never paste the secret into chat):

```
RECORDINGS_S3_ENDPOINT=https://vbkaxsbbsloqqqxilrmp.supabase.co/storage/v1/s3
RECORDINGS_S3_REGION=ap-south-1
RECORDINGS_S3_BUCKET=<private bucket name>
RECORDINGS_S3_KEY_ID=<S3 access key id>
RECORDINGS_S3_SECRET=<S3 secret access key>
```

Create the bucket as **private** in Supabase → Storage, and the key pair in Storage → Settings → S3
access keys. The Free plan caps one object at 50 MB and a session's `tbt.galrec` is larger, so the
project needs Pro with the Storage upload size limit raised; until then that file fails with a message
naming the limit and the session stays unmarked (retried every run).
