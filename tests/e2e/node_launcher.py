"""Runs `mtf-node` exactly as installed, except that the wall clock can be skewed from a file
(S4: a Pi that booted with a wrong clock). Part B only: the node itself has no such hook.

    MTF_TEST_SKEW_FILE=/tmp/skew python3 tests/e2e/node_launcher.py run --config cfg.toml

The file holds seconds to add to time.time(); the test writes 0 there when "chrony syncs".
"""
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
skew_file = os.environ.get("MTF_TEST_SKEW_FILE")
if skew_file:
    _real = time.time

    def _skewed() -> float:
        try:
            return _real() + float(Path(skew_file).read_text() or 0)
        except (OSError, ValueError):
            return _real()

    time.time = _skewed  # before mtf_node is imported: Clock binds time.time as its default

sys.path[:0] = [str(ROOT / "node")]
from mtf_node.cli import main  # noqa: E402

sys.exit(main())
