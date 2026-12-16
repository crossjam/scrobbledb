#!/bin/sh
set -eu

PROJECT_DIR="/home/exedev/scrobbledb-exedev"
DATA_DIR="${XDG_DATA_HOME:-/home/exedev/.local/share}/dev.pirateninja.scrobbledb"
LOG_FILE="$DATA_DIR/scrobbledb-cron.log"
EASTERN_TZ="America/New_York"

# Cron runs in UTC. The paired UTC hours below cover both DST offsets; this
# guard selects exactly the 3:00 AM Eastern invocation. 3:00 exists on the
# spring-forward date; 2:00 does not.
[ "$(TZ="$EASTERN_TZ" date +%H)" = "03" ] || exit 0
[ "$(TZ="$EASTERN_TZ" date +%u)" = "7" ] || exit 0

mkdir -p "$DATA_DIR"
START_DATE=$(TZ="$EASTERN_TZ" date -d '14 days ago' '+%Y-%m-%d')
# Resolve midnight before formatting its offset: DST may change later that day.
SINCE=$(TZ="$EASTERN_TZ" date -d "$START_DATE 00:00:00" '+%Y-%m-%dT%H:%M:%S%:z')
UNTIL=$(TZ="$EASTERN_TZ" date '+%Y-%m-%dT%H:%M:%S%:z')

{
    printf '\n===== scrobbledb weekly reconcile: %s (%s) =====\n' \
        "$(date --iso-8601=seconds)" "$EASTERN_TZ"
    printf 'Add-only backfill window: %s to %s (end exclusive)\n' "$SINCE" "$UNTIL"
    exec "${UV_BIN:-/usr/local/bin/uv}" run --directory "$PROJECT_DIR" scrobbledb \
        --log-config "$DATA_DIR/loguru_config.toml" \
        reconcile \
        --database "$DATA_DIR/scrobbledb.db" \
        --auth "$DATA_DIR/auth.json" \
        --since-date "$SINCE" \
        --until-date "$UNTIL" \
        --add-only
} >>"$LOG_FILE" 2>&1
