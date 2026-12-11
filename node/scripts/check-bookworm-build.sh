#!/usr/bin/env bash
# CI check: the node package builds offline with Raspberry Pi OS Bookworm's build tools
# (python3-setuptools 66.1.1, python3-wheel 0.38.4), the way deploy-node / setup-pi install it.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
python3 -m venv "$T/tools"
"$T/tools/bin/pip" install -q "setuptools==66.1.1" "wheel==0.38.4"
mkdir "$T/src"
rsync -rlptL --exclude __pycache__ --exclude tests "$ROOT/node/mtf_node" "$ROOT/node/mtf_elm" "$ROOT/node/pyproject.toml" "$T/src/"
cp "$ROOT/VERSION" "$T/src/mtf_node/VERSION"
"$T/tools/bin/pip" install -q --no-index --no-build-isolation --no-deps "$T/src"
test "$("$T/tools/bin/mtf-node" version)" = "$(cat "$ROOT/VERSION")"
"$T/tools/bin/python" -I -c "import mtf_node.service, mtf_node.sources.synthetic, mtf_elm.driving_model"
echo "node package builds with setuptools 66.1.1 + wheel 0.38.4: OK"
