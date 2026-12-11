#!/usr/bin/env bash
# Restore a backup made by backup.sh. Replaces the current database contents.
# Usage: server/scripts/restore.sh FILE [--yes]
set -euo pipefail
. "$(dirname "$0")/lib.sh"
FILE="${1:-}"; [ -f "$FILE" ] || die "usage: restore.sh FILE.dump [--yes]"
if [ "${2:-}" != "--yes" ]; then
  read -r -p "Replace the database with $FILE? [y/N] " ans
  [ "$ans" = "y" ] || [ "$ans" = "Y" ] || { echo "aborted"; exit 1; }
fi
compose stop api worker
compose exec -T db psql -U mtf -d postgres -qc "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname='mtf' AND pid <> pg_backend_pid()" >/dev/null
compose exec -T db psql -U mtf -d postgres -qc "DROP DATABASE IF EXISTS mtf" -c "CREATE DATABASE mtf"
compose exec -T db psql -U mtf -d mtf -qc "CREATE EXTENSION IF NOT EXISTS timescaledb" -c "SELECT timescaledb_pre_restore()" >/dev/null
compose exec -T db pg_restore -U mtf -d mtf --no-owner < "$FILE" || echo "pg_restore reported warnings (TimescaleDB catalog notices are expected)"
compose exec -T db psql -U mtf -d mtf -qc "SELECT timescaledb_post_restore()" >/dev/null
compose start api worker
echo "restored $FILE"
