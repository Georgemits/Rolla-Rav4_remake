#!/usr/bin/env bash
# Update the node code on the Pi over Tailscale SSH (the update path):
#   make deploy-node HOST=mikethefreak-pi
# maintenance mode (rw) → rsync → pip install into the venv → restart → health check → back to read-only.
# The read-only root is switched with `mtf-maint rw|ro`; on a Pi without it the steps are skipped.
# Overrides for tests: MTF_SSH, MTF_RSYNC.
set -euo pipefail
HOST="${1:-${HOST:-}}"
[[ -n "$HOST" ]] || { echo "usage: deploy-node.sh HOST   (e.g. make deploy-node HOST=mikethefreak-pi)" >&2; exit 2; }
SSH="${MTF_SSH:-ssh}"
RSYNC="${MTF_RSYNC:-rsync}"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
SRC=/opt/mtf-node/src
VENV=/opt/mtf-node/venv

remote() { "$SSH" -o BatchMode=yes "$HOST" "$@"; }

echo "==> $HOST: checking access"
remote true
echo "==> maintenance mode (read-write)"
remote 'if command -v mtf-maint >/dev/null; then sudo mtf-maint rw; else echo "(no mtf-maint: root is writable)"; fi'
back_to_ro() {
  echo "==> back to read-only"
  remote 'if command -v mtf-maint >/dev/null; then sudo mtf-maint ro; fi' || echo "WARNING: could not leave maintenance mode" >&2
}
trap back_to_ro EXIT

echo "==> copying code"
remote "sudo mkdir -p $SRC && sudo chown \$(id -u) $SRC"
# -L: mtf_elm/*.py are symlinks to sim/elm327 in the repo; the Pi gets real files.
"$RSYNC" -rlptL --delete --exclude __pycache__ --exclude tests --exclude '*.pyc' \
  "$ROOT/node/mtf_node" "$ROOT/node/mtf_elm" "$ROOT/node/pyproject.toml" "$ROOT/node/systemd" "$HOST:$SRC/"
"$RSYNC" -rlpt "$ROOT/VERSION" "$HOST:$SRC/mtf_node/VERSION"

echo "==> installing into the venv, restarting"
# Offline install (no index, no build isolation): setuptools comes from the OS (python3-setuptools).
remote "set -e; [ -x $VENV/bin/python ] || sudo python3 -m venv --system-site-packages $VENV; \
  sudo $VENV/bin/pip install --quiet --no-index --no-build-isolation --no-deps --force-reinstall $SRC; \
  sudo ln -sf $VENV/bin/mtf-node /usr/local/bin/mtf-node; \
  sudo install -m 0644 $SRC/systemd/mtf-node.service /etc/systemd/system/mtf-node.service; \
  sudo systemctl daemon-reload; sudo systemctl enable mtf-node; sudo systemctl restart mtf-node"

echo "==> health"
remote 'sleep 8; mtf-node version; mtf-node status' || echo "(status not OK yet: see above; ignition off is normal)"
