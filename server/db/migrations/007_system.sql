-- 007: read-only system view (Υγεία → Σύστημα, D-027).
-- Each Pi reports its own state (POST /ingest/status); the newest report is kept on its device row.
ALTER TABLE devices ADD COLUMN status jsonb;
ALTER TABLE devices ADD COLUMN status_at timestamptz;

-- Recent problems seen by the api and the worker (refused uploads, failed notifications, failed worker
-- passes). The same message within 10 minutes only bumps `count` and `last_at`. The worker keeps the newest 200.
CREATE TABLE events (
    id        bigserial PRIMARY KEY,
    at        timestamptz NOT NULL DEFAULT now(),
    last_at   timestamptz NOT NULL DEFAULT now(),
    source    text NOT NULL,
    level     text NOT NULL CHECK (level IN ('warning', 'error')),
    message   text NOT NULL,
    count     integer NOT NULL DEFAULT 1
);
CREATE INDEX events_last_at ON events (last_at DESC);
