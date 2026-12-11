"""FastAPI app. One process serves every route; Caddy splits them across the two ports:
UI port → /api/*, /healthz;  ingest port → POST /ingest, POST /ingest/status, GET /healthz.

Run: uvicorn --factory mtf_api.main:create_app --host 0.0.0.0 --port 8000
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from contextlib import asynccontextmanager

import asyncpg
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import ValidationError

from . import migrate, system, ui, vehicle
from .config import Settings
from .live import Broker
from .logs import setup_logging
from .models import METRICS, IngestRequest, IngestResponse, NodeStatus

log = logging.getLogger("mtf.api")

SAMPLE_COLS = METRICS  # rpm … lon, in contract order
_PG_TYPES = {"engine_run_s": "integer", "lat": "float8", "lon": "float8"}


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class RateLimiter:
    """Token bucket per device: `rate` requests/s, bursts up to `burst`."""

    def __init__(self, rate: float, burst: int, clock=time.monotonic):
        self.rate, self.burst, self.clock = rate, burst, clock
        self.buckets: dict[int, tuple[float, float]] = {}

    def allow(self, key: int) -> bool:
        now = self.clock()
        tokens, last = self.buckets.get(key, (float(self.burst), now))
        tokens = min(self.burst, tokens + (now - last) * self.rate)
        if tokens < 1:
            self.buckets[key] = (tokens, now)
            return False
        self.buckets[key] = (tokens - 1, now)
        return True


INSERT_SQL = (
    "INSERT INTO samples (device_id, ts, " + ", ".join(SAMPLE_COLS) + ", boot_id, time_synced) "
    "SELECT $1, TIMESTAMPTZ 'epoch' + u.t * INTERVAL '1 millisecond', "
    + ", ".join(f"u.{c}" for c in SAMPLE_COLS)
    + ", $2, $3 FROM unnest($4::bigint[], "
    + ", ".join(f"${i + 5}::{_PG_TYPES.get(c, 'real')}[]" for i, c in enumerate(SAMPLE_COLS))
    + ") AS u(t, " + ", ".join(SAMPLE_COLS) + ") "
    "ON CONFLICT DO NOTHING RETURNING (extract(epoch FROM ts) * 1000)::bigint AS t"
)

TS_MS = "(extract(epoch FROM {c}) * 1000)::bigint"

TRIP_COLS = (
    "t.id, t.device_id, d.name AS device, " + TS_MS.format(c="t.start_ts") + " AS start_ts, "
    + TS_MS.format(c="t.end_ts") + " AS end_ts, t.km, t.minutes, t.idle_minutes, t.avg_kph, t.max_kph, "
    "t.l_per_100km_est, t.sample_count, t.open, "
    "COALESCE((SELECT CASE max(CASE e.status WHEN 'critical' THEN 3 WHEN 'warning' THEN 2 "
    "WHEN 'ok' THEN 1 ELSE 0 END) WHEN 3 THEN 'critical' WHEN 2 THEN 'warning' WHEN 1 THEN 'ok' "
    "ELSE 'unknown' END FROM evaluations e WHERE e.trip_id = t.id), 'unknown') AS status"
)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    setup_logging()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if settings.run_migrations:
            applied = await migrate.migrate(settings.database_url, settings.migrations_dir)
            if applied:
                log.info("migrations applied", extra={"versions": applied})
        app.state.pool = await asyncpg.create_pool(settings.database_url, min_size=1, max_size=10)
        app.state.broker.last_ts = await app.state.pool.fetchval(
            "SELECT " + TS_MS.format(c="max(ts)") + " FROM samples")
        log.info("api started", extra={"version": settings.version})
        yield
        app.state.broker.close()
        await app.state.pool.close()

    app = FastAPI(title="mikethefreak telemetry", version=settings.version, lifespan=lifespan,
                  docs_url="/api/docs", openapi_url="/api/openapi.json", redoc_url=None)
    app.state.settings = settings
    app.state.broker = Broker()
    app.state.limiter = RateLimiter(settings.rate_per_s, settings.rate_burst)

    def pool(request: Request) -> asyncpg.Pool:
        return request.app.state.pool

    # ------------------------------------------------------------ health

    @app.get("/healthz")
    async def healthz(request: Request):
        try:
            async with pool(request).acquire(timeout=2) as c:
                await c.fetchval("SELECT 1", timeout=2)
        except Exception as e:  # noqa: BLE001 - any DB failure means not healthy
            return JSONResponse({"status": "error", "db": False, "error": type(e).__name__}, status_code=503)
        return {"status": "ok", "db": True, "version": settings.version}

    # ------------------------------------------------------------ ingest

    async def device_for(request: Request) -> tuple[int, str]:
        auth = request.headers.get("authorization", "")
        if not auth.lower().startswith("bearer ") or not auth[7:].strip():
            raise HTTPException(401, "missing bearer token")
        # Looked up on every request (unique index, cheap) so a rotated or deleted token stops at once.
        row = await pool(request).fetchrow("SELECT id, name FROM devices WHERE token_sha256 = $1",
                                           token_hash(auth[7:].strip()))
        if row is None:
            raise HTTPException(401, "unknown device token")
        return row["id"], row["name"]

    async def read_limited(request: Request) -> bytes:
        cl = request.headers.get("content-length")
        if cl and cl.isdigit() and int(cl) > settings.max_body_bytes:
            raise HTTPException(413, f"body larger than {settings.max_body_bytes} bytes")
        body = bytearray()
        async for chunk in request.stream():
            body += chunk
            if len(body) > settings.max_body_bytes:
                raise HTTPException(413, f"body larger than {settings.max_body_bytes} bytes")
        return bytes(body)

    def refusal(request: Request, e: HTTPException) -> str | None:
        """The events line for a refused upload (Υγεία → Σύστημα); None for what is not a problem."""
        who = getattr(request.state, "device", None)
        if e.status_code == 401:
            return f"upload refused: {e.detail} (a card with an old token? make card, or rotate-token.sh)"
        if e.status_code in (413, 422):
            d = e.detail
            if isinstance(d, list) and d and isinstance(d[0], dict):
                d = f"{'.'.join(str(x) for x in d[0].get('loc', []))}: {d[0].get('msg', '')}"
            return f"upload from {who or '?'} refused ({e.status_code}): {d}"
        return None

    @app.post("/ingest", response_model=IngestResponse)
    async def ingest(request: Request):
        try:
            return await ingest_batch(request)
        except HTTPException as e:
            if msg := refusal(request, e):
                await system.record(pool(request), "api", "warning" if e.status_code == 401 else "error", msg)
            raise

    @app.post("/ingest/status")
    async def node_status(request: Request):
        """The Pi's own health report (contract: node-status.schema.json), kept on its device row."""
        device_id, _ = await device_for(request)
        if not request.app.state.limiter.allow(device_id):
            raise HTTPException(429, "rate limit", headers={"Retry-After": "1"})
        raw = await read_limited(request)
        try:
            st = NodeStatus.model_validate_json(raw)
        except ValidationError as e:
            raise HTTPException(422, json.loads(e.json(include_url=False))) from e
        await pool(request).execute(
            "UPDATE devices SET status = $2::jsonb, status_at = now(), sw = coalesce($3, sw) WHERE id = $1",
            device_id, st.model_dump_json(exclude_none=True), st.sw)
        return {"ok": True}

    async def ingest_batch(request: Request):
        device_id, device_name = await device_for(request)
        request.state.device = device_name
        if not request.app.state.limiter.allow(device_id):
            raise HTTPException(429, "rate limit", headers={"Retry-After": "1"})
        raw = await read_limited(request)
        try:
            data = json.loads(raw)
        except ValueError as e:
            raise HTTPException(422, f"invalid JSON: {e}") from e
        if isinstance(data, dict) and isinstance(data.get("samples"), list) \
                and len(data["samples"]) > settings.max_samples:
            raise HTTPException(413, f"more than {settings.max_samples} samples")
        try:
            body = IngestRequest.model_validate(data)
        except ValidationError as e:
            raise HTTPException(422, json.loads(e.json(include_url=False))) from e
        now_ms = int(time.time() * 1000)
        for s in body.samples:
            if s.ts > now_ms + settings.max_future_ms:
                raise HTTPException(422, f"ts {s.ts} is more than 1 day in the future")
            if s.ts < settings.min_ts_ms:
                raise HTTPException(422, f"ts {s.ts} is before 2020: unsynced clock not rebased")
        if body.device != device_name:
            log.warning("device name differs from token", extra={"body": body.device, "token": device_name})

        samples = sorted({s.ts: s for s in reversed(body.samples)}.values(), key=lambda s: s.ts)  # first wins
        in_batch_dups = len(body.samples) - len(samples)
        args = [device_id, body.boot_id, body.time_synced, [s.ts for s in samples]]
        args += [[getattr(s, c) for s in samples] for c in SAMPLE_COLS]
        async with pool(request).acquire() as c:
            async with c.transaction():
                rows = await c.fetch(INSERT_SQL, *args) if samples else []
                if body.dtc is not None:
                    at = samples[-1].ts if samples else now_ms
                    await record_dtcs(c, device_id, sorted(set(body.dtc)), at)
                await c.execute(
                    "UPDATE devices SET last_seen_at = now(), sw = coalesce($2, sw), "
                    "dtc_checked_at = CASE WHEN $3 THEN now() ELSE dtc_checked_at END WHERE id = $1",
                    device_id, body.sw, body.dtc is not None)
        accepted_ts = {r["t"] for r in rows}
        broker = request.app.state.broker
        broker.seen_ingest()
        for s in samples:
            if s.ts in accepted_ts:
                broker.publish(s.model_dump())
        res = {"accepted": len(accepted_ts), "duplicates": len(samples) - len(accepted_ts) + in_batch_dups}
        log.info("ingest", extra={"device": device_name, **res, "time_synced": body.time_synced})
        return res

    # ------------------------------------------------------------ live (SSE)

    @app.get("/api/live")
    async def live(request: Request):
        broker: Broker = request.app.state.broker
        queue = broker.subscribe()

        def status() -> str:
            return "event: status\ndata: " + json.dumps(
                {"last_ts": broker.last_ts, "connected": broker.connected(settings.connected_window_s)}) + "\n\n"

        async def stream():
            try:
                yield "retry: 3000\n\n" + status()
                next_status = time.monotonic() + settings.status_interval_s
                while True:
                    timeout = max(0.0, next_status - time.monotonic())
                    try:
                        item = await asyncio.wait_for(queue.get(), timeout=timeout)
                    except asyncio.TimeoutError:
                        item = None
                    if item is Broker.CLOSED or await request.is_disconnected():
                        return
                    if item is not None:
                        yield "event: sample\ndata: " + json.dumps(item) + "\n\n"
                    if time.monotonic() >= next_status:
                        yield status()
                        next_status = time.monotonic() + settings.status_interval_s
            finally:
                broker.unsubscribe(queue)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    # ------------------------------------------------------------ trips

    @app.get("/api/trips")
    async def trips(request: Request, from_: int | None = Query(None, alias="from"),
                    to: int | None = None, limit: int = Query(50, ge=1, le=500)):
        rows = await pool(request).fetch(
            "SELECT " + TRIP_COLS + " FROM trips t JOIN devices d ON d.id = t.device_id "
            "WHERE ($1::bigint IS NULL OR t.end_ts >= TIMESTAMPTZ 'epoch' + $1 * INTERVAL '1 millisecond') "
            "AND ($2::bigint IS NULL OR t.start_ts <= TIMESTAMPTZ 'epoch' + $2 * INTERVAL '1 millisecond') "
            "ORDER BY t.start_ts DESC LIMIT $3", from_, to, limit)
        return {"trips": [dict(r) for r in rows]}

    async def trip_row(request: Request, trip_id: int):
        row = await pool(request).fetchrow(
            "SELECT " + TRIP_COLS + " FROM trips t JOIN devices d ON d.id = t.device_id WHERE t.id = $1", trip_id)
        if row is None:
            raise HTTPException(404, "no such trip")
        return row

    @app.get("/api/trips/{trip_id}")
    async def trip(request: Request, trip_id: int):
        return dict(await trip_row(request, trip_id))

    @app.get("/api/trips/{trip_id}/samples")
    async def trip_samples(request: Request, trip_id: int, fields: str = "rpm,kph",
                           resolution: str = Query("raw", pattern="^(raw|10s|1m)$")):
        wanted = [f.strip() for f in fields.split(",") if f.strip()]
        bad = [f for f in wanted if f not in METRICS]
        if bad or not wanted:
            raise HTTPException(422, f"unknown fields {bad}; allowed: {METRICS}")
        t = await trip_row(request, trip_id)
        rng = ("device_id = $1 AND {c} >= TIMESTAMPTZ 'epoch' + $2 * INTERVAL '1 millisecond' "
               "AND {c} <= TIMESTAMPTZ 'epoch' + $3 * INTERVAL '1 millisecond'")
        if resolution == "raw":
            sql = ("SELECT " + TS_MS.format(c="ts") + " AS ts, " + ", ".join(wanted) + " FROM samples WHERE "
                   + rng.format(c="ts") + " ORDER BY ts")
        elif resolution == "10s":
            b = "date_bin(INTERVAL '10 seconds', ts, TIMESTAMPTZ '2000-01-01')"
            sql = ("SELECT " + TS_MS.format(c=b) + " AS ts, " + ", ".join(f"avg({f})::float8 AS {f}" for f in wanted)
                   + " FROM samples WHERE " + rng.format(c="ts") + f" GROUP BY {b} ORDER BY {b}")
        else:
            sql = ("SELECT " + TS_MS.format(c="bucket") + " AS ts, " + ", ".join(f"{f}::float8 AS {f}" for f in wanted)
                   + " FROM samples_1m WHERE " + rng.format(c="bucket") + " ORDER BY bucket")
        rows = await pool(request).fetch(sql, t["device_id"], t["start_ts"], t["end_ts"])
        out = {"trip_id": trip_id, "resolution": resolution, "fields": wanted, "ts": [r["ts"] for r in rows]}
        for f in wanted:
            out[f] = [None if r[f] is None else round(float(r[f]), 2) for r in rows]
        return out

    @app.get("/api/trips/{trip_id}/evaluation")
    async def trip_evaluation(request: Request, trip_id: int):
        await trip_row(request, trip_id)
        rows = await pool(request).fetch(
            "SELECT rule, value, status, detail FROM evaluations WHERE trip_id = $1 ORDER BY rule", trip_id)
        return {"trip_id": trip_id, "rules": [
            {**dict(r), "detail": json.loads(r["detail"]) if isinstance(r["detail"], str) else r["detail"]}
            for r in rows]}

    app.include_router(vehicle.router(pool))
    app.include_router(ui.router(pool))
    app.include_router(system.router(pool, settings.host_report))
    return app


async def record_dtcs(c: asyncpg.Connection, device_id: int, codes: list[str], at_ms: int) -> None:
    """Store DTC state changes: 'active' when a code appears, 'cleared' when it disappears."""
    rows = await c.fetch(
        "SELECT DISTINCT ON (code) code, state FROM dtc_events WHERE device_id = $1 ORDER BY code, ts DESC",
        device_id)
    active = {r["code"] for r in rows if r["state"] == "active"}
    changes = [(code, "active") for code in codes if code not in active]
    changes += [(code, "cleared") for code in sorted(active) if code not in codes]
    for code, state in changes:
        await c.execute(
            "INSERT INTO dtc_events (device_id, ts, code, state) "
            "VALUES ($1, TIMESTAMPTZ 'epoch' + $2 * INTERVAL '1 millisecond', $3, $4) ON CONFLICT DO NOTHING",
            device_id, at_ms, code, state)
