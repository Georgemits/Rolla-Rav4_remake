"""S0: each rule of the rules engine, pure functions.

Two kinds of input: hand-built samples at the threshold edges, and whole trips from the real driving
model (sim/) with and without each vehicle fault, so the rules are checked against realistic data.
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from mtf_worker import rules  # noqa: E402

from sim.elm327.driving_model import DrivingModel  # noqa: E402
from sim.elm327.faults import FaultSet  # noqa: E402

DEFAULTS = rules.load_defaults()
P = rules.merge(DEFAULTS, {})
T0 = 1_765_380_000_000


def by_rule(results):
    return {r.rule: r for r in results}


def drive(faults=(), minutes=25, seed=3, ambient=15.0):
    m = DrivingModel(seed=seed, faults=FaultSet(faults), ambient_c=ambient)
    return [{"ts": T0 + int(t * 1000), **s} for t, s in m.samples(minutes * 60, interval_s=1.0)]


def rows(n, step_ms=1000, **values):
    """n samples with constant values; values may be callables of the index."""
    return [{"ts": T0 + i * step_ms, **{k: (v(i) if callable(v) else v) for k, v in values.items()}}
            for i in range(n)]


# ------------------------------------------------------------------ realistic trips

@pytest.fixture(scope="module")
def normal():
    return by_rule(rules.evaluate(drive(), P, rules.Baseline(), []))


def test_normal_drive_is_ok_everywhere(normal):
    assert {k: r.status for k, r in normal.items()} == {
        "warmup_time": "ok", "coolant_max": "ok", "fuel_trim": "ok", "idle_stability": "ok", "charging": "ok",
        "sensor_stuck": "ok", "dtc_present": "ok"}
    assert 85 <= normal["coolant_max"].value <= 95
    assert 13.8 <= normal["charging"].value <= 14.5
    assert normal["warmup_time"].detail["reached"] is True


@pytest.mark.parametrize("fault,rule,status", [
    ("overheat", "coolant_max", "critical"),
    ("lean", "fuel_trim", "warning"),
    ("weak-alternator", "charging", "warning"),
])
def test_each_vehicle_fault_trips_its_rule_and_only_it(fault, rule, status):
    res = by_rule(rules.evaluate(drive([fault]), P, rules.Baseline(), []))
    assert res[rule].status == status, res[rule]
    others = {k: r.status for k, r in res.items() if k != rule and k != "dtc_present"}
    assert set(others.values()) == {"ok"}, others


def test_lean_trim_value_is_the_drive_s_trim():
    res = by_rule(rules.evaluate(drive(["lean"]), P, rules.Baseline(), []))
    assert 15 < res["fuel_trim"].value < 25  # LTFT 15.6 + STFT ~2.4


# ------------------------------------------------------------------ threshold edges

@pytest.mark.parametrize("peak,status", [(105, "ok"), (105.1, "warning"), (112, "warning"), (112.1, "critical")])
def test_coolant_max_thresholds(peak, status):
    r = rules.coolant_max(rows(50, coolant_c=lambda i: 70 + i * (peak - 70) / 49), P["coolant_max"])
    assert (r.status, r.value) == (status, round(peak, 1))


def test_coolant_max_ignores_the_cold_part_and_needs_warmth():
    assert rules.coolant_max(rows(20, coolant_c=60), P["coolant_max"]).status == "unknown"


def _trim_rows(total, kph=0, rpm=750):
    return rows(30, coolant_c=90, kph=kph, rpm=rpm, stft_pct=total / 2, ltft_pct=total / 2)


@pytest.mark.parametrize("total,status", [(15, "ok"), (15.2, "warning"), (-15.2, "warning"), (25, "warning"),
                                          (25.2, "critical"), (-26, "critical")])
def test_fuel_trim_thresholds_both_signs(total, status):
    assert rules.fuel_trim(_trim_rows(total), P["fuel_trim"]).status == status


def test_fuel_trim_takes_the_worse_of_idle_and_cruise():
    r = rules.fuel_trim(_trim_rows(2) + _trim_rows(18, kph=60, rpm=2200), P["fuel_trim"])
    assert (r.status, r.detail["worst"], r.value) == ("warning", "cruise", 18.0)


def test_fuel_trim_needs_warm_samples():
    cold = rows(30, coolant_c=40, kph=0, rpm=900, stft_pct=20, ltft_pct=20)
    assert rules.fuel_trim(cold, P["fuel_trim"]).status == "unknown"


def test_idle_stability_std_and_baseline_mean():
    steady = rows(40, coolant_c=90, kph=0, rpm=lambda i: 750 + (10 if i % 2 else -10))
    shaky = rows(40, coolant_c=90, kph=0, rpm=lambda i: 750 + (100 if i % 2 else -100))
    assert rules.idle_stability(steady, P["idle_stability"], rules.Baseline(), 3).status == "ok"
    assert rules.idle_stability(shaky, P["idle_stability"], rules.Baseline(), 3).status == "warning"
    # steady but 20 % above this car's usual idle (once 3 trips of baseline exist)
    high = rows(40, coolant_c=90, kph=0, rpm=lambda i: 900 + (5 if i % 2 else -5))
    few = rules.Baseline(idle_means=[750, 750])
    enough = rules.Baseline(idle_means=[740, 750, 760])
    assert rules.idle_stability(high, P["idle_stability"], few, 3).status == "ok"
    r = rules.idle_stability(high, P["idle_stability"], enough, 3)
    assert r.status == "warning" and r.detail["off_pct"] == 20.0


@pytest.mark.parametrize("v,status", [(13.5, "ok"), (14.7, "ok"), (13.4, "warning"), (14.8, "warning")])
def test_charging_band(v, status):
    assert rules.charging(rows(20, rpm=800, battery_v=v), P["charging"]).status == status


def test_charging_ignores_engine_off_readings():
    r = rules.charging(rows(20, rpm=0, battery_v=12.4) + rows(20, rpm=800, battery_v=14.1), P["charging"])
    assert (r.status, r.value) == ("ok", 14.1)
    assert rules.charging(rows(20, rpm=0, battery_v=12.4), P["charging"]).status == "unknown"


def test_warmup_time_default_and_similar_trip_baseline():
    def warm(minutes):  # cold start at 20 °C, warm (80 °C) after `minutes`
        n = minutes * 60
        return rows(n + 10, coolant_c=lambda i: 20 + 60 * min(1, i / n), iat_c=15)
    p = P["warmup_time"]
    assert rules.warmup_time(warm(10), p, rules.Baseline(), 3).status == "ok"       # default 15 → limit 22.5
    assert rules.warmup_time(warm(23), p, rules.Baseline(), 3).status == "warning"
    base = rules.Baseline(warmups=[(14, 8.0), (16, 8.0), (15, 8.5), (30, 30.0)])    # similar IAT: ~8 min
    r = rules.warmup_time(warm(13), p, base, 3)
    assert (r.status, r.detail["baseline_minutes"], r.detail["baseline_from"]) == ("warning", 8.0, "similar trips")
    hot = rows(30, coolant_c=85, iat_c=20)
    assert rules.warmup_time(hot, p, rules.Baseline(), 3).status == "unknown"       # not a cold start


def test_warmup_time_trip_ending_cold():
    p = P["warmup_time"]
    short = rows(5 * 60, coolant_c=lambda i: 20 + i / 60, iat_c=15)          # 5 min, still 25 °C
    long = rows(30 * 60, coolant_c=lambda i: 20 + i / 60, iat_c=15)          # 30 min, still 50 °C
    assert rules.warmup_time(short, p, rules.Baseline(), 3).status == "unknown"
    assert rules.warmup_time(long, p, rules.Baseline(), 3).status == "warning"


def test_sensor_stuck_constant_and_out_of_range():
    p = P["sensor_stuck"]
    moving = dict(kph=lambda i: i % 60, rpm=lambda i: 900 + i, map_kpa=lambda i: 30 + i % 50,
                  load_pct=lambda i: 20 + i % 40, throttle_pct=lambda i: 15 + i % 30)
    assert rules.sensor_stuck(rows(60, **moving), p).status == "ok"
    r = rules.sensor_stuck(rows(60, **{**moving, "map_kpa": 101}), p)
    assert (r.status, r.detail["stuck"]) == ("warning", ["map_kpa"])
    r = rules.sensor_stuck(rows(60, **{**moving, "coolant_c": -40.5}), p)
    assert r.status == "warning" and "coolant_c" in r.detail["out_of_range"]
    # an idle-only trip cannot judge "constant" (kph is legitimately 0)
    assert rules.sensor_stuck(rows(60, kph=0, rpm=750, map_kpa=32), p).status == "unknown"


def test_dtc_present():
    assert rules.dtc_present([]).status == "ok"
    r = rules.dtc_present(["P0171", "P0101"])
    assert (r.status, r.value, r.detail["codes"]) == ("critical", 2.0, ["P0101", "P0171"])


def test_overrides_merge_over_defaults_and_unknown_keys_are_ignored():
    p = rules.merge(DEFAULTS, {"coolant_max": {"warn_c": 100}, "nope": {"x": 1}})
    assert p["coolant_max"] == {**P["coolant_max"], "warn_c": 100} and "nope" not in p
    r = rules.coolant_max(rows(30, coolant_c=lambda i: 80 + i * 0.7), p["coolant_max"])  # peak 100.3
    assert r.status == "warning"


def test_worst():
    assert rules.worst(["ok", "unknown", "warning"]) == "warning"
    assert rules.worst(["unknown"]) == "unknown"
    assert rules.worst(["ok", "critical", "warning"]) == "critical"
