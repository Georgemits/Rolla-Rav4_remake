"""S0: incremental trip building in a real database."""
import asyncio
from pathlib import Path

import asyncpg
import pytest
from conftest import q
from mtf_api import migrate
from mtf_worker.trips import process_device

MIGRATIONS = Path(__file__).resolve().parents[1] / "db" / "migrations"
T0 = 1_765_380_000_000
MIN = 60_000


def setup(dsn):
    asyncio.run(migrate.migrate(dsn, MIGRATIONS))
    q(dsn, "INSERT INTO devices(name, token_sha256) VALUES ('pi', 'x')")


def insert(dsn, start, n, boot="b1", kph=36.0, rpm=2000.0, step=1000):
    q(dsn, "INSERT INTO samples(device_id, ts, kph, rpm, map_kpa, iat_c, boot_id) "
           "SELECT 1, TIMESTAMPTZ 'epoch' + ($1::bigint + i * $3::bigint) * INTERVAL '1 ms', $4, $5, 50, 20, $2 "
           "FROM generate_series(0, $6::int - 1) i ON CONFLICT DO NOTHING", start, boot, step, kph, rpm, n)


def process(dsn, now):
    async def go():
        c = await asyncpg.connect(dsn)
        try:
            return await process_device(c, 1, now)
        finally:
            await c.close()
    return asyncio.run(go())


def trips(dsn):
    return [dict(r) for r in q(dsn, "SELECT id, (extract(epoch FROM start_ts)*1000)::bigint AS s, "
                                    "(extract(epoch FROM end_ts)*1000)::bigint AS e, km, sample_count, open, "
                                    "l_per_100km_est FROM trips ORDER BY start_ts")]


@pytest.mark.parametrize("backend", ["timescale", "plain_pg"])
def test_two_trips_split_by_gap_and_closed_later(request, backend):
    dsn = request.getfixturevalue(backend).new_db()
    setup(dsn)
    insert(dsn, T0, 600)                          # 10 min @ 36 km/h = ~6 km
    insert(dsn, T0 + 30 * MIN, 300, boot="b1")     # 20 min gap, same boot (e.g. Pi stayed on)
    process(dsn, T0 + 36 * MIN)
    t = trips(dsn)
    assert [x["sample_count"] for x in t] == [600, 300]
    assert abs(t[0]["km"] - 5.99) < 0.02
    assert [x["open"] for x in t] == [False, True]
    assert t[0]["l_per_100km_est"] is not None  # speed-density from MAP/IAT/rpm
    process(dsn, T0 + 60 * MIN)
    assert [x["open"] for x in trips(dsn)] == [False, False]


def test_live_trip_grows_and_keeps_its_id(timescale):
    dsn = timescale.new_db()
    setup(dsn)
    insert(dsn, T0, 120)
    process(dsn, T0 + 2 * MIN)
    first = trips(dsn)
    insert(dsn, T0 + 120_000, 120)
    process(dsn, T0 + 4 * MIN)
    second = trips(dsn)
    assert len(second) == 1 and second[0]["id"] == first[0]["id"]
    assert second[0]["sample_count"] == 240 and second[0]["e"] == T0 + 239_000


def test_rerun_without_new_data_changes_nothing(timescale):
    dsn = timescale.new_db()
    setup(dsn)
    insert(dsn, T0, 100)
    process(dsn, T0 + 2 * MIN)
    before = trips(dsn)
    stamp = q(dsn, "SELECT updated_at FROM trips")[0]["updated_at"]
    # within the 60 s re-scan window the same trip is rebuilt: identical, so the row is not even touched
    # (updated_at drives re-evaluation by the rules engine)
    assert process(dsn, T0 + 2 * MIN) == []
    assert trips(dsn) == before
    assert q(dsn, "SELECT updated_at FROM trips")[0]["updated_at"] == stamp
    # once rows are older than the window, nothing is re-processed
    q(dsn, "UPDATE samples SET received_at = received_at - interval '10 minutes'")
    assert process(dsn, T0 + 2 * MIN) == []
    assert trips(dsn) == before


def test_new_boot_id_splits(timescale):
    dsn = timescale.new_db()
    setup(dsn)
    insert(dsn, T0, 60, boot="b1")
    insert(dsn, T0 + 61_000, 60, boot="b2")
    process(dsn, T0 + 3 * MIN)
    assert [x["sample_count"] for x in trips(dsn)] == [60, 60]


def test_late_backlog_fills_gap_and_merges_trips(timescale):
    """Outage: live data of minute 10+ arrives before the backlog of minutes 2–9."""
    dsn = timescale.new_db()
    setup(dsn)
    insert(dsn, T0, 120)                     # minutes 0–2, uploaded live
    insert(dsn, T0 + 10 * MIN, 60)           # minute 10, uploaded live after the outage
    process(dsn, T0 + 11 * MIN)
    assert len(trips(dsn)) == 2              # looks like two trips (8 min gap) for now
    insert(dsn, T0 + 120_000, 480)           # backlog drains: minutes 2–10
    process(dsn, T0 + 12 * MIN)
    t = trips(dsn)
    assert len(t) == 1 and t[0]["sample_count"] == 660 and t[0]["s"] == T0


def test_backlog_before_a_trip_start_moves_the_start(timescale):
    """Documented (D-012): the start moves earlier, so the trip is re-keyed with a new id."""
    dsn = timescale.new_db()
    setup(dsn)
    insert(dsn, T0 + 60_000, 60)
    process(dsn, T0 + 3 * MIN)
    insert(dsn, T0, 60)
    process(dsn, T0 + 4 * MIN)
    t = trips(dsn)
    assert len(t) == 1 and t[0]["s"] == T0 and t[0]["sample_count"] == 120


def test_late_backlog_of_an_older_trip_updates_that_trip(timescale):
    dsn = timescale.new_db()
    setup(dsn)
    insert(dsn, T0, 60, boot="b1")
    insert(dsn, T0 + 60 * MIN, 60, boot="b2")
    process(dsn, T0 + 62 * MIN)
    ids = [x["id"] for x in trips(dsn)]
    insert(dsn, T0 + 60_000, 60, boot="b1")   # rest of trip 1 arrives late
    process(dsn, T0 + 63 * MIN)
    t = trips(dsn)
    assert [x["id"] for x in t] == ids and [x["sample_count"] for x in t] == [120, 60]
