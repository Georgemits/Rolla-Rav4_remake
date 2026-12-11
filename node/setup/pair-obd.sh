#!/bin/bash
# Pair the OBD adapter again (new adapter, or pairing lost): ignition on, adapter plugged in.
set -e
systemctl stop mtf-node
trap 'systemctl start mtf-node' EXIT
mtf-node pair --config /etc/mtf-node/config.toml
