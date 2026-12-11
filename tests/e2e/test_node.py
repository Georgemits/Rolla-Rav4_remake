"""S1: node ↔ ELM327 emulator (TCP and PTY): the real node process decodes, buffers and uploads
exactly what the emulator served. Upload target: a small real HTTP receiver with /ingest semantics."""
from __future__ import annotations

import json
import time

import jsonschema
import pytest
from referencing import Registry, Resource

from node.tests.helpers import Receiver
from tests.e2e.nodeharness import EmulatorProc, NodeProc, compare
from tests.e2e.stack import ROOT

CONTRACT = ROOT / "docs/contract"
_schemas = [json.loads(p.read_text()) for p in CONTRACT.glob("*.schema.json")]
INGEST = jsonschema.Draft202012Validator(
    json.loads((CONTRACT / "ingest.schema.json").read_text()),
    registry=Registry().with_resources((s["$id"].rsplit("/", 1)[-1], Resource.from_contents(s)) for s in _schemas))
NODE_STATUS = jsonschema.Draft202012Validator(json.loads((CONTRACT / "node-status.schema.json").read_text()))


@pytest.fixture
def rx():
    r = Receiver()
    yield r
    r.close()


def run_until_drained(emu, node, n):
    node.wait_samples(n)
    emu.fault("no-ecu")  # ignition off: sampling stops, the uplink drains the buffer
    return node.wait_drained()


def test_s1_tcp(rx):
    emu = EmulatorProc(faults=["dtc"])
    node = NodeProc({"mode": "tcp", "tcp_host": "127.0.0.1", "tcp_port": emu.tcp_port}, [rx.url], rx.token)
    try:
        st = run_until_drained(emu, node, 60)
        lost = compare(list(rx.rows.values()), emu.truth(), max_lost_per_field=1)
        assert len(rx.rows) == st["sampling"]["samples"] == st["uplink"]["accepted"]
        for body in rx.bodies:
            INGEST.validate(body)
            assert body["device"] == "mikethefreak-pi" and body["time_synced"] is True
        assert any(b.get("dtc") == ["P0171"] for b in rx.bodies)
        assert st["obd"]["adapter"].startswith("ELM327") and "0C" in st["obd"]["supported"]
        cli = node.cli_status()
        assert cli.returncode == 1, cli.stdout          # degraded: ECU silent
        assert any("ECU does not answer" in p for p in json.loads(cli.stdout)["problems"])
        # the same problem reaches the server as a health report (D-027) within a report tick (5 s), not a minute
        end = time.time() + 12
        while time.time() < end and not any("ECU does not answer" in p for r in rx.reports for p in r["problems"]):
            time.sleep(0.5)
        assert any("ECU does not answer" in p for r in rx.reports for p in r["problems"]), rx.reports
        for r in rx.reports:
            NODE_STATUS.validate(r)
        emu.fault("no-ecu", on=False)                     # ignition on again: sampling resumes
        node.wait_samples(st["sampling"]["samples"] + 10)
        assert lost["rpm"] <= 1
    finally:
        node.stop()
        emu.stop()


def test_s1_pty_with_kill_dash_nine(rx):
    emu = EmulatorProc(pty=True)
    node = NodeProc({"mode": "serial", "serial_port": str(emu.pty_link), "baudrate": 38400}, [rx.url], rx.token)
    try:
        node.wait_samples(30)
        node.kill()                                       # power cut, no clean shutdown
        first_run = json.loads(node.status_file.read_text())["sampling"]["samples"]  # last status (≤ 2 s old)
        node.start()
        node.wait_samples(30)                             # counter restarts with the process
        st = run_until_drained(emu, node, 40)
        compare(list(rx.rows.values()), emu.truth(), max_lost_per_field=2)
        # the status file lags ≤ 2 s behind the killed process: it sampled at least first_run rows
        assert len(rx.rows) >= first_run + st["sampling"]["samples"]
    finally:
        node.stop()
        emu.stop()


def test_s1_upload_waits_for_server(rx):
    """Server unreachable at start: samples are buffered, then all arrive once it is up."""
    emu = EmulatorProc()
    real_url = rx.url
    rx.close()
    node = NodeProc({"mode": "tcp", "tcp_host": "127.0.0.1", "tcp_port": emu.tcp_port}, [real_url], rx.token)
    try:
        st = node.wait_samples(20)
        assert st["uplink"]["last_ok_ms"] is None and st["buffer"]["depth"] > 0
        port = int(real_url.rsplit(":", 1)[1].split("/")[0])
        rx2 = Receiver(port=port)
        try:
            st = run_until_drained(emu, node, st["sampling"]["samples"] + 5)
            compare(list(rx2.rows.values()), emu.truth(), max_lost_per_field=1)
            assert len(rx2.rows) == st["sampling"]["samples"]
        finally:
            rx2.close()
    finally:
        node.stop()
        emu.stop()
