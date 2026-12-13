#!/usr/bin/env bash
# Whole-system replays of recorded sessions (tools/agents_replay.py), two at a time (the VPS has 2 CPUs).
#   sudo bash ops/agents_replays.sh 2026-12-03 2026-12-04 2026-12-07 2026-12-08
# Each day runs as the galadriel user in its own temporary state directory (recordings and the cache linked
# read-only from the live state dir), so the live agents' book, journal and spend are never touched and nothing
# is written to the database. Results: /var/lib/galadriel/replays/<day>.json and <day>.signals.json.
# The previous architecture's signals files are moved (not deleted) to signals/archive-<stamp>/ when the
# replays have finished; the new <day>.signals.json files take their place.
# HISTORY=<dir> (optional): the signals files the trade-quality model learns from (only days before each replayed day).
set -euo pipefail
LIVE=/var/lib/galadriel
REPO=/home/galadriel/galadriel
OUT=$LIVE/replays
install -d -o galadriel -g galadriel "$OUT"
run_day() {
  local day=$1 sd=/tmp/agents-replay-$1
  rm -rf "$sd"
  install -d -o galadriel -g galadriel "$sd"
  ln -s "$LIVE/recordings" "$sd/recordings"
  [ -d "$LIVE/cache" ] && ln -s "$LIVE/cache" "$sd/cache"
  # the measured gamma regime's calibration (a COPY: replay scoring never writes the production file)
  if [ -f "$LIVE/agents/gamma_calibration.json" ]; then
    install -d -o galadriel -g galadriel "$sd/agents"
    install -o galadriel -g galadriel -m 644 "$LIVE/agents/gamma_calibration.json" "$sd/agents/gamma_calibration.json"
  fi
  if [ -f "$LIVE/agents/learned_values.json" ]; then  # the learned day-context factors (a COPY, never written back)
    install -d -o galadriel -g galadriel "$sd/agents"
    install -o galadriel -g galadriel -m 644 "$LIVE/agents/learned_values.json" "$sd/agents/learned_values.json"
  fi
  sudo -u galadriel bash -lc "cd $REPO && set -a && . /etc/galadriel/env && set +a && \
    GALADRIEL_STATE_DIR=$sd GALADRIEL_TELEGRAM_OFF=1 GALADRIEL_HISTORY_SIGNALS_DIR=${HISTORY:-$LIVE/signals} \
    .venv/bin/python -m tools.agents_replay $day $OUT" \
    > "$OUT/$day.log" 2>&1 && echo "$day done" || echo "$day FAILED (see $OUT/$day.log)"
}
pids=()
for day in "$@"; do
  run_day "$day" &
  pids+=($!)
  if [ ${#pids[@]} -ge 2 ]; then wait "${pids[0]}"; pids=("${pids[@]:1}"); fi
done
wait
stamp=$(date +%Y%m%d-%H%M)
install -d -o galadriel -g galadriel "$LIVE/signals/archive-$stamp"
for day in "$@"; do
  if [ -s "$OUT/$day.signals.json" ] && [ -s "$OUT/$day.json" ]; then
    f=$LIVE/signals/$day.json
    # the previous architecture's file is archived; an earlier replay's own file is simply replaced
    if [ -f "$f" ] && ! grep -q '"architecture": "orchestrator"' "$f" && [ "$(cat "$f")" != "[]" ]; then
      mv "$f" "$LIVE/signals/archive-$stamp/"
    fi
    install -o galadriel -g galadriel -m 644 "$OUT/$day.signals.json" "$LIVE/signals/$day.json"
  fi
done
# every other day's old-architecture signals move to the archive too (owner: remove the previous tests)
install -d -o galadriel -g galadriel "$OUT/superseded"
# Never a live paper / live session's record (audit 2026-12-14: the sweep would have moved a live day's trades off the
# chart): only days before live paper trading began (2026-12-14) are swept, and never today.
today=$(TZ=Asia/Kolkata date +%F)
find "$LIVE/signals" -maxdepth 1 -name '20*.json' | while read -r f; do
  d=$(basename "$f" .json); case " $* " in *" $d "*) continue;; esac
  if [[ "$d" > "2026-12-13" || "$d" == "$today" ]]; then continue; fi
  if grep -q '"architecture": "orchestrator"' "$f" || [ "$(cat "$f")" = "[]" ]; then
    mv "$f" "$OUT/superseded/"  # an earlier replay's own output (not the previous architecture's record)
  else
    mv "$f" "$LIVE/signals/archive-$stamp/"
  fi
done
rmdir "$LIVE/signals/archive-$stamp" 2>/dev/null || true  # nothing was left to archive
ls -l "$OUT" "$LIVE/signals"
