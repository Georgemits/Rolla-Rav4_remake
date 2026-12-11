"""Trip segmentation and trip statistics, pure functions over ordered samples.

A trip ends after 5 minutes without samples, or when the node's boot_id changes.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from .fuel import VE_DEFAULT, fuel_litres_per_s, maf_estimate

# 5 min. MTF_TRIP_GAP_S exists only so the rules e2e test can close trips in seconds.
GAP_MS = int(float(os.environ.get("MTF_TRIP_GAP_S", "300")) * 1000)
MAX_DT_S = 30.0  # longer holes inside a trip are not integrated (no data, not "driving")
IDLE_KPH = 1.0


@dataclass(frozen=True)
class Row:
    ts: int  # epoch ms
    kph: float | None = None
    rpm: float | None = None
    maf_gs: float | None = None
    map_kpa: float | None = None
    iat_c: float | None = None
    boot_id: str | None = None


def split(rows: list[Row], gap_ms: int = GAP_MS) -> list[list[Row]]:
    """Rows must be ordered by ts."""
    trips: list[list[Row]] = []
    for r in rows:
        if trips:
            prev = trips[-1][-1]
            new_boot = r.boot_id is not None and prev.boot_id is not None and r.boot_id != prev.boot_id
            if r.ts - prev.ts > gap_ms or new_boot:
                trips.append([r])
                continue
            trips[-1].append(r)
        else:
            trips.append([r])
    return trips


MIN_FUEL_COVERAGE = 0.8  # share of driving time with a fuel estimate needed to report l/100 km


def stats(rows: list[Row], ve: float = VE_DEFAULT) -> dict:
    """Distance by trapezoidal integration of speed; idle = engine running at standstill.

    Fuel: slow PIDs (MAP, IAT, MAF) are polled every Nth cycle and single replies can be lost,
    so their last value is carried forward inside the trip. Intervals still without an estimate
    are left out and the total is scaled up, if at least 80 % of the time is covered.
    """
    km = idle_s = litres = 0.0
    time_s = fuel_s = 0.0
    last = {"maf_gs": None, "map_kpa": None, "iat_c": None, "rpm": None}
    for a, b in zip(rows, rows[1:], strict=False):
        for k in last:
            v = getattr(a, k)
            if v is not None:
                last[k] = v
        dt = (b.ts - a.ts) / 1000
        if dt <= 0 or dt > MAX_DT_S:
            continue
        time_s += dt
        if a.kph is not None and b.kph is not None:
            km += (a.kph + b.kph) / 2 * dt / 3600
        if (a.kph or 0) < IDLE_KPH and (a.rpm or 0) > 0:
            idle_s += dt
        rpm = a.rpm if a.rpm is not None else last["rpm"]
        maf = maf_estimate(last["maf_gs"], last["map_kpa"], rpm, last["iat_c"], ve)
        if maf is not None:
            litres += fuel_litres_per_s(maf) * dt
            fuel_s += dt
    fuel_known = time_s > 0 and fuel_s / time_s >= MIN_FUEL_COVERAGE
    if fuel_known:
        litres *= time_s / fuel_s
    minutes = (rows[-1].ts - rows[0].ts) / 60000 if rows else 0.0
    speeds = [r.kph for r in rows if r.kph is not None]
    return {
        "start_ts": rows[0].ts,
        "end_ts": rows[-1].ts,
        "km": round(km, 3),
        "minutes": round(minutes, 2),
        "idle_minutes": round(idle_s / 60, 2),
        "avg_kph": round(km / (minutes / 60), 1) if minutes > 0 else None,
        "max_kph": max(speeds) if speeds else None,
        "litres": round(litres, 3) if fuel_known else None,
        "l_per_100km_est": round(litres / km * 100, 2) if fuel_known and km >= 1.0 else None,
        "sample_count": len(rows),
        "boot_id": rows[0].boot_id,
    }
