"""S0: migrations on TimescaleDB and on plain PostgreSQL."""
from pathlib import Path

import asyncpg
import pytest
from conftest import q, run
from mtf_api import migrate

MIGRATIONS = Path(__file__).resolve().parents[1] / "db" / "migrations"
TABLES = {"devices", "samples", "trips", "evaluations", "dtc_events", "rules", "fuel_log", "notifications_sent"}


def tables(dsn):
    return {r["tablename"] for r in q(dsn, "SELECT tablename FROM pg_tables WHERE schemaname = 'public'")}


def test_timescale_schema_hypertable_compression_and_cagg(timescale):
    dsn = timescale.new_db()
    applied = run(migrate.migrate(dsn, MIGRATIONS))
    assert applied == ["001_schema", "002_timescale", "003_samples_1m", "004_evaluated_at", "005_vehicle", "006_ui_settings", "007_system"]
    assert TABLES <= tables(dsn)
    assert q(dsn, "SELECT hypertable_name FROM timescaledb_information.hypertables")[0][0] == "samples"
    assert q(dsn, "SELECT compression_enabled FROM timescaledb_information.hypertables")[0][0] is True
    jobs = {r[0] for r in q(dsn, "SELECT proc_name FROM timescaledb_information.jobs")}
    assert {"policy_compression", "policy_refresh_continuous_aggregate"} <= jobs
    assert q(dsn, "SELECT view_name FROM timescaledb_information.continuous_aggregates")[0][0] == "samples_1m"
    cfg = q(dsn, "SELECT config->>'compress_after' FROM timescaledb_information.jobs "
                 "WHERE proc_name = 'policy_compression'")[0][0]
    assert cfg == "7 days"
    viewdef = q(dsn, "SELECT view_definition FROM timescaledb_information.continuous_aggregates "
                     "WHERE view_name = 'samples_1m'")[0][0]
    assert "time_bucket('00:01:00'::interval" in viewdef, viewdef


def test_rerun_is_noop(timescale):
    dsn = timescale.new_db()
    run(migrate.migrate(dsn, MIGRATIONS))
    assert run(migrate.migrate(dsn, MIGRATIONS)) == []


def test_plain_postgres_skips_timescale_and_gets_fallback_view(plain_pg):
    dsn = plain_pg.new_db()
    applied = run(migrate.migrate(dsn, MIGRATIONS))
    assert applied == ["001_schema", "003_samples_1m", "004_evaluated_at", "005_vehicle", "006_ui_settings", "007_system"]
    assert TABLES <= tables(dsn)
    assert q(dsn, "SELECT count(*) FROM pg_views WHERE viewname = 'samples_1m'")[0][0] == 1
    # the fallback view really aggregates per minute
    q(dsn, "INSERT INTO devices(name, token_sha256) VALUES ('d', 'h')")
    q(dsn, "INSERT INTO samples(device_id, ts, rpm) VALUES (1, '2026-01-01 10:00:05+00', 1000), "
           "(1, '2026-01-01 10:00:35+00', 2000), (1, '2026-01-01 10:01:05+00', 3000)")
    rows = q(dsn, "SELECT rpm, n FROM samples_1m ORDER BY bucket")
    assert [(r[0], r[1]) for r in rows] == [(1500, 2), (3000, 1)]


def test_discover_reads_directives():
    migs = {m.path.name: m for m in migrate.discover(MIGRATIONS)}
    assert migs["003_samples_1m.sql"].transaction is False
    assert migs["003_samples_1m.sql"].requires == "timescaledb"
    assert migs["003_samples_1m.plain.sql"].requires == "!timescaledb"
    assert migs["001_schema.sql"].requires is None


def test_bad_file_name_rejected(tmp_path):
    (tmp_path / "1_x.sql").write_text("SELECT 1;")
    with pytest.raises(ValueError):
        migrate.discover(tmp_path)


def test_failed_migration_rolls_back_and_is_not_recorded(timescale, tmp_path):
    dsn = timescale.new_db()
    (tmp_path / "001_ok.sql").write_text("CREATE TABLE a(x int);")
    (tmp_path / "002_bad.sql").write_text("CREATE TABLE b(x int);\nSELECT nope_not_a_function();")
    with pytest.raises(asyncpg.UndefinedFunctionError):
        run(migrate.migrate(dsn, tmp_path))
    assert "b" not in tables(dsn) and "a" in tables(dsn)
    assert [r[0] for r in q(dsn, "SELECT version FROM schema_migrations")] == ["001_ok"]
