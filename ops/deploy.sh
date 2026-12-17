#!/usr/bin/env bash
# Deploy the current main to the VPS (run as root from the repo: sudo bash ops/deploy.sh).
# Refuses 09:00-15:45 IST (BUILD_PLAN rule 6). Phase 13 adds tagged releases, DAG validation and the web build.
set -euo pipefail
# The whole body is one brace group, read before it runs: `git pull` below rewrites this file, and bash
# otherwise reads a script as it goes (2026-12-03: a pulled-in timer was not enabled until a second run).
{
REPO=/home/galadriel/galadriel
now=$((10#$(TZ=Asia/Kolkata date +%H%M)))  # base 10: "0900" is not octal
dow=$(TZ=Asia/Kolkata date +%u)  # 6 = Saturday, 7 = Sunday: NSE is closed (owner 2026-12-06)
weekend=0
if (( dow >= 6 )) && ! systemctl is-active --quiet galadriel-recorder.service; then weekend=1; fi  # special session guard
if (( now >= 900 && now < 1545 )) && (( weekend == 0 )) && [[ "${FORCE_DEPLOY:-}" != "yes" ]]; then
  echo "deploy refused: market window 09:00-15:45 IST" >&2; exit 1
fi
sudo -u galadriel bash -lc "cd $REPO && git pull --ff-only && uv sync --locked"
sudo -u galadriel bash -lc "cd $REPO && set -a && . /etc/galadriel/env && set +a && .venv/bin/python tools/migrate.py apply"
sudo -u galadriel bash -lc "cd $REPO/web && npm ci --no-audit --no-fund --loglevel=error && npm run build >/dev/null"
install -m 644 "$REPO"/ops/systemd/galadriel-*.service "$REPO"/ops/systemd/galadriel-*.timer \
  "$REPO"/ops/systemd/galadriel-*.path /etc/systemd/system/
install -m 644 "$REPO"/ops/caddy/Caddyfile /etc/caddy/Caddyfile
caddy validate --config /etc/caddy/Caddyfile >/dev/null
systemctl daemon-reload
systemctl enable --now galadriel-gateway.service galadriel-recorder.timer galadriel-postsession.timer galadriel-live.timer galadriel-token.timer galadriel-agents.timer galadriel-refresh.path \
  galadriel-watchdog.timer galadriel-review.timer galadriel-edgelab.timer galadriel-archive.timer
systemctl restart galadriel-gateway.service
# a deploy during a session (FORCE_DEPLOY) restarts the live view on the new code; it catches up from the recording
if (( now >= 850 && now < 1545 && weekend == 0 )); then systemctl restart galadriel-live.service galadriel-agents.service; fi
systemctl reload caddy
echo "deployed $(sudo -u galadriel git -C $REPO log --oneline -1)"
exit 0
}
