#!/usr/bin/env bash
# Deploy the current main to the VPS (run as root from the repo: sudo bash ops/deploy.sh).
# Refuses 09:00-15:45 IST (BUILD_PLAN rule 6). Phase 13 adds tagged releases, DAG validation and the web build.
set -euo pipefail
REPO=/home/galadriel/galadriel
now=$((10#$(TZ=Asia/Kolkata date +%H%M)))  # base 10: "0900" is not octal
if (( now >= 900 && now < 1545 )) && [[ "${FORCE_DEPLOY:-}" != "yes" ]]; then
  echo "deploy refused: market window 09:00-15:45 IST" >&2; exit 1
fi
sudo -u galadriel bash -lc "cd $REPO && git pull --ff-only && uv sync --locked"
sudo -u galadriel bash -lc "cd $REPO && set -a && . /etc/galadriel/env && set +a && .venv/bin/python tools/migrate.py apply"
sudo -u galadriel bash -lc "cd $REPO/web && npm ci --no-audit --no-fund --loglevel=error && npm run build >/dev/null"
install -m 644 "$REPO"/ops/systemd/galadriel-*.service "$REPO"/ops/systemd/galadriel-*.timer /etc/systemd/system/
install -m 644 "$REPO"/ops/caddy/Caddyfile /etc/caddy/Caddyfile
caddy validate --config /etc/caddy/Caddyfile >/dev/null
systemctl daemon-reload
systemctl enable --now galadriel-gateway.service galadriel-recorder.timer galadriel-postsession.timer galadriel-live.timer galadriel-token.timer
systemctl restart galadriel-gateway.service
# a deploy during a session (FORCE_DEPLOY) restarts the live view on the new code; it catches up from the recording
if (( now >= 850 && now < 1545 )); then systemctl restart galadriel-live.service; fi
systemctl reload caddy
echo "deployed $(sudo -u galadriel git -C $REPO log --oneline -1)"
