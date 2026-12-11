"""S0: sampler scheduling, DTC timing, reconnects — against the real emulator over TCP."""
import asyncio
import json

from mtf_node.buffer import Buffer
from mtf_node.clock import Clock
from mtf_node.elm import Elm327Client
from mtf_node.sampler import Sampler
from mtf_node.sources.synthetic import SyntheticSource
from mtf_node.transports import TcpTransport

from node.tests.helpers import emulator

FAST = [0x0C, 0x0D, 0x11]
SLOW = [0x04, 0x05, 0x06, 0x07, 0x0B, 0x0F, 0x10, 0x1F]


def clock():
    return Clock(lambda: True, boot="b")


class CountingClient(Elm327Client):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.asked = []

    async def query(self, pid):
        self.asked.append(f"{pid:02X}")
        return await super().query(pid)

    async def voltage(self):
        self.asked.append("RV")
        return await super().voltage()

    async def dtcs(self):
        self.asked.append("03")
        return await super().dtcs()


def test_fast_every_cycle_slow_every_5th_one_sample_per_cycle(tmp_path):
    async def go():
        async with emulator() as emu:
            c = CountingClient(TcpTransport("127.0.0.1", emu.port))
            await c.connect()
            buf = Buffer(tmp_path / "b.db")
            s = Sampler(c, clock(), buf, FAST, SLOW, slow_every=5, dtc_interval_s=1e9)
            for _ in range(10):
                await s.cycle()
            assert buf.depth() == 10 and s.state.samples == 10
            assert c.asked.count("0C") == 10 and c.asked.count("05") == 2 and c.asked.count("RV") == 2
            assert c.asked.count("03") == 1  # trip start only
            assert c.asked[:3] == ["0C", "0D", "11"] and c.asked[3:11] == [f"{p:02X}" for p in SLOW]
            # read rows directly: the emulator answers in <1 ms, so cycles can share a timestamp
            rows = [json.loads(d) for (d,) in buf.db.execute("SELECT data FROM samples ORDER BY id")]
            assert "coolant_c" in rows[0] and "coolant_c" not in rows[1] and "coolant_c" in rows[5]
            assert all({"rpm", "kph", "throttle_pct"} <= set(r) for r in rows)
            assert rows[0]["battery_v"] > 12 and s.state.dtc == []
            await c.close()
    asyncio.run(go())


def test_dtc_interval(tmp_path):
    async def go():
        t = [0.0]
        async with emulator(faults=["dtc"]) as emu:
            c = CountingClient(TcpTransport("127.0.0.1", emu.port))
            await c.connect()
            s = Sampler(c, clock(), Buffer(tmp_path / "b.db"), FAST, SLOW, dtc_interval_s=300, mono=lambda: t[0])
            await s.cycle()
            t[0] = 299
            await s.cycle()
            assert c.asked.count("03") == 1 and s.state.dtc == ["P0171"]
            t[0] = 301
            await s.cycle()
            assert c.asked.count("03") == 2
            await c.close()
    asyncio.run(go())


def test_unsupported_and_disabled_pids_are_not_polled(tmp_path):
    async def go():
        async with emulator(has_maf=False) as emu:
            c = CountingClient(TcpTransport("127.0.0.1", emu.port))
            await c.connect()
            s = Sampler(c, clock(), Buffer(tmp_path / "b.db"), FAST, SLOW, slow_every=1, dtc_interval_s=1e9)
            c.disabled.add(0x0F)
            await s.cycle()
            assert "10" not in c.asked and "0F" not in c.asked and "0B" in c.asked
            await c.close()
    asyncio.run(go())


def test_run_reconnects_after_drop_and_reports_no_ecu(tmp_path):
    async def go():
        async with emulator() as emu:
            c = Elm327Client(TcpTransport("127.0.0.1", emu.port), timeout=1.0)
            buf = Buffer(tmp_path / "b.db")
            s = Sampler(c, clock(), buf, FAST, SLOW, dtc_interval_s=1e9, backoff_initial_s=0.05)
            stop = asyncio.Event()
            task = asyncio.create_task(s.run(stop))
            while buf.depth() < 5:
                await asyncio.sleep(0.01)
            emu.ecu.faults.on("drop")
            while s.state.reconnects < 1:
                await asyncio.sleep(0.01)
            n = buf.depth()
            while buf.depth() < n + 5:          # sampling resumed after reconnecting
                await asyncio.sleep(0.01)
            assert s.state.link == "connected" and emu.connections >= 2
            emu.ecu.faults.on("no-ecu")          # ignition off
            while s.state.link != "no-ecu":
                await asyncio.sleep(0.01)
            stop.set()
            await asyncio.wait_for(task, 10)
    asyncio.run(asyncio.wait_for(go(), 60))


def test_garbled_values_are_skipped_not_fatal(tmp_path):
    async def go():
        async with emulator() as emu:
            c = Elm327Client(TcpTransport("127.0.0.1", emu.port))
            await c.connect()
            emu.ecu.faults.on("garbled")
            buf = Buffer(tmp_path / "b.db")
            s = Sampler(c, clock(), buf, FAST, SLOW, dtc_interval_s=1e9)
            for _ in range(30):
                await s.cycle()
            # a cycle whose every value was garbled writes nothing; the others still write one row each
            assert s.state.garbled > 0 and s.state.cycles == 30
            assert buf.depth() == s.state.samples and buf.depth() >= 20
            await c.close()
    asyncio.run(go())


def test_synthetic_source_produces_contract_samples(tmp_path):
    from pathlib import Path

    import jsonschema
    schema = json.loads((Path(__file__).resolve().parents[2] / "docs/contract/sample.schema.json").read_text())

    async def go():
        src = SyntheticSource(seed=3, faults=["weak-alternator"])
        await src.connect()
        buf = Buffer(tmp_path / "b.db")
        s = Sampler(src, clock(), buf, FAST, SLOW, slow_every=1)
        for _ in range(5):
            await s.cycle()
        for row in buf.next_batch(10, "b").samples:
            jsonschema.validate(row, schema)
            assert row["battery_v"] < 13.2
    asyncio.run(go())


def test_garbled_reply_during_connect_is_retried_not_fatal(tmp_path):
    async def go():
        async with emulator(faults=["garbled"]) as emu:
            c = Elm327Client(TcpTransport("127.0.0.1", emu.port))
            buf = Buffer(tmp_path / "b.db")
            s = Sampler(c, clock(), buf, FAST, SLOW, dtc_interval_s=1e9, backoff_initial_s=0.01,
                        backoff_max_s=0.05)
            stop = asyncio.Event()
            task = asyncio.create_task(s.run(stop))
            while buf.depth() < 20:          # connects eventually and samples despite garbage
                assert not task.done(), task.exception()
                await asyncio.sleep(0.01)
            stop.set()
            await asyncio.wait_for(task, 10)
    asyncio.run(asyncio.wait_for(go(), 60))


def test_stopped_reply_means_reconnect_not_crash(tmp_path):
    async def go():
        async with emulator() as emu:
            c = Elm327Client(TcpTransport("127.0.0.1", emu.port), timeout=1.0)
            buf = Buffer(tmp_path / "b.db")
            s = Sampler(c, clock(), buf, FAST, SLOW, dtc_interval_s=1e9, backoff_initial_s=0.05)
            stop = asyncio.Event()
            task = asyncio.create_task(s.run(stop))
            while buf.depth() < 5:
                await asyncio.sleep(0.01)
            conns = emu.connections
            emu.ecu.faults.on("stopped")
            while s.state.reconnects < 1:
                assert not task.done(), task.exception()
                await asyncio.sleep(0.01)
            assert "Stopped" in s.state.last_error
            n = buf.depth()
            while buf.depth() < n + 5:
                await asyncio.sleep(0.01)
            assert emu.connections == conns + 1 and s.state.link == "connected"
            stop.set()
            await asyncio.wait_for(task, 10)
    asyncio.run(asyncio.wait_for(go(), 60))
