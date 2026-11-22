#!/bin/sh
# Weekly ingestion (spec 001 · RF-6, D-20). The schedule comes from INGEST_SCHEDULE
# (cron syntax, UTC) and INGEST_ARGS adds arguments (e.g. "--size 20"). supercronic does
# not expand variables, so the crontab is written here.
set -eu
schedule="${INGEST_SCHEDULE:-0 3 * * 0}"
args="${INGEST_ARGS:-}"
crontab="/tmp/recsys.crontab"
printf '%s python -m recsys.ingest %s\n' "$schedule" "$args" > "$crontab"
echo "ingestion schedule: $schedule (UTC) $args"
exec supercronic -passthrough-logs "$crontab"
