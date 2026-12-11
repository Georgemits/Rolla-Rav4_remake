"""S3: uplink cut for N minutes (TCP proxy in front of the ingest port) while the node keeps
sampling: afterwards no sample lost, none duplicated, all in order and at the right time."""
from __future__ import annotations

import os
import time

from tests.e2e.nodeharness import EmulatorProc, NodeProc, Proxy, compare, db_samples, wait_for

OUTAGE_S = float(os.environ.get("MTF_OUTAGE_S", "60"))


def test_s3_outage_no_loss_no_duplicates(live_stack):
    stack = live_stack
    token = stack.create_device()
    emu = EmulatorProc()
    proxy = Proxy("127.0.0.1", stack.ingest_port)
    node = NodeProc({"mode": "tcp", "tcp_host": "127.0.0.1", "tcp_port": emu.tcp_port}, [proxy.url], token)
    try:
        node.wait_samples(20)
        wait_for(lambda: len(db_samples(stack)) >= 10, 60, "uploads before the outage")
        proxy.cut()
        cut_at = int(time.time() * 1000)
        # the next uplink attempts hit the cut proxy (an in-flight request has finished by then)
        wait_for(lambda: proxy.attempts_while_cut >= 1, 30, "an upload attempt during the outage")
        before = len(db_samples(stack))
        time.sleep(OUTAGE_S)
        st = node.status()
        assert len(db_samples(stack)) == before, "data got through while the uplink was cut"
        assert st["buffer"]["depth"] > OUTAGE_S, "the node did not keep sampling into its buffer"
        assert st["uplink"]["last_error"] and proxy.attempts_while_cut >= 3
        restore_at = int(time.time() * 1000)
        proxy.restore()
        node.wait_samples(st["sampling"]["samples"] + 20)
        emu.fault("no-ecu")
        st = node.wait_drained(timeout=180)
        rows = db_samples(stack)
        compare(rows, emu.truth(), max_lost_per_field=1)
        assert len(rows) == st["sampling"]["samples"], "lost or extra samples"
        held = [r for r in rows if cut_at + 3000 < r["ts"] < restore_at]
        assert len(held) > OUTAGE_S and all(r["rx"] >= restore_at for r in held)
    finally:
        node.stop()
        proxy.close()
        emu.stop()
