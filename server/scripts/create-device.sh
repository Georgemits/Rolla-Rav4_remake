#!/usr/bin/env bash
# Create a device (the Pi) and print its ingest token ONCE. Only the sha256 is stored.
# Usage: server/scripts/create-device.sh [NAME]   (default: mikethefreak-pi)
set -euo pipefail
. "$(dirname "$0")/lib.sh"
NAME="${1:-mikethefreak-pi}"
[[ "$NAME" =~ ^[A-Za-z0-9._-]{1,64}$ ]] || die "device name may contain only letters, digits, . _ -"
TOKEN="$(openssl rand -hex 32 2>/dev/null || python3 -c 'import secrets;print(secrets.token_hex(32))')"
HASH="$(printf '%s' "$TOKEN" | sha256sum | cut -d' ' -f1)"
if ! out="$(psql_db -c "INSERT INTO devices(name, token_sha256) VALUES ('$NAME', '$HASH') RETURNING id" 2>&1)"; then
  case "$out" in *duplicate*) die "device '$NAME' exists already; use rotate-token.sh $NAME" ;; esac
  die "$out"
fi
echo "device: $NAME"
echo "token:  $TOKEN"
echo "Put the token in mikethefreak.toml ([server] token = ...). It is not stored and is shown only now."
