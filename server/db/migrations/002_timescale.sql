-- mtf: requires timescaledb
-- 002: TimescaleDB features. Skipped on plain PostgreSQL (see 003).
CREATE EXTENSION IF NOT EXISTS timescaledb;

SELECT create_hypertable('samples', by_range('ts', INTERVAL '7 days'), migrate_data => true);

ALTER TABLE samples SET (
    timescaledb.compress,
    timescaledb.compress_segmentby = 'device_id',
    timescaledb.compress_orderby = 'ts'
);
SELECT add_compression_policy('samples', INTERVAL '7 days');
