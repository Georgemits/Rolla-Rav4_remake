#!/usr/bin/env bash
# make dist: the release files in dist/
#   mikethefreak-telemetry-v<VERSION>.zip   source of the committed tree (git archive: no untracked
#                                           files, so no .env / config.toml / build output can slip in)
#   RELEASE_NOTES.md                        the CHANGELOG section of this version (release body)
#   mikethefreak-pi-v<VERSION>.img.xz(.sha256)  kept if already built (make image / image.yml)
#   MANIFEST.txt                            sha256 of every file in dist/
# then scans everything, zip contents included, for secrets; any hit fails the build.
#
# Usage: scripts/dist.sh                 build into $DIST_DIR (default dist/)
#        scripts/dist.sh --scan DIR      only the secrets scan of DIR (used by the tests)
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DIST="${DIST_DIR:-$ROOT/dist}"

# tskey- followed by a real-looking key; any PEM private key; secret files by name
KEY_RE='tskey-(auth|api|client)-[A-Za-z0-9]{6,}|-----BEGIN [A-Z ]*PRIVATE KEY-----'
NAME_RE='(^|/)(\.env|deploy\.toml|config\.toml|mikethefreak\.toml|[^/]*\.authkey|[^/]*\.key)$'

scan() {
  local dir="$1" bad=0 f tmp
  tmp="$(mktemp -d)"
  trap 'rm -rf "$tmp"' RETURN
  while IFS= read -r -d '' f; do
    case "$f" in
      *.img.xz) continue ;;  # the image is built in CI from this source; its rootfs holds no secrets
      *.zip)
        # unzip into temp files first: `unzip | grep -q` under pipefail turns an early match into
        # SIGPIPE for unzip, and the failed pipeline would read as "no secret"
        unzip -Z1 "$f" > "$tmp/names" || { echo "cannot list $f" >&2; bad=1; continue; }
        unzip -p "$f" > "$tmp/content" || { echo "cannot read $f" >&2; bad=1; continue; }
        if grep -Eq "$NAME_RE" "$tmp/names"; then
          echo "SECRET FILE in $(basename "$f"): $(grep -E "$NAME_RE" "$tmp/names" | head -3 | tr '\n' ' ')" >&2; bad=1
        fi
        if grep -aEq "$KEY_RE" "$tmp/content"; then
          echo "SECRET VALUE inside $(basename "$f") (tskey-/private key)" >&2; bad=1
        fi ;;
      *)
        if [[ "${f#"$dir"/}" =~ $NAME_RE ]]; then echo "SECRET FILE: $f" >&2; bad=1; fi
        if grep -aEq "$KEY_RE" "$f"; then echo "SECRET VALUE in $f" >&2; bad=1; fi ;;
    esac
  done < <(find "$dir" -type f -print0)
  return "$bad"
}

if [[ "${1:-}" == "--scan" ]]; then
  scan "$2" && echo "no secrets in $2"
  exit
fi

VERSION="$(tr -d '[:space:]' < "$ROOT/VERSION")"
NAME="mikethefreak-telemetry-v$VERSION"
cd "$ROOT"
if [[ -n "$(git status --porcelain)" ]]; then
  echo "note: uncommitted changes are NOT in the archive (it is built from HEAD $(git rev-parse --short HEAD))" >&2
fi
mkdir -p "$DIST"
# keep a built image; replace everything this script makes
rm -f "$DIST/$NAME.zip" "$DIST/RELEASE_NOTES.md" "$DIST/MANIFEST.txt"

git archive --format=zip --prefix="$NAME/" -o "$DIST/$NAME.zip" HEAD

# release notes: the "## [VERSION]" section of CHANGELOG.md
awk -v v="$VERSION" '
  $0 ~ "^## \\[" v "\\]" {on=1; print; next}
  on && /^## \[/ {exit}
  on {print}' CHANGELOG.md > "$DIST/RELEASE_NOTES.md"
if [[ ! -s "$DIST/RELEASE_NOTES.md" ]]; then
  echo "CHANGELOG.md has no section '## [$VERSION]'" >&2; exit 1
fi

scan "$DIST"

( cd "$DIST" && find . -type f ! -name MANIFEST.txt -printf '%P\n' | LC_ALL=C sort | xargs -d '\n' sha256sum ) > "$DIST/MANIFEST.txt"
echo "dist/ for v$VERSION:"
sed 's/^/  /' "$DIST/MANIFEST.txt"
