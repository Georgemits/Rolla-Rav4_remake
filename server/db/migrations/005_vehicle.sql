-- 005: Υγεία + Ρυθμίσεις. Device last contact / software / last DTC read; raw fuel estimate per trip
-- (litres at the default VE) so the fuel-log calibration can rescale l/100 km without re-reading samples.
ALTER TABLE devices ADD COLUMN last_seen_at timestamptz;
ALTER TABLE devices ADD COLUMN sw text;
ALTER TABLE devices ADD COLUMN dtc_checked_at timestamptz;
ALTER TABLE trips ADD COLUMN fuel_l_raw real;
