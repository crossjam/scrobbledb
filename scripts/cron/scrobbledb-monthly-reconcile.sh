#!/bin/sh
set -eu

PROJECT_DIR="/home/exedev/scrobbledb-exedev"
DATA_DIR="${XDG_DATA_HOME:-/home/exedev/.local/share}/dev.pirateninja.scrobbledb"
LOG_FILE="$DATA_DIR/scrobbledb-cron.log"
EASTERN_TZ="America/New_York"

# Cron runs in UTC. These UTC hours correspond to 4:00 AM Eastern year-round.
[ "$(TZ="$EASTERN_TZ" date +%H)" = "04" ] || exit 0
[ "$(TZ="$EASTERN_TZ" date +%-d)" = "1" ] || exit 0

mkdir -p "$DATA_DIR"
THIS_MONTH=$(TZ="$EASTERN_TZ" date '+%Y-%m-01')
PREVIOUS_MONTH=$(TZ="$EASTERN_TZ" date -d "$THIS_MONTH -1 day" '+%Y-%m-01')
SINCE=$(TZ="$EASTERN_TZ" date -d "$PREVIOUS_MONTH 00:00:00" '+%Y-%m-%dT%H:%M:%S%:z')
UNTIL=$(TZ="$EASTERN_TZ" date -d "$THIS_MONTH 00:00:00" '+%Y-%m-%dT%H:%M:%S%:z')

{
    printf '\n===== scrobbledb monthly reconcile: %s (%s) =====\n' \
        "$(date --iso-8601=seconds)" "$EASTERN_TZ"
    printf 'Full previous-month window: %s to %s (end exclusive)\n' "$SINCE" "$UNTIL"
    exec /usr/local/bin/uv run --directory "$PROJECT_DIR" scrobbledb \
        --log-config "$DATA_DIR/loguru_config.toml" \
        reconcile \
        --database "$DATA_DIR/scrobbledb.db" \
        --auth "$DATA_DIR/auth.json" \
        --since-date "$SINCE" \
        --until-date "$UNTIL"
} >>"$LOG_FILE" 2>&1
