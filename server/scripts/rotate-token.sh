#!/usr/bin/env bash
# Replace a device's token; the old one stops working immediately. Prints the new token once.
# Usage: server/scripts/rotate-token.sh [NAME]
set -euo pipefail
. "$(dirname "$0")/lib.sh"
NAME="${1:-mikethefreak-pi}"
[[ "$NAME" =~ ^[A-Za-z0-9._-]{1,64}$ ]] || die "bad device name"
TOKEN="$(openssl rand -hex 32 2>/dev/null || python3 -c 'import secrets;print(secrets.token_hex(32))')"
HASH="$(printf '%s' "$TOKEN" | sha256sum | cut -d' ' -f1)"
n="$(psql_db -c "WITH u AS (UPDATE devices SET token_sha256 = '$HASH' WHERE name = '$NAME' RETURNING 1) SELECT count(*) FROM u")"
[ "$n" = "1" ] || die "no device named '$NAME'"
echo "device: $NAME"
echo "token:  $TOKEN"
echo "Update /etc/mtf-node/config.toml on the Pi (or mikethefreak.toml before first boot)."
