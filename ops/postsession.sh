#!/usr/bin/env bash
# Post-session jobs (BUILD_PLAN 4.4, 6): archive today's book through the Orderbook Desk, then copy every
# finished recording off the server. Run by galadriel-postsession.timer as user galadriel.
# A holiday (no manifest) skips the archive. A missing S3 env skips the upload with a warning instead of
# failing the archive. Local recordings are never deleted here.
set -uo pipefail
REC=${GALADRIEL_STATE_DIR:-/var/lib/galadriel}/recordings
today=$(TZ=Asia/Kolkata date +%F)
rc=0
if [[ -f "$REC/$today/manifest.json" ]]; then
  .venv/bin/python tools/ob_archive.py "$REC/$today" || rc=1
  # 5.3 calibration tables (ER by time of day, ATR, u9 moves, trend LR/hazard) from the stored candles
  .venv/bin/python tools/derive_archive.py --tables --json /tmp/derive_tables.json >/dev/null || rc=1
else
  echo "postsession: no finished recording for $today (holiday or recorder down); archive skipped"
fi
if [[ -n "${RECORDINGS_S3_BUCKET:-}" ]]; then
  .venv/bin/python tools/upload_recordings.py || rc=1
else
  echo "postsession: RECORDINGS_S3_* not set in /etc/galadriel/env; off-server copy skipped" >&2
fi
exit $rc
