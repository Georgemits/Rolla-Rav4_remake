"""Problems the worker saw, for Υγεία → Σύστημα (D-027). Same table and de-duplication as the api's
mtf_api/system.py: the same message within 10 minutes only bumps its count."""
from __future__ import annotations

import logging
import time

log = logging.getLogger("mtf.worker")
KEEP = 200

RECORD_SQL = """
WITH bumped AS (
    UPDATE events SET count = count + 1, last_at = now()
    WHERE id = (SELECT id FROM events WHERE source = $1 AND message = $3
                AND last_at > now() - interval '10 minutes' ORDER BY id DESC LIMIT 1)
    RETURNING id)
INSERT INTO events (source, level, message) SELECT $1, $2, $3 WHERE NOT EXISTS (SELECT 1 FROM bumped)
"""


async def record(conn, level: str, message: str) -> None:
    """Never raises: the system view must not break the worker."""
    try:
        await conn.execute(RECORD_SQL, "worker", level, message[:300])
    except Exception as e:  # noqa: BLE001
        log.warning("cannot record event", extra={"error": str(e)})


async def pass_done(conn) -> None:
    """After every completed pass: the time it ended (shown as the worker's heartbeat), and trim the events."""
    await conn.execute("INSERT INTO worker_state (key, value) VALUES ('last_pass', $1::jsonb) "
                       "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                       '{"at": %d}' % int(time.time() * 1000))
    await conn.execute("DELETE FROM events WHERE id IN (SELECT id FROM events ORDER BY last_at DESC OFFSET $1)", KEEP)
