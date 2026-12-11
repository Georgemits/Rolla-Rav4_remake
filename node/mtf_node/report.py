"""The Pi's health report for Υγεία → Σύστημα (D-027): POST /ingest/status on the ingest port.

What `mtf-node status` shows, cut down (contract: docs/contract/node-status.schema.json). Sent once a
minute and right away when the list of problems changes. It never touches the sample buffer, so a
failed report costs nothing. A server older than 0.5.0 answers 404: then the Pi asks again only every
15 minutes (after `make update` the reports start again by themselves).
"""
from __future__ import annotations

import asyncio
import json
import logging

from .cli import assess

log = logging.getLogger("mtf.report")

EVERY_S = 60.0
OLD_SERVER_S = 900.0


def build(st: dict, device: str, boot_id: str, now_ms: int) -> dict:
    o, b, u = st["obd"], st["buffer"], st["uplink"]
    return {
        "device": device, "sw": str(st["version"])[:32], "boot_id": boot_id, "at": now_ms,
        "uptime_s": int(st["uptime_s"]),
        "problems": [p[:200] for p in assess(st, now_ms)][:10],
        "obd": {"link": str(o["link"])[:32], "mode": str(o["mode"])[:16], "adapter": (o["adapter"] or "")[:64]},
        "buffer": {"depth": b["depth"], "waiting_for_clock": b["waiting_for_clock"], "dropped": b["dropped"]},
        "upload": {"last_ok": u["last_ok_ms"], "quarantined": u["quarantined"]},
        "clock_synced": bool(st["clock"]["synced"]),
    }


def status_url(ingest_url: str) -> str | None:
    return ingest_url + "/status" if ingest_url.rstrip("/").endswith("/ingest") else None


class Reporter:
    """When to send (pure, tested) and the sending itself through the uplink's post function."""

    def __init__(self, endpoints: list[str], token: str, post, timeout_s: float = 10.0):
        self.urls = [u for u in (status_url(e.rstrip("/")) for e in endpoints) if u]
        self.token, self.post, self.timeout_s = token, post, timeout_s
        self.next_at = 0.0
        self.last_problems: list[str] | None = None
        self.last_code: int | None = None

    def due(self, problems: list[str], now: float) -> bool:
        return bool(self.urls) and (now >= self.next_at or problems != self.last_problems)

    def done(self, code: int | None, problems: list[str], now: float) -> None:
        self.last_code, self.last_problems = code, problems
        self.next_at = now + (OLD_SERVER_S if code == 404 else EVERY_S)

    async def send(self, report: dict) -> int | None:
        """The first endpoint that answers decides; None when none answered."""
        body = json.dumps(report, separators=(",", ":")).encode()
        for url in self.urls:
            try:
                code, _ = await asyncio.to_thread(self.post, url, body, self.token, self.timeout_s)
                return code
            except (OSError, ValueError):
                continue
        return None

    async def tick(self, report: dict, now: float) -> None:
        if not self.due(report["problems"], now):
            return
        code = await self.send(report)
        if code not in (200, None):
            log.info("status report not accepted", extra={"http": code})
        self.done(code, report["problems"], now)
