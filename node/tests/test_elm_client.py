"""S0: Elm327Client and transports against the real ELM327 emulator (real TCP socket, real PTY)."""
import asyncio

import pytest
from mtf_elm import protocol as P
from mtf_node.elm import ClearDtcRefused, Elm327Client, ElmTimeout
from mtf_node.transports import SerialTransport, TcpTransport, sdp_channel

from node.tests.helpers import emulator


class Recording(TcpTransport):
    """The real TCP transport, also remembering what was written (to check the init sequence)."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.sent = []

    async def write(self, data):
        self.sent.append(data.decode().strip())
        await super().write(data)


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 60))


def test_init_sequence_and_supported_pids_over_tcp():
    async def go():
        async with emulator(has_maf=False) as emu:
            t = Recording("127.0.0.1", emu.port)
            c = Elm327Client(t, protocol="3")
            await c.connect()
            assert t.sent[:8] == ["ATZ", "ATE0", "ATL0", "ATS0", "ATH0", "ATSP3", "ATAT1", "0100"]
            assert t.sent[8] == "0120" and "0140" not in t.sent  # 0120 says no PIDs beyond 20
            assert c.adapter == "ELM327 v2.1"
            assert {0x04, 0x05, 0x0C, 0x0D, 0x11, 0x1F} <= c.supported and 0x10 not in c.supported
            assert c.pollable([0x0C, 0x10, 0x0D]) == [0x0C, 0x0D]
            await c.close()
    run(go())


def test_values_match_emulator_ground_truth():
    async def go():
        async with emulator() as emu:
            c = Elm327Client(TcpTransport("127.0.0.1", emu.port))
            await c.connect()
            got = []
            for pid in (0x0C, 0x0D, 0x05, 0x0F, 0x11, 0x04, 0x0B, 0x06, 0x07, 0x10, 0x1F):
                got.append((P.PIDS[pid].field, await c.query(pid)))
            got.append(("battery_v", await c.voltage()))
            truth = [(t.field, t.value) for t in emu.ecu.truth]
            assert got == truth
            await c.close()
    run(go())


def test_pty_transport_end_to_end():
    async def go():
        async with emulator(pty=True) as emu:
            c = Elm327Client(SerialTransport(emu.pty_path, 38400))
            await c.connect()
            rpm = await c.query(0x0C)
            assert rpm == emu.ecu.truth[-1].value and 500 < rpm < 1500
            await c.close()
    run(go())


def test_pid_disabled_after_5_consecutive_no_data():
    async def go():
        async with emulator(has_maf=False) as emu:
            c = Elm327Client(TcpTransport("127.0.0.1", emu.port))
            await c.connect()
            for _ in range(4):
                assert await c.query(0x10) is None
                assert 0x10 not in c.disabled
            assert await c.query(0x10) is None
            assert 0x10 in c.disabled
            assert c.pollable([0x10, 0x0C]) == [0x0C]
            await c.close()
    run(go())


def test_no_data_counter_resets_on_success():
    async def go():
        async with emulator() as emu:
            c = Elm327Client(TcpTransport("127.0.0.1", emu.port))
            await c.connect()
            c.no_data[0x0C] = 4
            assert await c.query(0x0C) is not None
            assert c.no_data[0x0C] == 0 and 0x0C not in c.disabled
            await c.close()
    run(go())


def test_timeout_then_resync_keeps_replies_aligned():
    async def go():
        async with emulator() as emu:
            c = Elm327Client(TcpTransport("127.0.0.1", emu.port), timeout=0.5)
            await c.connect()
            emu.ecu.faults.on("slow")
            with pytest.raises(ElmTimeout):
                await c.query(0x0D)          # reply takes 1.0–1.5 s
            emu.ecu.faults.off("slow")
            # the late 010D reply was drained: the next answer belongs to the next question
            assert await c.query(0x0C) > 300
            assert await c.voltage() > 12
            await c.close()
    run(go())


def test_garbled_reply_raises_value_error_and_client_continues():
    async def go():
        async with emulator() as emu:
            c = Elm327Client(TcpTransport("127.0.0.1", emu.port))
            await c.connect()
            emu.ecu.faults.on("garbled")
            bad = 0
            for _ in range(40):
                try:
                    await c.query(0x0C)
                except ValueError:
                    bad += 1
            assert bad > 2
            emu.ecu.faults.off("garbled")
            assert await c.query(0x0C) is not None
            await c.close()
    run(go())


def test_ignition_off_is_bus_error():
    async def go():
        async with emulator(faults=["no-ecu"]) as emu:
            c = Elm327Client(TcpTransport("127.0.0.1", emu.port))
            with pytest.raises(P.BusError):
                await c.connect()  # 0100 → BUS INIT: ...ERROR
            assert not c.connected
    run(go())


def test_dropped_connection_raises_connection_error():
    async def go():
        async with emulator() as emu:
            c = Elm327Client(TcpTransport("127.0.0.1", emu.port))
            await c.connect()
            emu.ecu.faults.on("drop")
            with pytest.raises(ConnectionError):
                await c.query(0x0C)
            assert not c.connected
            await c.close()
            await c.connect()  # reconnect works
            assert await c.query(0x0C) is not None
            await c.close()
    run(go())


def test_dtcs_and_mode04_refused_by_default():
    async def go():
        async with emulator(faults=["dtc"]) as emu:
            t = Recording("127.0.0.1", emu.port)
            c = Elm327Client(t)
            await c.connect()
            assert await c.dtcs() == ["P0171"]
            with pytest.raises(ClearDtcRefused):
                await c.clear_dtcs()
            assert "04" not in t.sent                       # never reached the adapter
            assert await c.dtcs() == ["P0171"]
            c.allow_clear_dtc = True
            await c.clear_dtcs()
            assert "04" in t.sent and await c.dtcs() == []
            await c.close()
    run(go())


def test_connection_refused():
    async def go():
        c = Elm327Client(TcpTransport("127.0.0.1", 1))
        with pytest.raises(OSError):
            await c.connect()
    run(go())


def test_sdp_channel_parsing():
    out = """Service Name: Serial Port
Service RecHandle: 0x10002
Protocol Descriptor List:
  "L2CAP" (0x0100)
  "RFCOMM" (0x0003)
    Channel: 2
"""
    assert sdp_channel("AA:BB:CC:DD:EE:FF", run=lambda a: out) == 2
    assert sdp_channel("AA:BB:CC:DD:EE:FF", run=lambda a: "") is None
