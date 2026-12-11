"""S0: trip segmentation, trip stats and fuel formula (pure functions)."""
import pytest
from mtf_worker.fuel import fuel_litres_per_s, maf_estimate
from mtf_worker.segmentation import GAP_MS, Row, split, stats

T0 = 1_765_380_000_000


def rows(n, start=T0, step=1000, boot="a", **kw):
    return [Row(ts=start + i * step, boot_id=boot, **kw) for i in range(n)]


def test_gap_over_5_minutes_splits():
    a = rows(10)
    b = rows(10, start=a[-1].ts + GAP_MS + 1)
    assert [len(t) for t in split(a + b)] == [10, 10]


def test_gap_of_exactly_5_minutes_does_not_split():
    a = rows(10)
    b = rows(10, start=a[-1].ts + GAP_MS)
    assert [len(t) for t in split(a + b)] == [20]


def test_new_boot_id_splits_even_without_gap():
    a = rows(10, boot="a")
    b = rows(10, start=a[-1].ts + 1000, boot="b")
    assert [len(t) for t in split(a + b)] == [10, 10]


def test_missing_boot_id_does_not_split():
    a = rows(10, boot="a")
    b = rows(10, start=a[-1].ts + 1000, boot=None)
    assert len(split(a + b)) == 1


def test_empty():
    assert split([]) == []


def test_constant_speed_distance_duration_avg_max():
    # 36 km/h for 600 s (601 samples, 1 s apart) = 6.0 km in 10 min
    r = rows(601, kph=36.0, rpm=2000.0)
    s = stats(r)
    assert s["km"] == pytest.approx(6.0, abs=1e-6)
    assert s["minutes"] == pytest.approx(10.0)
    assert s["avg_kph"] == pytest.approx(36.0)
    assert s["max_kph"] == 36.0
    assert s["idle_minutes"] == 0
    assert s["sample_count"] == 601 and s["start_ts"] == T0 and s["end_ts"] == T0 + 600_000


def test_trapezoid_on_ramp():
    # 0 → 72 km/h linearly over 100 s: distance = avg 36 km/h * 100 s = 1.0 km
    r = [Row(ts=T0 + i * 1000, kph=0.72 * i, rpm=2000) for i in range(101)]
    assert stats(r)["km"] == pytest.approx(1.0, abs=1e-9)


def test_idle_counts_standstill_with_engine_running_only():
    # 61 idle samples 1 s apart, then engine off: each interval counts by its starting sample,
    # so 61 intervals (incl. the one into engine-off) are idle = 61 s
    r = rows(61, kph=0.0, rpm=750.0) + rows(60, start=T0 + 61_000, kph=0.0, rpm=0.0)
    assert stats(r)["idle_minutes"] == pytest.approx(61 / 60, abs=0.005)


def test_holes_longer_than_30s_are_not_integrated():
    a = rows(11, kph=36.0, rpm=2000.0)                          # 10 s
    b = rows(11, start=a[-1].ts + 120_000, kph=36.0, rpm=2000.0)  # 2 min hole, then 10 s
    s = stats(a + b)
    assert s["km"] == pytest.approx(0.2, abs=1e-9)  # 20 s at 36 km/h


def test_speed_density_formula():
    # (62·0.8·1.398·2150/120·28.97)/(8.314·294.15) = 35990.4/2445.56 = 14.717 g/s
    assert maf_estimate(None, 62, 2150, 21) == pytest.approx(14.717, abs=0.002)
    assert maf_estimate(10.0, 62, 2150, 21) == 10.0  # MAF wins when present
    assert maf_estimate(None, None, 2150, 21) is None
    assert maf_estimate(None, 62, 2150, 21, ve=0.4) == pytest.approx(7.358, abs=0.002)


def test_fuel_per_second():
    # 14.7 g/s air → 1 g/s fuel → 1/745 L/s
    assert fuel_litres_per_s(14.7) == pytest.approx(1 / 745)


def test_l_per_100km():
    # 10 g/s MAF for 600 s at 60 km/h (10 km): fuel = 10/14.7/745*600 = 0.5479 L → 5.48 L/100 km
    r = rows(601, kph=60.0, rpm=2500.0, maf_gs=10.0)
    s = stats(r)
    assert s["km"] == pytest.approx(10.0)
    assert s["litres"] == pytest.approx(0.5479, abs=1e-3)
    assert s["l_per_100km_est"] == pytest.approx(5.48, abs=0.01)


def test_fuel_with_slow_pids_every_5th_row_and_a_lost_reply():
    # MAP/IAT polled every 5th cycle, one MAP reply lost: values carried forward → same estimate
    full = [Row(ts=T0 + i * 1000, kph=60.0, rpm=2500.0, map_kpa=50.0, iat_c=20.0) for i in range(601)]
    sparse = [Row(ts=r.ts, kph=r.kph, rpm=r.rpm,
                  map_kpa=(None if i == 100 else 50.0) if i % 5 == 0 else None,
                  iat_c=20.0 if i % 5 == 0 else None) for i, r in enumerate(full)]
    expected = stats(full)
    # hand check: (50·0.8·1.398·2500/120·28.97)/(8.314·293.15) = 33750/2437.25 = 13.848 g/s
    #             → /14.7/745 · 600 s = 0.7587 L over 10 km
    assert expected["litres"] == pytest.approx(0.7587, abs=1e-3)
    got = stats(sparse)
    assert got["litres"] == expected["litres"]
    assert got["l_per_100km_est"] == pytest.approx(7.59, abs=0.01)


def test_fuel_scaled_when_start_of_trip_lacks_inputs():
    # first 10 % of the trip has no fuel input yet (no MAF) → estimate scaled from the covered 90 %
    r = [Row(ts=T0 + i * 1000, kph=60.0, rpm=2500.0, maf_gs=None if i < 60 else 10.0) for i in range(601)]
    assert stats(r)["litres"] == pytest.approx(10 / 14.7 / 745 * 600, abs=1e-3)  # 0.548 L, not 0.493


def test_fuel_unknown_below_80_percent_coverage():
    r = [Row(ts=T0 + i * 1000, kph=60.0, rpm=2500.0, maf_gs=None if i < 200 else 10.0) for i in range(601)]
    assert stats(r)["litres"] is None and stats(r)["l_per_100km_est"] is None


def test_l_per_100km_none_when_too_short_or_unknown():
    assert stats(rows(30, kph=60.0, rpm=2500.0, maf_gs=10.0))["l_per_100km_est"] is None  # < 1 km
    assert stats(rows(601, kph=60.0, rpm=2500.0))["l_per_100km_est"] is None  # no MAF, no MAP
