"""Sampler: polls the source and writes one sample per completed fast cycle.

K-line gives ~3–5 replies/s in total, so fast PIDs (rpm, speed, throttle) are read every cycle
and slow PIDs (temperatures, trims, MAP, run time, battery voltage) every Nth cycle. DTCs are read
at trip start (every new connection) and every dtc_interval_s. A sample carries only the values
read in its cycle; the server and the UI carry slow values forward.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field

from mtf_elm import protocol as P

from .buffer import Buffer
from .clock import Clock
from .elm import ElmTimeout

log = logging.getLogger("mtf.sampler")


@dataclass
class SamplerState:
    link: str = "starting"  # starting | connecting | connected | no-ecu | reconnecting
    adapter: str = ""
    samples: int = 0
    cycles: int = 0
    last_sample_ts: int | None = None
    last_values: dict = field(default_factory=dict)
    garbled: int = 0
    timeouts: int = 0
    reconnects: int = 0
    last_error: str | None = None
    dtc: list[str] | None = None
    dtc_read_ms: int | None = None


class Sampler:
    def __init__(self, source, clock: Clock, buffer: Buffer, fast: list[int], slow: list[int],
                 slow_every: int = 5, dtc_interval_s: float = 300.0, min_cycle_s: float = 0.0,
                 gps=None, sleep=asyncio.sleep, mono=time.monotonic,
                 backoff_initial_s: float = 1.0, backoff_max_s: float = 30.0):
        self.src, self.clock, self.buf = source, clock, buffer
        self.fast, self.slow, self.slow_every = fast, slow, max(1, slow_every)
        self.dtc_interval_s, self.min_cycle_s = dtc_interval_s, min_cycle_s
        self.gps, self.sleep, self.mono = gps, sleep, mono
        self.backoff_initial_s, self.backoff_max_s = backoff_initial_s, backoff_max_s
        self.state = SamplerState()
        self._n = 0
        self._last_dtc = float("-inf")

    # ------------------------------------------------------------ one cycle

    async def _read(self, pid: int, values: dict) -> None:
        try:
            v = await self.src.query(pid)
        except ValueError as e:  # garbled reply: skip this value, keep going
            self.state.garbled += 1
            log.debug("garbled reply", extra={"pid": f"{pid:02X}", "error": str(e)})
            return
        if v is not None:
            values[P.PIDS[pid].field] = v

    async def cycle(self) -> dict | None:
        """Read one cycle and buffer a sample. Returns the sample (None if nothing was read)."""
        n = self._n
        self._n += 1
        values: dict = {}
        for pid in self.src.pollable(self.fast):
            await self._read(pid, values)
        if n % self.slow_every == 0:
            for pid in self.src.pollable(self.slow):
                await self._read(pid, values)
            try:
                values["battery_v"] = await self.src.voltage()
            except ValueError:
                self.state.garbled += 1
        if self.mono() - self._last_dtc >= self.dtc_interval_s:
            try:
                self.state.dtc = await self.src.dtcs()
                self.state.dtc_read_ms = int(time.time() * 1000)
                self._last_dtc = self.mono()
            except ValueError:
                self.state.garbled += 1
        if self.gps is not None:
            fix = self.gps.fix()
            if fix:
                values["lat"], values["lon"] = fix
        self.state.cycles += 1
        if not values:
            return None
        stamp = self.clock.stamp()
        self.buf.add(stamp.ts, stamp.mono_ms, stamp.boot_id, stamp.synced, values)
        st = self.state
        st.samples += 1
        st.last_sample_ts = stamp.ts
        st.last_values.update(values)
        return {"ts": stamp.ts, **values}

    # ------------------------------------------------------------ loop

    async def run(self, stop: asyncio.Event) -> None:
        backoff = self.backoff_initial_s
        while not stop.is_set():
            try:
                if not self.src.connected:
                    self.state.link = "connecting"
                    await self.src.connect()
                    self.state.adapter = getattr(self.src, "adapter", "")
                    self._last_dtc = float("-inf")  # trip start: read DTCs on the first cycle
                    self._n = 0
                    backoff = self.backoff_initial_s
                self.state.link = "connected"
                t0 = self.mono()
                await self.cycle()
                # always yield, so the uplink and status tasks run even with an instant source
                await self.sleep(max(0.0, self.min_cycle_s - (self.mono() - t0)))
                continue
            except P.BusError as e:
                # Adapter is there but the ECU does not answer: ignition off or bus init failed.
                self.state.link, self.state.last_error = "no-ecu", str(e)
                wait = max(5.0, backoff)
            except (ElmTimeout, ConnectionError, OSError, P.Unknown, P.Stopped, asyncio.TimeoutError,
                    ValueError) as e:  # ValueError: garbled reply during connect (bitmaps, ATI)
                self.state.link, self.state.last_error = "reconnecting", f"{type(e).__name__}: {e}"
                self.state.timeouts += isinstance(e, (ElmTimeout, asyncio.TimeoutError))
                wait = backoff
            except P.NoData as e:  # bitmap request answered NO DATA during connect
                self.state.link, self.state.last_error = "no-ecu", str(e)
                wait = max(5.0, backoff)
            self.state.reconnects += 1
            log.warning("source problem", extra={"link": self.state.link, "error": self.state.last_error,
                                                 "retry_s": wait})
            try:
                await self.src.close()
            except (OSError, ConnectionError):
                pass
            backoff = min(backoff * 2, self.backoff_max_s)
            try:
                await asyncio.wait_for(stop.wait(), wait)
            except asyncio.TimeoutError:
                pass
