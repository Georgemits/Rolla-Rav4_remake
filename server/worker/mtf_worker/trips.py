"""Incremental trip building in the database.

Each pass, per device: find the oldest sample received since the last pass (late backlog after an
outage included), step back two trips from there, re-segment everything from that point, and
upsert trips by (device_id, start_ts) so trip ids stay stable. Re-running is idempotent.
"""
from __future__ import annotations

import json
import logging
import time

import asyncpg

from . import calibration
from .segmentation import GAP_MS, Row, split, stats

log = logging.getLogger("mtf.worker.trips")
RECEIVED_SLACK_S = 60  # re-scan rows received slightly before the watermark (concurrent commits)

MS = "TIMESTAMPTZ 'epoch' + $%d * INTERVAL '1 millisecond'"
TS_MS = "(extract(epoch FROM {c}) * 1000)::bigint"


async def _get_state(c: asyncpg.Connection, key: str):
    v = await c.fetchval("SELECT value FROM worker_state WHERE key = $1", key)
    return json.loads(v) if isinstance(v, str) else v


async def _set_state(c: asyncpg.Connection, key: str, value) -> None:
    await c.execute("INSERT INTO worker_state(key, value) VALUES ($1, $2::jsonb) "
                    "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", key, json.dumps(value))


async def process_device(c: asyncpg.Connection, device_id: int, now_ms: int | None = None,
                         fuel_factor: float | None = None) -> list[int]:
    """Rebuild the trips touched by newly received samples. Returns ids of trips written."""
    now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    key = f"watermark:{device_id}"
    watermark = await _get_state(c, key)  # epoch seconds (float) of received_at
    since = (watermark or 0) - RECEIVED_SLACK_S
    row = await c.fetchrow(
        "SELECT " + TS_MS.format(c="min(ts)") + " AS dirty, extract(epoch FROM max(received_at))::float8 AS rec "
        "FROM samples WHERE device_id = $1 AND received_at > to_timestamp($2)", device_id, since)
    written: list[int] = []
    if fuel_factor is None:
        fuel_factor = await calibration.current_factor(c)
    async with c.transaction():
        if row["dirty"] is not None:
            starts = await c.fetch(
                "SELECT " + TS_MS.format(c="start_ts") + " AS s FROM trips WHERE device_id = $1 "
                "AND start_ts <= " + MS % 2 + " ORDER BY start_ts DESC LIMIT 2", device_id, row["dirty"])
            from_ms = starts[-1]["s"] if starts else row["dirty"]
            rows = await c.fetch(
                "SELECT " + TS_MS.format(c="ts") + " AS ts, kph, rpm, maf_gs, map_kpa, iat_c, boot_id "
                "FROM samples WHERE device_id = $1 AND ts >= " + MS % 2 + " ORDER BY ts", device_id, from_ms)
            segments = split([Row(**dict(r)) for r in rows])
            keep = []
            for seg in segments:
                s = stats(seg)  # raw estimate at the default VE; the fuel-log factor scales it
                lp100 = (round(s["litres"] * fuel_factor / s["km"] * 100, 2)
                         if s["litres"] is not None and s["km"] >= 1.0 else None)
                keep.append(s["start_ts"])
                tid = await c.fetchval(
                    "INSERT INTO trips (device_id, start_ts, end_ts, km, minutes, idle_minutes, avg_kph, max_kph, "
                    "l_per_100km_est, boot_id, sample_count, open, fuel_l_raw, updated_at) VALUES ($1, " + MS % 2 + ", "
                    + MS % 3 + ", $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, now()) "
                    "ON CONFLICT (device_id, start_ts) DO UPDATE SET end_ts = EXCLUDED.end_ts, km = EXCLUDED.km, "
                    "minutes = EXCLUDED.minutes, idle_minutes = EXCLUDED.idle_minutes, avg_kph = EXCLUDED.avg_kph, "
                    "max_kph = EXCLUDED.max_kph, l_per_100km_est = EXCLUDED.l_per_100km_est, "
                    "boot_id = EXCLUDED.boot_id, sample_count = EXCLUDED.sample_count, open = EXCLUDED.open, "
                    "fuel_l_raw = EXCLUDED.fuel_l_raw, updated_at = now() "
                    # only a real change touches the row (updated_at drives re-evaluation of the trip)
                    "WHERE (trips.end_ts, trips.km, trips.minutes, trips.idle_minutes, trips.avg_kph, trips.max_kph, "
                    "trips.l_per_100km_est, trips.boot_id, trips.sample_count, trips.open, trips.fuel_l_raw) IS DISTINCT FROM "
                    "(EXCLUDED.end_ts, EXCLUDED.km, EXCLUDED.minutes, EXCLUDED.idle_minutes, EXCLUDED.avg_kph, "
                    "EXCLUDED.max_kph, EXCLUDED.l_per_100km_est, EXCLUDED.boot_id, EXCLUDED.sample_count, "
                    "EXCLUDED.open, EXCLUDED.fuel_l_raw) RETURNING id",
                    device_id, s["start_ts"], s["end_ts"], s["km"], s["minutes"], s["idle_minutes"], s["avg_kph"],
                    s["max_kph"], lp100, s["boot_id"], s["sample_count"],
                    now_ms - s["end_ts"] <= GAP_MS, s["litres"])
                if tid is not None:  # None: the trip was already up to date
                    written.append(tid)
            # Trips that no longer exist (e.g. two trips merged after a late backlog filled the gap)
            await c.execute(
                "DELETE FROM trips WHERE device_id = $1 AND start_ts >= " + MS % 2
                + " AND NOT ((extract(epoch FROM start_ts) * 1000)::bigint = ANY($3::bigint[]))",
                device_id, from_ms, keep)
            await _set_state(c, key, row["rec"])
        # close trips that went quiet
        await c.execute(
            "UPDATE trips SET open = false, updated_at = now() WHERE device_id = $1 AND open "
            "AND end_ts < " + MS % 2, device_id, now_ms - GAP_MS)
    return written


async def process_all(pool: asyncpg.Pool, now_ms: int | None = None) -> dict[int, list[int]]:
    out = {}
    async with pool.acquire() as c:
        ids = [r["id"] for r in await c.fetch("SELECT id FROM devices ORDER BY id")]
        for dev in ids:
            out[dev] = await process_device(c, dev, now_ms)
    return out
