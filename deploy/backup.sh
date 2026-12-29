#!/bin/sh
# Dump the database to /backups. `backup.sh` runs once, `backup.sh loop` runs daily.
set -eu
umask 077
DIR="${BACKUP_DIR:-/backups}"

run() {
    target="$DIR/impulso-$(date -u +%Y%m%dT%H%M%SZ).dump"
    # Fixed name: the next run overwrites whatever a failed one left behind.
    partial="$DIR/in-progress.partial"
    # A failed dump must never look like a good one: write aside, check, then rename.
    pg_dump --format=custom --file="$partial" || return 1
    pg_restore --list "$partial" >/dev/null || return 1
    mv "$partial" "$target" || return 1
    echo "backup ok: $target"
    # Only prune after a good backup, so an outage never deletes the last ones.
    find "$DIR" -name 'impulso-*.dump' -mtime "+${BACKUP_KEEP_DAYS:-30}" -delete
}

if [ "${1:-}" = "loop" ]; then
    while true; do
        run || echo "backup FAILED" >&2
        sleep 86400
    done
fi
run
