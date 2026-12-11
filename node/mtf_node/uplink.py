"""Uplink: POST buffered samples to the server's ingest port.

Every live interval (2–5 s): one live batch (the newest rows), then one backlog chunk (≤ 500,
oldest first) if there is a backlog. Endpoints are tried in order (MagicDNS name, then the
Tailscale IP). Rows are deleted only after a 200. When every endpoint fails: exponential backoff.
422 (and 413 for a single row) can never succeed: those rows are moved to a quarantine table
instead of blocking the queue forever.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from .buffer import Batch, Buffer

log = logging.getLogger("mtf.uplink")


class HttpResult(Exception):
    def __init__(self, status: int, body: str = ""):
        super().__init__(f"HTTP {status}: {body[:200]}")
        self.status = status


def http_post(url: str, body: bytes, token: str, timeout: float) -> tuple[int, dict]:
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, {"detail": e.read()[:500].decode(errors="replace")}


@dataclass
class UplinkState:
    last_ok_ms: int | None = None
    last_error: str | None = None
    endpoint: str | None = None
    accepted: int = 0
    duplicates: int = 0
    quarantined: int = 0
    consecutive_failures: int = 0
    backoff_s: float = 0.0
    rounds: int = 0  # completed upload rounds (also the ones with nothing to send)
    history: list[str] = field(default_factory=list)


class Uplink:
    def __init__(self, buffer: Buffer, endpoints: list[str], token: str, device: str, sw: str,
                 boot_id: str, live_interval_s: float = 3.0, chunk: int = 500, timeout_s: float = 10.0,
                 backoff_initial_s: float = 1.0, backoff_max_s: float = 60.0, post=http_post,
                 dtc_source=lambda: None, sleep=asyncio.sleep):
        self.buf, self.endpoints, self.token = buffer, list(endpoints), token
        self.device, self.sw, self.boot_id = device, sw, boot_id
        self.live_interval_s, self.chunk, self.timeout_s = live_interval_s, chunk, timeout_s
        self.backoff_initial_s, self.backoff_max_s = backoff_initial_s, backoff_max_s
        self.post, self.dtc_source, self.sleep = post, dtc_source, sleep
        self.state = UplinkState()
        self._quarantine_init()

    def _quarantine_init(self) -> None:
        with self.buf.lock:
            self.buf.db.execute("CREATE TABLE IF NOT EXISTS quarantine (id INTEGER PRIMARY KEY, ts INTEGER, "
                                "boot_id TEXT, data TEXT, reason TEXT)")

    def _quarantine(self, batch: Batch, reason: str) -> None:
        with self.buf.lock:
            self.buf.db.execute("BEGIN IMMEDIATE")
            self.buf.db.executemany(
                "INSERT OR REPLACE INTO quarantine(id, ts, boot_id, data, reason) "
                "SELECT id, ts, boot_id, data, ? FROM samples WHERE id = ?", [(reason, i) for i in batch.ids])
            self.buf.db.executemany("DELETE FROM samples WHERE id = ?", [(i,) for i in batch.ids])
            self.buf.db.execute("COMMIT")
        self.state.quarantined += len(batch.ids)
        log.error("batch quarantined", extra={"rows": len(batch.ids), "reason": reason[:200]})

    # ------------------------------------------------------------ sending

    async def send(self, batch: Batch, live: bool) -> bool:
        """POST one batch; True when acknowledged (rows deleted) or quarantined."""
        payload = {"device": self.device, "sw": self.sw, "boot_id": batch.boot_id,
                   "time_synced": batch.synced, "samples": batch.samples}
        dtc = self.dtc_source() if live and batch.boot_id == self.boot_id else None
        if dtc is not None:
            payload["dtc"] = dtc
        body = json.dumps(payload, separators=(",", ":")).encode()
        errors = []
        for url in self.endpoints:
            try:
                status, res = await asyncio.to_thread(self.post, url, body, self.token, self.timeout_s)
            except (OSError, ValueError) as e:  # DNS, refused, reset, timeout, bad JSON
                errors.append(f"{url}: {type(e).__name__}: {e}")
                continue
            if status == 200:
                self.buf.delete(batch.ids)
                st = self.state
                st.last_ok_ms, st.endpoint, st.last_error = int(time.time() * 1000), url, None
                st.accepted += int(res.get("accepted", 0))
                st.duplicates += int(res.get("duplicates", 0))
                return True
            if status == 422 or (status == 413 and len(batch.ids) == 1):
                self._quarantine(batch, f"HTTP {status}: {res.get('detail')}")
                return True
            if status == 413:
                self.chunk = max(1, len(batch.ids) // 2)
                errors.append(f"{url}: 413, chunk now {self.chunk}")
                break
            errors.append(f"{url}: HTTP {status} {str(res.get('detail'))[:120]}")
            if status in (401, 403, 429):
                break  # same answer from every endpoint
        self.state.last_error = "; ".join(errors)[-500:]
        return False

    async def tick(self) -> bool:
        """One round: live batch, then one backlog chunk. False if sending failed."""
        live = self.buf.next_batch(self.chunk, self.boot_id, newest=True)
        if live is None:
            return True
        if not await self.send(live, live=True):
            return False
        backlog = self.buf.next_batch(self.chunk, self.boot_id)
        if backlog is not None and not await self.send(backlog, live=False):
            return False
        return True

    def has_backlog(self) -> bool:
        return self.buf.next_batch(1, self.boot_id) is not None

    async def run(self, stop: asyncio.Event | None = None) -> None:
        backoff = self.backoff_initial_s
        while not (stop and stop.is_set()):
            ok = await self.tick()
            self.state.rounds += 1
            if ok:
                self.state.consecutive_failures, self.state.backoff_s = 0, 0.0
                backoff = self.backoff_initial_s
                # drain faster while there is a backlog, otherwise one live batch per interval
                wait = 0.2 if self.has_backlog() else self.live_interval_s
            else:
                self.state.consecutive_failures += 1
                wait = self.state.backoff_s = backoff
                log.warning("upload failed", extra={"error": self.state.last_error, "retry_s": backoff})
                backoff = min(backoff * 2, self.backoff_max_s)
            await self.sleep(wait)
