#!/bin/sh
set -u

INTERVAL="${INTERVAL:-3600}"
SLEEP_PID=""

shutdown() {
    echo "[$(date -u +%FT%TZ)] Signal received, shutting down..."
    [ -n "$SLEEP_PID" ] && kill "$SLEEP_PID" 2>/dev/null || true
    exit 0
}
trap shutdown TERM INT

while true; do
    echo "[$(date -u +%FT%TZ)] Running: uv run $*"
    uv run --no-sync "$@" || echo "[$(date -u +%FT%TZ)] Command failed (exit $?)"

    echo "[$(date -u +%FT%TZ)] Sleeping ${INTERVAL}s"
    sleep "$INTERVAL" &
    SLEEP_PID=$!
    wait "$SLEEP_PID"
done
