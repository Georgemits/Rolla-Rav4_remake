"""S2: full stack. Emulator → real node → Caddy ingest port → api → TimescaleDB → worker.
The DB must hold exactly the values the emulator served, at the times it served them.
(Faults, evaluations and notifications: tests/e2e/test_rules.py.)"""
from __future__ import annotations

import httpx

from tests.e2e.nodeharness import EmulatorProc, NodeProc, compare, db_samples, wait_for


def test_s2_db_equals_emulator_truth(live_stack):
    stack = live_stack
    token = stack.create_device()
    emu = EmulatorProc(faults=["dtc"])
    node = NodeProc({"mode": "tcp", "tcp_host": "127.0.0.1", "tcp_port": emu.tcp_port},
                    [stack.ingest + "/ingest"], token)
    try:
        node.wait_samples(80)
        emu.fault("no-ecu")
        st = node.wait_drained()
        rows = db_samples(stack)
        compare(rows, emu.truth(), max_lost_per_field=1)
        assert len(rows) == st["sampling"]["samples"] == st["uplink"]["accepted"]
        assert all(r["time_synced"] and r["boot_id"] == st["clock"]["boot_id"] for r in rows)
        # the DTC read at trip start reached the DB
        assert stack.psql("SELECT string_agg(code, ',') FROM dtc_events") == "P0171"
        # the worker turns the drive into a trip covering every sample, visible through the UI port
        wait_for(lambda: stack.psql("SELECT coalesce(sum(sample_count), 0) FROM trips") == str(len(rows)), 120,
                 "worker trip covering every sample")
        trips = httpx.get(stack.ui + "/api/trips", timeout=10).json()["trips"]
        assert sum(t["sample_count"] for t in trips) == len(rows)
        trip = trips[0]
        pts = httpx.get(f"{stack.ui}/api/trips/{trip['id']}/samples", params={"resolution": "raw"},
                        timeout=10).json()
        assert pts["ts"] == [r["ts"] for r in rows] and pts["rpm"] == [r["rpm"] for r in rows]
    finally:
        node.stop()
        emu.stop()
