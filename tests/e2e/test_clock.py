"""S4: the node boots with a wrong wall clock (2 days behind, still "plausible") and no sync;
later chrony syncs (the clock steps). Samples taken before the sync must land in the DB at the
real time they were taken (rebased from monotonic time), none at the wrong time."""
from __future__ import annotations

import sqlite3
import time

from tests.e2e.nodeharness import EmulatorProc, NodeProc, compare, db_samples, wait_for

SKEW_S = -2 * 86_400


def test_s4_unsynced_clock_then_sync_rebases(live_stack, tmp_path):
    stack = live_stack
    token = stack.create_device()
    sync = tmp_path / "synced"
    sync.write_text("no\n")
    emu = EmulatorProc()
    node = NodeProc({"mode": "tcp", "tcp_host": "127.0.0.1", "tcp_port": emu.tcp_port},
                    [stack.ingest + "/ingest"], token, sync_probe=f"file:{sync}", skew_s=SKEW_S)
    try:
        st = node.wait_samples(40)
        rounds = st["uplink"]["rounds"]
        st = wait_for(lambda: (s := node.status())["uplink"]["rounds"] >= rounds + 2 and s, 30,
                      "two more uplink rounds (which must send nothing)")
        assert st["clock"]["synced"] is False and st["buffer"]["waiting_for_clock"] >= 40
        assert db_samples(stack) == [], "unsynced samples of the current boot must wait for the clock"
        # the skew is real: the buffered rows carry the wrong wall time and synced = 0
        with sqlite3.connect(node.tmp / "data" / "buffer.db") as db:
            ts_max, n_synced = db.execute("SELECT max(ts), sum(synced) FROM samples").fetchone()
        assert abs(ts_max - (time.time() + SKEW_S) * 1000) < 60_000 and n_synced == 0
        # chrony syncs: the wall clock steps to the right time and the probe says yes
        node.skew_file.write_text("0")
        sync.write_text("yes\n")
        synced_at = int(time.time() * 1000)
        node.wait_samples(st["sampling"]["samples"] + 30)
        emu.fault("no-ecu")
        st = node.wait_drained()
        assert st["clock"]["synced"] is True
        rows = db_samples(stack)
        assert len(rows) == st["sampling"]["samples"]
        assert all(r["time_synced"] for r in rows)
        # strict: every sample ts is within 3 s after the moment the emulator served its values
        compare(rows, emu.truth(), max_lost_per_field=1)
        before_sync = [r for r in rows if r["ts"] < synced_at]
        assert len(before_sync) >= 40
        now = time.time() * 1000
        assert all(abs(r["ts"] - now) < 600_000 for r in rows), "a sample kept the skewed time"
    finally:
        node.stop()
        emu.stop()
