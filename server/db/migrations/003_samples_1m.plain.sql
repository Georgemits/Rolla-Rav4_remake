-- mtf: requires !timescaledb
-- 003 (plain PostgreSQL): same columns as the continuous aggregate, as an ordinary view.
CREATE VIEW samples_1m AS
SELECT device_id,
       date_bin(INTERVAL '1 minute', ts, TIMESTAMPTZ '2000-01-01') AS bucket,
       avg(rpm) AS rpm, avg(kph) AS kph, avg(coolant_c) AS coolant_c, avg(iat_c) AS iat_c,
       avg(throttle_pct) AS throttle_pct, avg(load_pct) AS load_pct, avg(map_kpa) AS map_kpa,
       avg(maf_gs) AS maf_gs, avg(stft_pct) AS stft_pct, avg(ltft_pct) AS ltft_pct,
       avg(battery_v) AS battery_v, max(engine_run_s) AS engine_run_s,
       avg(lat) AS lat, avg(lon) AS lon, count(*) AS n
FROM samples
GROUP BY device_id, bucket;
