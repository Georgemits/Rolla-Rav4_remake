#!/usr/bin/env bash
# Optional HTTPS mode: copy Caddy's root CA certificate to server/mikethefreak-ca.crt (next to .env), ready
# to AirDrop or e-mail to the iPhone. There: install the profile, then Settings → General → About →
# Certificate Trust Settings → enable full trust. See docs/CUSTOMIZE.md.
set -euo pipefail
. "$(dirname "$0")/lib.sh"
case "$(env_get MTF_HTTPS)" in 1|on|true|yes) ;; *) die "HTTPS mode is off: set MTF_HTTPS=1 in .env, then make up" ;; esac
out="$(dirname "$MTF_ENV_FILE")/mikethefreak-ca.crt"
# read it through the container: the data dir belongs to the container's user
for _ in $(seq 1 30); do
  if compose exec -T web cat /data/caddy/pki/authorities/local/root.crt > "$out.tmp" 2>/dev/null && [ -s "$out.tmp" ]; then
    mv "$out.tmp" "$out"
    echo "Root CA: $out"
    openssl x509 -in "$out" -noout -subject -enddate -fingerprint -sha256 2>/dev/null || true
    exit 0
  fi
  sleep 1
done
rm -f "$out.tmp"
die "no CA certificate yet (is the web container up? make ps)"
