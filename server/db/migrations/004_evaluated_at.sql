-- 004: rules engine bookkeeping. A trip is (re)evaluated when it is finished and changed since.
ALTER TABLE trips ADD COLUMN evaluated_at timestamptz;
CREATE INDEX trips_pending_eval_idx ON trips (start_ts) WHERE evaluated_at IS NULL;
