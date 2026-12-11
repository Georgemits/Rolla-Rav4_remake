"""Fuel estimate calibration from the fuel log ("VE default 0.80, calibrated from fuel_log").

Fill-to-full method: between two consecutive fill-ups the second one's litres are the fuel burnt over
the odometer distance between them. The trips in that window carry a raw estimate (litres at the
default VE). factor = Σ actual / Σ estimated, over the windows where trips with an estimate cover at
least 80 % of the odometer distance (the rest is scaled by coverage). Fuel ∝ VE in speed-density and
the same factor corrects a MAF-based estimate, so one factor serves both; VE shown = 0.80 × factor.
"""
from __future__ import annotations

import json
from dataclasses import dataclass

import asyncpg

from .fuel import VE_DEFAULT

MIN_COVERAGE = 0.8
FACTOR_RANGE = (0.5, 1.5)  # outside this the log or the estimate is wrong; clamp rather than trust it


@dataclass
class Fill:
    ts: int
    litres: float
    odometer_km: float


@dataclass
class TripFuel:
    start_ts: int
    km: float
    litres_raw: float | None


def calibrate(fills: list[Fill], trips: list[TripFuel]) -> dict:
    fills = sorted(fills, key=lambda f: (f.ts, f.odometer_km))
    actual = estimated = 0.0
    pairs = 0
    for a, b in zip(fills, fills[1:], strict=False):
        dist = b.odometer_km - a.odometer_km
        if dist <= 0:
            continue
        inside = [t for t in trips if a.ts <= t.start_ts < b.ts and t.litres_raw is not None and t.km > 0]
        covered = sum(t.km for t in inside)
        est = sum(t.litres_raw for t in inside)
        if est <= 0 or covered < MIN_COVERAGE * dist:
            continue
        actual += b.litres * min(1.0, covered / dist)
        estimated += est
        pairs += 1
    if not pairs:
        return {"factor": 1.0, "ve": VE_DEFAULT, "pairs": 0}
    factor = min(FACTOR_RANGE[1], max(FACTOR_RANGE[0], actual / estimated))
    return {"factor": round(factor, 4), "ve": round(VE_DEFAULT * factor, 4), "pairs": pairs}


async def current_factor(c: asyncpg.Connection) -> float:
    v = await c.fetchval("SELECT value FROM worker_state WHERE key = 'fuel_calibration'")
    v = json.loads(v) if isinstance(v, str) else v
    return float(v["factor"]) if v else 1.0


async def update(c: asyncpg.Connection) -> dict:
    """Recompute from the log; when the factor changed, rescale every trip's l/100 km."""
    fills = [Fill(**dict(r)) for r in await c.fetch(
        "SELECT (extract(epoch FROM ts) * 1000)::bigint AS ts, litres, odometer_km FROM fuel_log")]
    trips = [TripFuel(**dict(r)) for r in await c.fetch(
        "SELECT (extract(epoch FROM start_ts) * 1000)::bigint AS start_ts, km, fuel_l_raw AS litres_raw FROM trips")]
    cal = calibrate(fills, trips)
    stored = await c.fetchval("SELECT value FROM worker_state WHERE key = 'fuel_calibration'")
    stored = json.loads(stored) if isinstance(stored, str) else stored
    if cal == stored:
        return cal
    async with c.transaction():  # pairs may change with the same factor: the UI shows both
        await c.execute("INSERT INTO worker_state (key, value) VALUES ('fuel_calibration', $1::jsonb) "
                        "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", json.dumps(cal))
        if cal["factor"] != (stored or {}).get("factor", 1.0):
            await c.execute("UPDATE trips SET l_per_100km_est = round((fuel_l_raw * $1 / km * 100)::numeric, 2) "
                            "WHERE fuel_l_raw IS NOT NULL AND km >= 1", cal["factor"])
    return cal
