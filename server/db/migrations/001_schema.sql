-- 001: core schema. Runs on plain PostgreSQL 16 and on TimescaleDB.
-- Timestamps are timestamptz; the API converts to/from epoch milliseconds (docs/contract).

CREATE TABLE devices (
    id            serial PRIMARY KEY,
    name          text NOT NULL UNIQUE,
    token_sha256  text NOT NULL UNIQUE,
    created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE samples (
    device_id     integer NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    ts            timestamptz NOT NULL,
    rpm           real,
    kph           real,
    coolant_c     real,
    iat_c         real,
    throttle_pct  real,
    load_pct      real,
    map_kpa       real,
    maf_gs        real,
    stft_pct      real,
    ltft_pct      real,
    battery_v     real,
    engine_run_s  integer,
    lat           double precision,
    lon           double precision,
    boot_id       text,
    time_synced   boolean NOT NULL DEFAULT true,
    received_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (device_id, ts)
);
CREATE INDEX samples_received_idx ON samples (received_at);

CREATE TABLE trips (
    id               bigserial PRIMARY KEY,
    device_id        integer NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    start_ts         timestamptz NOT NULL,
    end_ts           timestamptz NOT NULL,
    km               real NOT NULL DEFAULT 0,
    minutes          real NOT NULL DEFAULT 0,
    idle_minutes     real NOT NULL DEFAULT 0,
    avg_kph          real,
    max_kph          real,
    l_per_100km_est  real,
    status           text NOT NULL DEFAULT 'unknown', -- worst evaluation status, written by the rules engine
    boot_id          text,
    sample_count     integer NOT NULL DEFAULT 0,
    open             boolean NOT NULL DEFAULT true, -- false once 5 min passed without samples
    updated_at       timestamptz NOT NULL DEFAULT now(),
    UNIQUE (device_id, start_ts)
);
CREATE INDEX trips_start_idx ON trips (start_ts DESC);

CREATE TABLE evaluations (
    trip_id  bigint NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
    rule     text NOT NULL,
    value    real,
    status   text NOT NULL,           -- ok | warning | critical | unknown
    detail   jsonb NOT NULL DEFAULT '{}'::jsonb,
    PRIMARY KEY (trip_id, rule)
);

CREATE TABLE dtc_events (
    device_id  integer NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    ts         timestamptz NOT NULL,
    code       text NOT NULL,
    state      text NOT NULL,         -- active | cleared
    PRIMARY KEY (device_id, ts, code)
);

CREATE TABLE rules (
    key         text PRIMARY KEY,
    params      jsonb NOT NULL,
    updated_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE fuel_log (
    id           bigserial PRIMARY KEY,
    ts           timestamptz NOT NULL,
    litres       real NOT NULL CHECK (litres > 0),
    odometer_km  real NOT NULL CHECK (odometer_km >= 0),
    created_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE notifications_sent (
    id        bigserial PRIMARY KEY,
    rule      text NOT NULL,
    status    text NOT NULL,
    trip_id   bigint REFERENCES trips(id) ON DELETE SET NULL,
    channel   text NOT NULL,
    message   text NOT NULL DEFAULT '',
    sent_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX notifications_rule_idx ON notifications_sent (rule, sent_at DESC);

CREATE TABLE worker_state (
    key    text PRIMARY KEY,
    value  jsonb NOT NULL
);
