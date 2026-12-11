"""Rules engine: pure functions from one trip's samples to a status per rule.

No database here: `evaluate()` gets the samples, the merged parameters, the baseline and the active
DTCs, and returns one Result per rule. Statuses: ok | warning | critical | unknown (not enough data).
"""
from __future__ import annotations

import os
import statistics
from dataclasses import dataclass, field
from pathlib import Path

import yaml

DEFAULTS_FILE = Path(os.environ.get("MTF_RULES_FILE", Path(__file__).resolve().parents[1] / "rules.default.yaml"))
ORDER = {"unknown": 0, "ok": 1, "warning": 2, "critical": 3}
METRICS = ("rpm", "kph", "coolant_c", "iat_c", "throttle_pct", "load_pct", "map_kpa", "stft_pct", "ltft_pct",
           "battery_v")


@dataclass
class Result:
    rule: str
    status: str
    value: float | None = None
    detail: dict = field(default_factory=dict)


@dataclass
class Baseline:
    """What the previous trips say about this car (p5–p95 over the first N trips, then rolling)."""
    trips: int = 0
    pct: dict[str, tuple[float, float]] = field(default_factory=dict)  # metric → (p5, p95), warm samples
    warmups: list[tuple[float, float]] = field(default_factory=list)   # (start IAT °C, warm-up minutes)
    idle_means: list[float] = field(default_factory=list)              # warm idle rpm mean per trip


def load_defaults(path: Path = DEFAULTS_FILE) -> dict:
    return yaml.safe_load(path.read_text())


def merge(defaults: dict, overrides: dict[str, dict]) -> dict:
    """Stored params (rules table) over the YAML defaults, per rule key; unknown keys are ignored."""
    out = {k: dict(v or {}) for k, v in defaults["rules"].items()}
    for key, params in overrides.items():
        if key in out and isinstance(params, dict):
            out[key].update(params)
    return out


def worst(statuses) -> str:
    return max(statuses, key=lambda s: ORDER.get(s, 0), default="unknown")


def _vals(rows: list[dict], key: str) -> list[float]:
    return [r[key] for r in rows if r.get(key) is not None]


def _first_warm_index(rows: list[dict], warm_c: float) -> int | None:
    for i, r in enumerate(rows):
        if r.get("coolant_c") is not None and r["coolant_c"] >= warm_c:
            return i
    return None


def _round(v: float | None, n: int = 2) -> float | None:
    return None if v is None else round(float(v), n)


# ------------------------------------------------------------------ rules

def warmup_time(rows: list[dict], p: dict, base: Baseline, min_trips: int) -> Result:
    cool = [(r["ts"], r["coolant_c"]) for r in rows if r.get("coolant_c") is not None]
    if not cool:
        return Result("warmup_time", "unknown", detail={"reason": "no coolant data"})
    if cool[0][1] > p["cold_start_max_c"]:
        return Result("warmup_time", "unknown", detail={"reason": "not a cold start", "start_c": cool[0][1]})
    iats = _vals(rows, "iat_c")
    start_iat = iats[0] if iats else None
    similar = [m for iat, m in base.warmups
               if start_iat is not None and abs(iat - start_iat) <= p["similar_iat_c"]]
    ref = statistics.median(similar) if len(similar) >= min_trips else p["default_minutes"]
    limit = ref * p["warn_factor"]
    warm_at = next((ts for ts, c in cool if c >= p["warm_c"]), None)
    detail = {"start_iat_c": start_iat, "baseline_minutes": _round(ref), "limit_minutes": _round(limit),
              "baseline_from": "similar trips" if len(similar) >= min_trips else "default"}
    if warm_at is None:
        minutes = (cool[-1][0] - cool[0][0]) / 60_000
        if minutes > limit:  # the trip already lasted longer than allowed and it is still not warm
            return Result("warmup_time", "warning", _round(minutes), {**detail, "reached": False})
        return Result("warmup_time", "unknown", detail={**detail, "reason": "trip ended before warm-up"})
    minutes = (warm_at - cool[0][0]) / 60_000
    return Result("warmup_time", "warning" if minutes > limit else "ok", _round(minutes), {**detail, "reached": True})


def coolant_max(rows: list[dict], p: dict) -> Result:
    i = _first_warm_index(rows, p["warm_c"])
    if i is None:
        return Result("coolant_max", "unknown", detail={"reason": "engine never warm"})
    v = max(_vals(rows[i:], "coolant_c"))
    status = "critical" if v > p["crit_c"] else "warning" if v > p["warn_c"] else "ok"
    return Result("coolant_max", status, _round(v, 1), {"warn_c": p["warn_c"], "crit_c": p["crit_c"]})


def _warm(rows: list[dict], warm_c: float) -> list[dict]:
    i = _first_warm_index(rows, warm_c)
    return [] if i is None else rows[i:]


def _is_idle(r: dict, rpm_max: float) -> bool:
    return r.get("kph") == 0 and r.get("rpm") is not None and 300 < r["rpm"] < rpm_max


def fuel_trim(rows: list[dict], p: dict) -> Result:
    warm = _warm(rows, p["warm_c"])
    total = [(r, r["stft_pct"] + r["ltft_pct"]) for r in warm
             if r.get("stft_pct") is not None and r.get("ltft_pct") is not None]
    idle = [t for r, t in total if _is_idle(r, p["idle_rpm_max"])]
    cruise = [t for r, t in total if (r.get("kph") or 0) >= p["cruise_kph_min"]]
    means = {name: statistics.fmean(v) for name, v in (("idle", idle), ("cruise", cruise))
             if len(v) >= p["min_samples"]}
    if not means:
        return Result("fuel_trim", "unknown", detail={"reason": "no warm idle or cruise", "idle_n": len(idle),
                                                      "cruise_n": len(cruise)})
    name, v = max(means.items(), key=lambda kv: abs(kv[1]))
    status = "critical" if abs(v) > p["crit_pct"] else "warning" if abs(v) > p["warn_pct"] else "ok"
    return Result("fuel_trim", status, _round(v, 1),
                  {"idle_pct": _round(means.get("idle"), 1), "cruise_pct": _round(means.get("cruise"), 1),
                   "worst": name, "warn_pct": p["warn_pct"], "crit_pct": p["crit_pct"]})


def idle_stability(rows: list[dict], p: dict, base: Baseline, min_trips: int) -> Result:
    rpm = [r["rpm"] for r in _warm(rows, p["warm_c"]) if _is_idle(r, p["idle_rpm_max"])]
    if len(rpm) < p["min_samples"]:
        return Result("idle_stability", "unknown", detail={"reason": "not enough warm idle", "n": len(rpm)})
    mean, std = statistics.fmean(rpm), statistics.pstdev(rpm)
    ref = statistics.median(base.idle_means) if len(base.idle_means) >= min_trips else None
    off_pct = None if ref is None else abs(mean - ref) / ref * 100
    bad = std > p["warn_std"] or (off_pct is not None and off_pct > p["warn_mean_pct"])
    return Result("idle_stability", "warning" if bad else "ok", _round(std, 1),
                  {"mean": _round(mean, 1), "std": _round(std, 1), "baseline_mean": _round(ref, 1),
                   "off_pct": _round(off_pct, 1)})


def charging(rows: list[dict], p: dict) -> Result:
    v = [r["battery_v"] for r in rows
         if r.get("battery_v") is not None and (r.get("rpm") or 0) > p["running_rpm"]]
    if len(v) < p["min_samples"]:
        return Result("charging", "unknown", detail={"reason": "engine not running long enough", "n": len(v)})
    med = statistics.median(v)
    ok = p["min_v"] <= med <= p["max_v"]
    return Result("charging", "ok" if ok else "warning", _round(med, 2), {"min_v": p["min_v"], "max_v": p["max_v"]})


def sensor_stuck(rows: list[dict], p: dict) -> Result:
    out_of_range, stuck = {}, []
    for m, (lo, hi) in p["ranges"].items():
        bad = [v for v in _vals(rows, m) if not lo <= v <= hi]
        if bad:
            out_of_range[m] = _round(bad[0], 2)
    drove = max(_vals(rows, "kph"), default=0) >= p["moving_kph"]
    if drove:
        for m in p["metrics"]:
            v = _vals(rows, m)
            if len(v) >= p["min_samples"] and max(v) == min(v):
                stuck.append(m)
    elif not out_of_range:
        return Result("sensor_stuck", "unknown", detail={"reason": "trip did not drive"})
    n = len(stuck) + len(out_of_range)
    return Result("sensor_stuck", "warning" if n else "ok", float(n),
                  {"stuck": stuck, "out_of_range": out_of_range})


def dtc_present(active: list[str]) -> Result:
    return Result("dtc_present", "critical" if active else "ok", float(len(active)), {"codes": sorted(active)})


def evaluate(rows: list[dict], params: dict, base: Baseline, active_dtcs: list[str],
             min_trips: int = 3) -> list[Result]:
    """All rules for one trip. `rows` are the trip's samples (dicts with ts in ms), oldest first."""
    res = [
        warmup_time(rows, params["warmup_time"], base, min_trips),
        coolant_max(rows, params["coolant_max"]),
        fuel_trim(rows, params["fuel_trim"]),
        idle_stability(rows, params["idle_stability"], base, min_trips),
        charging(rows, params["charging"]),
        sensor_stuck(rows, params["sensor_stuck"]),
        dtc_present(active_dtcs),
    ]
    for r in res:  # the car's normal band for the rule's metric, for the UI and the message
        metric = {"coolant_max": "coolant_c", "charging": "battery_v", "idle_stability": "rpm"}.get(r.rule)
        if metric and metric in base.pct:
            r.detail["baseline_p5_p95"] = [_round(x, 2) for x in base.pct[metric]]
    return res
