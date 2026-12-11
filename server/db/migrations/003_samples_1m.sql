-- mtf: requires timescaledb
-- mtf: no-transaction
-- 003: 1-minute continuous aggregate (real-time: includes not-yet-materialized rows).
CREATE MATERIALIZED VIEW samples_1m
WITH (timescaledb.continuous, timescaledb.materialized_only = false) AS
SELECT device_id,
       time_bucket(INTERVAL '1 minute', ts) AS bucket,
       avg(rpm) AS rpm, avg(kph) AS kph, avg(coolant_c) AS coolant_c, avg(iat_c) AS iat_c,
       avg(throttle_pct) AS throttle_pct, avg(load_pct) AS load_pct, avg(map_kpa) AS map_kpa,
       avg(maf_gs) AS maf_gs, avg(stft_pct) AS stft_pct, avg(ltft_pct) AS ltft_pct,
       avg(battery_v) AS battery_v, max(engine_run_s) AS engine_run_s,
       avg(lat) AS lat, avg(lon) AS lon, count(*) AS n
FROM samples
GROUP BY device_id, bucket
WITH NO DATA;

SELECT add_continuous_aggregate_policy('samples_1m',
    start_offset => INTERVAL '30 days', end_offset => INTERVAL '1 minute',
    schedule_interval => INTERVAL '5 minutes');
