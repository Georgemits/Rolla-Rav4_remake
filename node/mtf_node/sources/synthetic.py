"""Synthetic source: samples the driving model directly (no adapter). For quick runs and the
H1 bench test on a real Pi (obd.mode = "synthetic"). Values pass through the protocol encoders,
so they are quantized exactly like real ECU replies."""
from __future__ import annotations

import asyncio
import time

from mtf_elm import protocol as P
from mtf_elm.driving_model import DrivingModel
from mtf_elm.faults import FaultSet


class SyntheticSource:
    name = "synthetic"

    def __init__(self, seed: int = 1, faults: list[str] | None = None, speedup: float = 1.0,
                 latency_s: float = 0.0, clock=time.monotonic):
        self.model = DrivingModel(seed=seed, faults=FaultSet(faults or []))
        self.speedup, self.latency_s, self.clock = speedup, latency_s, clock
        self.connected = False
        self.supported = set(P.PIDS) | {0x01, 0x20}
        self.disabled: set[int] = set()
        self._last = clock()
        self.adapter = "synthetic driving model"

    def describe(self) -> str:
        return self.name

    async def connect(self) -> None:
        self._last = self.clock()
        self.connected = True

    async def close(self) -> None:
        self.connected = False

    def _sync(self) -> dict:
        now = self.clock()
        self.model.advance(max(0.0, now - self._last) * self.speedup)
        self._last = now
        return self.model.snapshot()

    def pollable(self, pids: list[int]) -> list[int]:
        return [p for p in pids if p in self.supported and p not in self.disabled and p in P.PIDS]

    async def query(self, pid: int):
        if self.latency_s:
            await asyncio.sleep(self.latency_s)
        v = self._sync().get(P.PIDS[pid].field)
        return None if v is None else P.decode_pid(pid, P.encode_pid(pid, v))

    async def voltage(self) -> float:
        return round(self._sync()["battery_v"], 1)

    async def dtcs(self) -> list[str]:
        return self.model.dtcs()
