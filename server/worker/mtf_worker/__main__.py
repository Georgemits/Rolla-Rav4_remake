"""Worker loop: python -m mtf_worker  (env DATABASE_URL, MTF_WORKER_INTERVAL_S)."""
from __future__ import annotations

import asyncio
import logging
import os
import signal
import time
from pathlib import Path

import asyncpg

from . import calibration, evaluate, events, notify, rules
from .logs import setup_logging
from .trips import process_all

log = logging.getLogger("mtf.worker")
HEARTBEAT = Path(os.environ.get("MTF_WORKER_HEARTBEAT", "/tmp/mtf-worker.heartbeat"))


async def wait_for_schema(dsn: str, timeout: float = 300) -> asyncpg.Pool:
    """The api applies migrations; wait until the schema is there."""
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while True:
        try:
            pool = await asyncpg.create_pool(dsn, min_size=1, max_size=2)
            if await pool.fetchval("SELECT to_regclass('public.worker_state') IS NOT NULL"):
                return pool
            await pool.close()
        except (OSError, asyncpg.PostgresError) as e:
            log.info("waiting for database", extra={"error": str(e)})
        if loop.time() > end:
            raise SystemExit("database schema not ready")
        await asyncio.sleep(2)


async def main() -> None:
    setup_logging()
    interval = float(os.environ.get("MTF_WORKER_INTERVAL_S", "15"))
    pool = await wait_for_schema(os.environ.get("DATABASE_URL", "postgresql://mtf:mtf@localhost:5432/mtf"))
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    defaults = rules.load_defaults()
    notifiers = notify.configured()
    log.info("worker started", extra={"interval_s": interval, "notifiers": [n.channel for n in notifiers]})
    if not notifiers:
        log.warning("no notifier configured (NTFY_URL / TELEGRAM_*): rule status changes are not sent")
    while not stop.is_set():
        try:
            res = await process_all(pool)
            n = sum(len(v) for v in res.values())
            if n:
                log.info("trips updated", extra={"trips": n})
            async with pool.acquire() as c:
                await calibration.update(c)
                await evaluate.evaluate_pending(c, defaults)
                await evaluate.notify_changes(c, notifiers, defaults["rules"].keys())
                await events.pass_done(c)
            HEARTBEAT.write_text(str(time.time()))  # healthcheck: a pass completed recently
        except Exception as e:  # noqa: BLE001 - keep the loop alive, log and retry next pass
            log.exception("worker pass failed")
            try:
                async with pool.acquire(timeout=5) as c:
                    await events.record(c, "error", f"worker pass failed: {type(e).__name__}: {e}")
            except Exception:  # noqa: BLE001 - the database itself may be what failed
                pass
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except asyncio.TimeoutError:
            pass
    await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
