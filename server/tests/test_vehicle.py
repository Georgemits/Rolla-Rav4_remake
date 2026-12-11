"""S0: rule thresholds, fuel log + calibration, vehicle health, devices.
Real database, real uvicorn socket; the worker functions run against the same database."""
import asyncio
import time

import asyncpg
import httpx
import pytest
from conftest import add_device, q
from mtf_worker import calibration, evaluate, rules
from mtf_worker.calibration import Fill, TripFuel, calibrate
from mtf_worker.trips import process_device

NOW = int(time.time() * 1000)
WEEK = 7 * 86_400_000


def put(api, body):
    return httpx.put(api.url + "/api/rules", json=body, timeout=10)


# ------------------------------------------------------------------ rules

def test_rules_defaults_come_from_the_worker_yaml(api):
    r = httpx.get(api.url + "/api/rules").json()
    d = rules.load_defaults()["rules"]
    assert r["rules"] == {"coolant_max": {"warn_c": d["coolant_max"]["warn_c"], "crit_c": d["coolant_max"]["crit_c"]},
                          "fuel_trim": {"warn_pct": d["fuel_trim"]["warn_pct"], "crit_pct": d["fuel_trim"]["crit_pct"]},
                          "charging": {"min_v": d["charging"]["min_v"], "max_v": d["charging"]["max_v"]}}
    assert r["overridden"] == []
    assert r["limits"]["coolant_max"]["warn_c"] == {"min": 90, "max": 125, "label": "Ψυκτικό, warning", "unit": "°C"}


def test_valid_put_is_stored_and_used_by_the_worker(api, dsn):
    r = put(api, {"coolant_max": {"warn_c": 100}, "charging": {"min_v": 13.2, "max_v": 14.8}})
    assert r.status_code == 200, r.text
    assert r.json()["rules"]["coolant_max"] == {"warn_c": 100, "crit_c": 112}
    assert r.json()["overridden"] == ["charging.max_v", "charging.min_v", "coolant_max.warn_c"]
    # a second put merges into the stored override instead of replacing it
    assert put(api, {"coolant_max": {"crit_c": 115}}).status_code == 200
    assert httpx.get(api.url + "/api/rules").json()["rules"]["coolant_max"] == {"warn_c": 100, "crit_c": 115}

    async def worker_params():
        c = await asyncpg.connect(dsn)
        try:
            return await evaluate.load_params(c, rules.load_defaults())
        finally:
            await c.close()
    p = asyncio.run(worker_params())
    assert (p["coolant_max"]["warn_c"], p["coolant_max"]["crit_c"], p["coolant_max"]["warm_c"]) == (100, 115, 80)
    assert (p["charging"]["min_v"], p["charging"]["max_v"]) == (13.2, 14.8)


@pytest.mark.parametrize("body,field,text", [
    ({"coolant_max": {"warn_c": 140}}, "coolant_max.warn_c", "90–125 °C"),
    ({"coolant_max": {"warn_c": "abc"}}, "coolant_max.warn_c", "δώσε αριθμό"),
    ({"coolant_max": {"warn_c": None}}, "coolant_max.warn_c", "δώσε αριθμό"),
    ({"coolant_max": {"warn_c": True}}, "coolant_max.warn_c", "δώσε αριθμό"),
    ({"fuel_trim": {"warn_pct": 0}}, "fuel_trim.warn_pct", "1–30 %"),
    ({"charging": {"min_v": 14.5, "max_v": 14.0}}, "charging.min_v", "μικρότερο από το max"),
    ({"charging": {"max_v": 13.5}}, "charging.max_v", "μικρότερο από το max"),  # vs the stored min 13.5
    ({"coolant_max": {"warn_c": 113}}, "coolant_max.warn_c", "μικρότερο από το critical"),  # default crit 112
    ({"coolant_max": {"warm_c": 70}}, "coolant_max.warm_c", "δεν ρυθμίζεται"),
    ({"dtc_present": {}}, "dtc_present", "δεν ρυθμίζεται"),
])
def test_invalid_put_is_422_with_a_greek_message_and_nothing_is_stored(api, dsn, body, field, text):
    r = put(api, body)
    assert r.status_code == 422
    errs = r.json()["detail"]
    assert [e["field"] for e in errs] == [field] and text in errs[0]["message"], errs
    assert q(dsn, "SELECT count(*) AS n FROM rules")[0]["n"] == 0


def test_put_with_one_bad_field_stores_none_of_them(api, dsn):
    r = put(api, {"coolant_max": {"warn_c": 100}, "fuel_trim": {"warn_pct": 99}})
    assert r.status_code == 422 and [e["field"] for e in r.json()["detail"]] == ["fuel_trim.warn_pct"]
    assert q(dsn, "SELECT count(*) AS n FROM rules")[0]["n"] == 0
    assert httpx.put(api.url + "/api/rules", content=b"not json").status_code == 422


# ------------------------------------------------------------------ fuel log

def fuel(api, **body):
    return httpx.post(api.url + "/api/fuel", json=body, timeout=10)


def test_fuel_log_entries_and_validation(api):
    r = fuel(api, litres=38.5, odometer_km=214830, ts=NOW - 86_400_000)
    assert r.status_code == 201 and r.json()["entries"][0]["litres"] == 38.5
    assert r.json()["calibration"] == {"factor": 1.0, "ve": 0.8, "pairs": 0}
    for body, field, text in [
        ({"litres": 0, "odometer_km": 215000}, "litres", "0–60"),
        ({"litres": 75, "odometer_km": 215000}, "litres", "0–60"),
        ({"odometer_km": 215000}, "litres", "Συμπλήρωσε"),
        ({"litres": 30, "odometer_km": 214}, "odometer_km", "οδόμετρου"),
        ({"litres": 30, "odometer_km": 214800}, "odometer_km", "214830"),     # must go up
        ({"litres": 30, "odometer_km": 215000, "ts": NOW + 86_400_000}, "ts", "ημερομηνία"),
    ]:
        r = fuel(api, **body)
        assert r.status_code == 422, body
        assert text in r.json()["detail"][0]["message"] and r.json()["detail"][0]["field"] == field
    assert len(httpx.get(api.url + "/api/fuel").json()["entries"]) == 1
    assert fuel(api, litres=30, odometer_km=215300).status_code == 201
    assert [e["odometer_km"] for e in httpx.get(api.url + "/api/fuel").json()["entries"]] == [215300, 214830]


def test_calibrate_pure():
    trips = [TripFuel(1000, 200, 12.0), TripFuel(2000, 200, 12.0), TripFuel(3000, 50, None)]
    fills = [Fill(0, 40, 100_000), Fill(5000, 30, 100_450)]   # 450 km, 400 km with an estimate (89 %)
    cal = calibrate(fills, trips)
    # actual over the covered part: 30 × 400/450 = 26.67 l vs 24 l estimated
    assert cal["pairs"] == 1 and cal["factor"] == pytest.approx(26.667 / 24, abs=1e-3)
    assert cal["ve"] == pytest.approx(0.8 * cal["factor"], abs=1e-4)
    # too little coverage → no calibration
    assert calibrate([Fill(0, 40, 100_000), Fill(5000, 30, 101_000)], trips)["pairs"] == 0
    assert calibrate([Fill(0, 40, 100_000)], trips) == {"factor": 1.0, "ve": 0.8, "pairs": 0}
    # absurd log entries are clamped, not trusted
    assert calibrate([Fill(0, 40, 100_000), Fill(5000, 59, 100_400)], [TripFuel(1000, 400, 5.0)])["factor"] == 1.5


def test_calibration_rescales_trips_and_new_trips_use_it(api, dsn):
    add_device(dsn)
    t0 = NOW - 3 * 3_600_000
    rows = []  # 30 min at a steady 60 km/h with MAF 6 g/s → 30 km
    for i in range(1800):
        rows.append((1, t0 + i * 1000, 60.0, 2200.0, 6.0, 40.0, 25.0))
    q(dsn, "INSERT INTO samples (device_id, ts, kph, rpm, maf_gs, map_kpa, iat_c) "
           "SELECT u.d, TIMESTAMPTZ 'epoch' + u.t * INTERVAL '1 ms', u.k, u.r, u.m, u.p, u.i FROM unnest("
           "$1::int[], $2::bigint[], $3::real[], $4::real[], $5::real[], $6::real[], $7::real[]) AS u(d, t, k, r, m, p, i)",
      *[list(c) for c in zip(*rows, strict=True)])

    async def go(fn):
        c = await asyncpg.connect(dsn)
        try:
            return await fn(c)
        finally:
            await c.close()
    asyncio.run(go(lambda c: process_device(c, 1, NOW)))
    trip = q(dsn, "SELECT km, fuel_l_raw, l_per_100km_est FROM trips")[0]
    raw_lp100 = trip["l_per_100km_est"]
    assert trip["km"] == pytest.approx(30, abs=0.1) and raw_lp100 == pytest.approx(
        trip["fuel_l_raw"] / trip["km"] * 100, abs=0.01)
    # fill-ups around the trip: the real fuel was 25 % more than estimated
    actual = round(trip["fuel_l_raw"] * 1.25, 3)
    assert fuel(api, litres=40, odometer_km=150_000, ts=t0 - 60_000).status_code == 201
    assert fuel(api, litres=actual, odometer_km=150_030, ts=t0 + 1_900_000).status_code == 201
    cal = asyncio.run(go(calibration.update))
    assert cal["pairs"] == 1 and cal["factor"] == pytest.approx(1.25, abs=0.002)
    assert q(dsn, "SELECT l_per_100km_est FROM trips")[0]["l_per_100km_est"] == pytest.approx(raw_lp100 * 1.25, abs=0.02)
    assert httpx.get(api.url + "/api/fuel").json()["calibration"]["ve"] == pytest.approx(1.0, abs=0.002)
    # a trip written later uses the stored factor too
    q(dsn, "UPDATE trips SET l_per_100km_est = NULL, km = km + 0.0001")
    q(dsn, "UPDATE samples SET received_at = clock_timestamp()")
    asyncio.run(go(lambda c: process_device(c, 1, NOW + 1000)))
    assert q(dsn, "SELECT l_per_100km_est FROM trips")[0]["l_per_100km_est"] == pytest.approx(raw_lp100 * 1.25, abs=0.02)


# ------------------------------------------------------------------ health + devices

def test_health_last_evaluated_trip_dtcs_and_weekly_ltft(api, dsn):
    token = add_device(dsn)
    empty = httpx.get(api.url + "/api/vehicle/health").json()
    assert empty == {"trip": None, "rules": [], "dtc": {"active": [], "checked_ts": None}, "ltft_weekly": []}
    # warm idle LTFT: −2 % three weeks ago, +6 % this week; driving and cold samples must not count
    base = NOW - 3 * WEEK
    body = {"device": "mikethefreak-pi", "sw": "0.2.0", "boot_id": "b", "time_synced": True, "dtc": ["P0171"],
            "samples": [{"ts": base + i * 1000, "ltft_pct": -2.0, "coolant_c": 90, "kph": 0, "rpm": 750} for i in range(5)]
            + [{"ts": base + 10_000 + i * 1000, "ltft_pct": 20.0, "coolant_c": 90, "kph": 50, "rpm": 2000}
               for i in range(5)]
            + [{"ts": base + 20_000 + i * 1000, "ltft_pct": 20.0, "coolant_c": 40, "kph": 0, "rpm": 1200}
               for i in range(5)]}
    h = {"Authorization": f"Bearer {token}"}
    assert httpx.post(api.url + "/ingest", json=body, headers=h).status_code == 200
    body2 = {**body, "dtc": None,
             "samples": [{"ts": NOW - 60_000 + i * 1000, "ltft_pct": 6.0, "coolant_c": 90, "kph": 0, "rpm": 760}
                         for i in range(4)]}
    assert httpx.post(api.url + "/ingest", json=body2, headers=h).status_code == 200
    # two trips; only the first has been evaluated
    q(dsn, "INSERT INTO trips (device_id, start_ts, end_ts, open, evaluated_at, status) VALUES "
           "(1, now() - interval '2 hours', now() - interval '1 hour', false, now(), 'warning'), "
           "(1, now() - interval '10 minutes', now(), true, NULL, 'unknown')")
    tid = q(dsn, "SELECT id FROM trips WHERE evaluated_at IS NOT NULL")[0]["id"]
    q(dsn, "INSERT INTO evaluations (trip_id, rule, value, status, detail) VALUES "
           "($1, 'charging', 14.1, 'ok', '{}'), ($1, 'dtc_present', 1, 'critical', '{\"codes\": [\"P0171\"]}')", tid)
    r = httpx.get(api.url + "/api/vehicle/health").json()
    assert r["trip"]["id"] == tid and r["trip"]["status"] == "warning"
    assert [(x["rule"], x["status"]) for x in r["rules"]] == [("charging", "ok"), ("dtc_present", "critical")]
    assert r["rules"][1]["detail"] == {"codes": ["P0171"]}
    assert [d["code"] for d in r["dtc"]["active"]] == ["P0171"]
    assert abs(r["dtc"]["checked_ts"] - int(time.time() * 1000)) < 60_000
    assert [w["ltft_pct"] for w in r["ltft_weekly"]] == [-2.0, 6.0]
    assert [w["samples"] for w in r["ltft_weekly"]] == [5, 4]
    assert r["ltft_weekly"][0]["week"] < r["ltft_weekly"][1]["week"]
    # the code disappears from the next read → cleared
    assert httpx.post(api.url + "/ingest", json={**body2, "dtc": [], "samples": []}, headers=h).status_code == 200
    assert httpx.get(api.url + "/api/vehicle/health").json()["dtc"]["active"] == []
    d = httpx.get(api.url + "/api/devices").json()["devices"]
    assert [(x["name"], x["sw"]) for x in d] == [("mikethefreak-pi", "0.2.0")]
    assert abs(d[0]["last_seen_at"] - int(time.time() * 1000)) < 60_000


def test_back_dated_fill_up_must_fit_between_its_neighbours(api):
    day = 86_400_000
    assert fuel(api, litres=30, odometer_km=100_000, ts=NOW - 10 * day).status_code == 201
    assert fuel(api, litres=30, odometer_km=100_600, ts=NOW - 2 * day).status_code == 201
    r = fuel(api, litres=30, odometer_km=100_700, ts=NOW - 5 * day)       # higher than the later fill-up
    assert r.status_code == 422 and "100600" in r.json()["detail"][0]["message"]
    assert fuel(api, litres=30, odometer_km=100_300, ts=NOW - 5 * day).status_code == 201


def test_calibration_row_follows_pairs_even_when_the_factor_is_unchanged(api, dsn):  # api: migrated
    async def go():
        c = await asyncpg.connect(dsn)
        try:
            q_ = c.execute
            await q_("INSERT INTO devices(name, token_sha256) VALUES ('pi', 'x')")
            # three fills 400 km apart; each window has one 400 km trip estimated at 20 l, real 60 l → clamp 1.5
            for k in range(3):
                await q_("INSERT INTO fuel_log (ts, litres, odometer_km) VALUES (to_timestamp($1), 60, $2)",
                         1_700_000_000 + k * 86_400, 100_000 + k * 400)
            await q_("INSERT INTO trips (device_id, start_ts, end_ts, km, fuel_l_raw) VALUES "
                     "(1, to_timestamp(1700000100), to_timestamp(1700003000), 400, 20)")
            first = await calibration.update(c)
            await q_("INSERT INTO trips (device_id, start_ts, end_ts, km, fuel_l_raw) VALUES "
                     "(1, to_timestamp(1700086500), to_timestamp(1700089000), 400, 20)")
            second = await calibration.update(c)
            stored = await c.fetchval("SELECT value FROM worker_state WHERE key = 'fuel_calibration'")
            return first, second, stored
        finally:
            await c.close()
    first, second, stored = asyncio.run(go())
    assert (first["factor"], first["pairs"]) == (1.5, 1)
    assert (second["factor"], second["pairs"]) == (1.5, 2)
    assert '"pairs": 2' in stored
