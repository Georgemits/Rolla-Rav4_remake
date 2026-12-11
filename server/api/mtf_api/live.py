"""In-process SSE fan-out for GET /api/live (single api replica by design)."""
from __future__ import annotations

import asyncio
import time


class Broker:
    CLOSED = object()

    def __init__(self, queue_size: int = 2000, clock=time.monotonic):
        self.subscribers: set[asyncio.Queue] = set()
        self.queue_size = queue_size
        self.clock = clock
        self.last_ts: int | None = None  # newest sample ts (ms) ever accepted
        self.last_ingest: float | None = None  # monotonic time of the last successful ingest
        self.dropped = 0

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(self.queue_size)
        self.subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self.subscribers.discard(q)

    def seen_ingest(self) -> None:
        self.last_ingest = self.clock()

    def connected(self, window_s: float) -> bool:
        return self.last_ingest is not None and self.clock() - self.last_ingest <= window_s

    def publish(self, sample: dict) -> None:
        if self.last_ts is None or sample["ts"] > self.last_ts:
            self.last_ts = sample["ts"]
        for q in list(self.subscribers):
            try:
                q.put_nowait(sample)
            except asyncio.QueueFull:  # a stalled client must not block ingest
                self.dropped += 1

    def close(self) -> None:
        for q in list(self.subscribers):
            try:
                q.put_nowait(self.CLOSED)
            except asyncio.QueueFull:
                pass
