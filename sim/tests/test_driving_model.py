"""S0: driving model and faults."""
import json
from pathlib import Path

import jsonschema
import pytest

from sim.elm327.driving_model import GEAR_RATIOS, DrivingModel, rpm_for, speed_density_maf
from sim.elm327.faults import FaultSet, normalize

SCHEMA = json.loads((Path(__file__).resolve().parents[2] / "docs/contract/sample.schema.json").read_text())


def run(model, seconds, every=1.0):
    return [s for _, s in model.samples(seconds, every)]


def test_same_seed_is_deterministic():
    a = run(DrivingModel(seed=42), 600)
    b = run(DrivingModel(seed=42), 600)
    assert a == b


def test_different_seeds_differ():
    assert run(DrivingModel(seed=1), 300) != run(DrivingModel(seed=2), 300)


def test_every_snapshot_fits_the_contract():
    v = jsonschema.Draft202012Validator(SCHEMA)
    m = DrivingModel(seed=5, faults=FaultSet(["overheat", "lean"]))
    for i, s in enumerate(run(m, 1800, 5)):
        v.validate({"ts": i, **s})


def test_warm_up_cold_start_reaches_80c_within_20_minutes_and_stays_below_100():
    m = DrivingModel(seed=3, ambient_c=10)
    samples = run(m, 1500)
    warm_at = next(i for i, s in enumerate(samples) if s["coolant_c"] >= 80)
    assert 4 * 60 < warm_at < 20 * 60, warm_at
    assert max(s["coolant_c"] for s in samples) < 100


def test_warm_idle_rpm_and_cold_fast_idle():
    m = DrivingModel(seed=3, ambient_c=10)
    cold = m.snapshot()
    assert 1100 < cold["rpm"] < 1350
    m.s.coolant_c = 90
    m.s.phase, m.s.phase_left = "idle", 1e9
    m.advance(30)
    assert 680 < m.snapshot()["rpm"] < 820
    assert m.snapshot()["kph"] == 0


def test_rpm_matches_speed_and_gear_while_driving():
    m = DrivingModel(seed=8)
    m.s.coolant_c = 90
    seen_moving = 0
    for _ in range(2000):
        m.step(0.5)
        s = m.s
        if s.kph > 20 and s.phase == "cruise":
            seen_moving += 1
            assert s.rpm == pytest.approx(max(rpm_for(s.kph, s.gear), 700), rel=0.25)
            assert 1 <= s.gear <= len(GEAR_RATIOS)
            assert s.rpm < 4500
    assert seen_moving > 50


def test_rpm_for_known_point():
    # 100 km/h in 5th: 27.78 m/s / 1.83 m = 15.18 rps * 60 * 0.815 * 4.312 ≈ 3201 rpm
    assert rpm_for(100, 5) == pytest.approx(3201, abs=5)


def test_speed_density_formula_matches_spec():
    # (62 * 0.8 * 1.398 * 2150/120 * 28.97) / (8.314 * 294.15) = 35990.4 / 2445.56 = 14.717 g/s
    assert speed_density_maf(62, 2150, 21) == pytest.approx(14.717, abs=0.002)


def test_trip_ends_with_engine_off():
    m = DrivingModel(seed=4, trip_s=300)
    samples = run(m, 3600)
    assert not m.running
    assert 300 <= len(samples) < 600
    assert samples[-1]["kph"] == 0


def test_engine_off_and_soak_cools_down():
    m = DrivingModel(seed=4, ambient_c=15)
    m.s.coolant_c = 90
    m.stop_engine()
    m.soak(3 * 3600)
    assert m.s.coolant_c < 30
    assert m.snapshot()["rpm"] == 0


def test_overheat_fault():
    m = DrivingModel(seed=2, faults=FaultSet(["overheat"]))
    temps = [s["coolant_c"] for s in run(m, 2400)]
    assert max(temps) > 112


def test_lean_fault_trims_about_plus_18():
    m = DrivingModel(seed=2, faults=FaultSet(["lean"]))
    m.s.coolant_c = 90
    samples = run(m, 600)
    mean = sum(s["stft_pct"] + s["ltft_pct"] for s in samples) / len(samples)
    assert 15 < mean < 21
    assert m.dtcs() == ["P0171"]


def test_normal_trims_near_zero():
    m = DrivingModel(seed=2)
    m.s.coolant_c = 90
    samples = run(m, 600)
    mean = sum(s["stft_pct"] + s["ltft_pct"] for s in samples) / len(samples)
    assert abs(mean) < 5
    assert m.dtcs() == []


def test_weak_alternator_fault():
    m = DrivingModel(seed=2, faults=FaultSet(["weak-alternator"]))
    volts = [s["battery_v"] for s in run(m, 120)]
    assert all(12.7 < v < 13.1 for v in volts)
    healthy = [s["battery_v"] for s in run(DrivingModel(seed=2), 120)]
    assert all(13.5 < v < 14.7 for v in healthy)


def test_faults_toggle_at_runtime():
    f = FaultSet()
    m = DrivingModel(seed=2, faults=f)
    f.on("weak_alternator")
    m.step(1)
    assert m.snapshot()["battery_v"] < 13.2
    f.off("weak-alternator")
    m.step(1)
    assert m.snapshot()["battery_v"] > 13.5


def test_fault_names():
    assert normalize("weak_alternator") == "weak-alternator"
    assert normalize("P0171") == "dtc"
    with pytest.raises(ValueError):
        normalize("flat-tyre")
