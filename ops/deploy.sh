#!/usr/bin/env bash
# Deploy the current main to the VPS (run as root from the repo: sudo bash ops/deploy.sh).
# Refuses 09:00-15:45 IST (BUILD_PLAN rule 6). Phase 13 adds tagged releases, DAG validation and the web build.
set -euo pipefail
REPO=/home/galadriel/galadriel
now=$(TZ=Asia/Kolkata date +%H%M)
if [[ "$now" -ge 0900 && "$now" -lt 1545 && "${FORCE_DEPLOY:-}" != "yes" ]]; then
  echo "deploy refused: market window 09:00-15:45 IST" >&2; exit 1
fi
sudo -u galadriel bash -lc "cd $REPO && git pull --ff-only && uv sync --locked"
sudo -u galadriel bash -lc "cd $REPO && set -a && . /etc/galadriel/env && set +a && .venv/bin/python tools/migrate.py apply"
install -m 644 "$REPO"/ops/systemd/galadriel-*.service "$REPO"/ops/systemd/galadriel-*.timer /etc/systemd/system/
install -m 644 "$REPO"/ops/caddy/Caddyfile /etc/caddy/Caddyfile
caddy validate --config /etc/caddy/Caddyfile >/dev/null
systemctl daemon-reload
systemctl enable --now galadriel-gateway.service galadriel-recorder.timer
systemctl restart galadriel-gateway.service
systemctl reload caddy
echo "deployed $(sudo -u galadriel git -C $REPO log --oneline -1)"
