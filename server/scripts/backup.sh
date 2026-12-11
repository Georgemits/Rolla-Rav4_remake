#!/usr/bin/env bash
# Database backup: pg_dump (custom format) into ${DATA_DIR}/backups, keeps the newest KEEP (default 14).
# Usage: server/scripts/backup.sh            (make backup)
#
# Off-site copy with restic (example, not run automatically):
#   export RESTIC_REPOSITORY=sftp:backup@nas:/restic/mikethefreak RESTIC_PASSWORD_FILE=/root/.restic-pass
#   restic backup /srv/mikethefreak/backups && restic forget --keep-daily 14 --keep-weekly 8 --prune
set -euo pipefail
. "$(dirname "$0")/lib.sh"
KEEP="${KEEP:-14}"
DATA_DIR="$(env_get DATA_DIR)"
[ -d "$DATA_DIR/backups" ] || die "$DATA_DIR/backups missing: run make init"
out="$DATA_DIR/backups/mtf-$(date -u +%Y%m%d-%H%M%S).dump"
compose exec -T db pg_dump -U mtf -d mtf -Fc > "$out.part"
[ -s "$out.part" ] || die "pg_dump produced nothing"
mv "$out.part" "$out"
echo "backup: $out ($(du -h "$out" | cut -f1))"
ls -1t "$DATA_DIR"/backups/mtf-*.dump | tail -n +$((KEEP + 1)) | xargs -r rm -f
