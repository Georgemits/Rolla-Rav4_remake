#!/usr/bin/env bash
# Builds dist/mikethefreak-pi-v<VERSION>.img.xz (+ .sha256) with pi-gen in Docker.
#   node/image/build.sh                    full build (privileged Docker + arm64 binfmt, ~1 h, ~25 GB)
#   node/image/build.sh --prepare-only DIR assemble the pi-gen tree only (used by the tests)
# Where the local machine cannot run it, .github/workflows/image.yml does (DECISIONS D-018).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PIGEN_REPO=https://github.com/RPi-Distro/pi-gen.git
PIGEN_REF=2026-12-10-raspios-bookworm-arm64
PIGEN_COMMIT=ed270be6b116314973d34ba01715c8e7a700a24e
VERSION="$(cat "$ROOT/VERSION")"
WORK="${MTF_IMAGE_WORK:-$ROOT/build/pi-gen}"
PREPARE_ONLY=0
if [[ "${1:-}" == "--prepare-only" ]]; then PREPARE_ONLY=1; WORK="$2"; fi

echo "==> pi-gen $PIGEN_REF ($PIGEN_COMMIT) in $WORK"
rm -rf "$WORK"
git clone --quiet --depth 1 --branch "$PIGEN_REF" "$PIGEN_REPO" "$WORK"
got="$(git -C "$WORK" rev-parse HEAD)"
[[ "$got" == "$PIGEN_COMMIT" ]] || { echo "pi-gen tag $PIGEN_REF moved: $got != $PIGEN_COMMIT" >&2; exit 1; }

cp "$ROOT/node/image/config" "$WORK/config"
echo "FIRST_USER_PASS=$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')" >> "$WORK/config"
cp -a "$ROOT/node/image/stage-mtf" "$WORK/stage-mtf"
touch "$WORK/stage2/SKIP_IMAGES"
repo="$WORK/stage-mtf/00-mtf/files/repo"
mkdir -p "$repo"
# -L turns the mtf_elm symlinks (into sim/elm327) into real files; tests and caches stay out.
rsync -rlptL --exclude __pycache__ --exclude tests --exclude '*.pyc' --exclude conftest.py \
  "$ROOT/node" "$repo/"
cp "$ROOT/VERSION" "$repo/VERSION"
[[ $PREPARE_ONLY -eq 1 ]] && { echo "prepared $WORK"; exit 0; }

echo "==> building (this takes a while)"
(cd "$WORK" && ./build-docker.sh)
mkdir -p "$ROOT/dist"
img="$(ls "$WORK"/deploy/*mikethefreak-pi.img.xz | head -1)"
out="$ROOT/dist/mikethefreak-pi-v$VERSION.img.xz"
cp "$img" "$out"
(cd "$ROOT/dist" && sha256sum "$(basename "$out")" > "$(basename "$out").sha256")
ls -l "$out" "$out.sha256"
