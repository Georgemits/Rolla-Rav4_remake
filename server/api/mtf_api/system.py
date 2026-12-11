"""Read-only system view for Υγεία → Σύστημα (D-027): GET /api/system.

Three sources, none of which the app can change:
- the host: `make doctor` runs on the server every 5 minutes (systemd timer installed by `make init`)
  and writes ${DATA_DIR}/status/doctor.json, mounted read-only here. The api never touches Docker or
  the host itself;
- each Pi: its own status, POSTed to /ingest/status (route in main.py) and kept on its device row;
- recent problems: the `events` table, written by the api (refused uploads) and the worker
  (failed notifications, failed passes).
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from fastapi import APIRouter, Request

log = logging.getLogger("mtf.api")

TS_MS = "(extract(epoch FROM {c}) * 1000)::bigint"
EVENTS_SHOWN = 50
LEVELS = ("ok", "warn", "fail")

RECORD_SQL = """
WITH bumped AS (
    UPDATE events SET count = count + 1, last_at = now()
    WHERE id = (SELECT id FROM events WHERE source = $1 AND message = $3
                AND last_at > now() - interval '10 minutes' ORDER BY id DESC LIMIT 1)
    RETURNING id)
INSERT INTO events (source, level, message) SELECT $1, $2, $3 WHERE NOT EXISTS (SELECT 1 FROM bumped)
"""


async def record(pool, source: str, level: str, message: str) -> None:
    """Remember a problem for the system view. Never raises: a failing log must not fail the request."""
    try:
        await pool.execute(RECORD_SQL, source, level, message[:300])
    except Exception as e:  # noqa: BLE001
        log.warning("cannot record event", extra={"error": str(e)})


def read_host_report(path: Path) -> tuple[dict | None, str | None]:
    """(report, why it is missing). Only the fields the app shows, with every value as text."""
    try:
        raw = json.loads(path.read_text())
    except FileNotFoundError:
        return None, "missing"
    except (OSError, ValueError):
        return None, "unreadable"
    if not isinstance(raw, dict) or not isinstance(raw.get("checks"), list) or not isinstance(raw.get("at"), int):
        return None, "unreadable"
    checks = [{"level": c["level"] if c.get("level") in LEVELS else "warn",
               **{k: str(c.get(k, ""))[:300] for k in ("name", "detail", "fix")}}
              for c in raw["checks"][:60] if isinstance(c, dict)]
    return {"at": raw["at"], "version": str(raw.get("version", ""))[:32], "checks": checks}, None


def router(pool, report_path: Path) -> APIRouter:
    r = APIRouter()

    @r.get("/api/system")
    async def system(request: Request):
        settings = request.app.state.settings
        host, host_missing = read_host_report(report_path)
        p = pool(request)
        devices = await p.fetch(
            "SELECT name, sw, " + TS_MS.format(c="last_seen_at") + " AS last_seen, status, "
            + TS_MS.format(c="status_at") + " AS status_at FROM devices ORDER BY name")
        events = await p.fetch(
            "SELECT " + TS_MS.format(c="at") + " AS at, " + TS_MS.format(c="last_at") + " AS last_at, "
            "source, level, message, count FROM events ORDER BY last_at DESC LIMIT $1", EVENTS_SHOWN)
        worker = await p.fetchval("SELECT value FROM worker_state WHERE key = 'last_pass'")
        worker = json.loads(worker) if isinstance(worker, str) else worker
        return {
            "version": settings.version,
            "now": int(time.time() * 1000),
            "host": host,
            "host_missing": host_missing,
            "worker_last_pass": worker.get("at") if isinstance(worker, dict) else None,
            "devices": [{**{k: d[k] for k in ("name", "sw", "last_seen", "status_at")},
                         "status": json.loads(d["status"]) if isinstance(d["status"], str) else d["status"]}
                        for d in devices],
            "events": [dict(e) for e in events],
        }

    return r
