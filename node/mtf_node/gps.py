"""Optional GPS through gpsd (off by default): keeps the latest 2D/3D fix from the TPV stream."""
from __future__ import annotations

import asyncio
import json
import logging
import time

log = logging.getLogger("mtf.gps")


class Gpsd:
    def __init__(self, host: str = "127.0.0.1", port: int = 2947, max_age_s: float = 5.0):
        self.host, self.port, self.max_age_s = host, port, max_age_s
        self._fix: tuple[float, float] | None = None
        self._at = 0.0

    def fix(self) -> tuple[float, float] | None:
        if self._fix and time.monotonic() - self._at <= self.max_age_s:
            return self._fix
        return None

    def feed(self, line: str) -> None:
        try:
            msg = json.loads(line)
        except ValueError:
            return
        if msg.get("class") == "TPV" and msg.get("mode", 0) >= 2 and "lat" in msg and "lon" in msg:
            self._fix = (round(msg["lat"], 6), round(msg["lon"], 6))
            self._at = time.monotonic()

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                r, w = await asyncio.open_connection(self.host, self.port)
                w.write(b'?WATCH={"enable":true,"json":true};\n')
                await w.drain()
                while not stop.is_set():
                    line = await r.readline()
                    if not line:
                        break
                    self.feed(line.decode(errors="replace"))
            except OSError as e:
                log.debug("gpsd unavailable: %s", e)
            await asyncio.sleep(5)
