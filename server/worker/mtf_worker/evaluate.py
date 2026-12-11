"""Evaluation of finished trips and status-change notifications, against the database.

A trip is finished when it is closed (5 min without samples) or a later trip of the same device exists
(new boot_id). It is (re)evaluated when it changed since its last evaluation (late backlog).

Notifications are stateless per pass: for each rule, the newest known status (the latest trip whose
evaluation is not 'unknown') is compared with the last status sent (notifications_sent, default 'ok').
A difference is sent once per channel; a failed send is not recorded, so the next pass retries it.
"""
from __future__ import annotations

import json
import logging

import asyncpg

from . import events, notify, rules

log = logging.getLogger("mtf.worker.rules")
TS_MS = "(extract(epoch FROM {c}) * 1000)::bigint"
SAMPLE_COLS = ", ".join(rules.METRICS)


async def load_params(c: asyncpg.Connection, defaults: dict) -> dict:
    rows = await c.fetch("SELECT key, params FROM rules")
    overrides = {r["key"]: json.loads(r["params"]) if isinstance(r["params"], str) else r["params"] for r in rows}
    return rules.merge(defaults, overrides)


async def baseline(c: asyncpg.Connection, device_id: int, before_ms: int, n: int, warm_c: float) -> rules.Baseline:
    prev = await c.fetch(
        "SELECT id, start_ts, end_ts FROM trips WHERE device_id = $1 AND NOT open "
        "AND start_ts < TIMESTAMPTZ 'epoch' + $2 * INTERVAL '1 ms' ORDER BY start_ts DESC LIMIT $3",
        device_id, before_ms, n)
    b = rules.Baseline(trips=len(prev))
    if not prev:
        return b
    ids = [r["id"] for r in prev]
    pct_cols = ", ".join(f"percentile_cont(0.05) WITHIN GROUP (ORDER BY s.{m}) AS {m}_p5, "
                         f"percentile_cont(0.95) WITHIN GROUP (ORDER BY s.{m}) AS {m}_p95" for m in rules.METRICS)
    row = await c.fetchrow(
        f"SELECT {pct_cols} FROM samples s JOIN trips t ON s.device_id = t.device_id "
        "AND s.ts BETWEEN t.start_ts AND t.end_ts WHERE t.id = ANY($1::bigint[]) AND s.coolant_c >= $2",
        ids, warm_c)
    for m in rules.METRICS:
        if row and row[f"{m}_p5"] is not None:
            b.pct[m] = (row[f"{m}_p5"], row[f"{m}_p95"])
    for r in await c.fetch(
            "SELECT rule, value, detail FROM evaluations WHERE trip_id = ANY($1::bigint[]) "
            "AND rule IN ('warmup_time', 'idle_stability') AND status <> 'unknown'", ids):
        d = json.loads(r["detail"]) if isinstance(r["detail"], str) else r["detail"]
        if r["rule"] == "warmup_time" and d.get("reached") and d.get("start_iat_c") is not None:
            b.warmups.append((d["start_iat_c"], r["value"]))
        elif r["rule"] == "idle_stability" and d.get("mean") is not None:
            b.idle_means.append(d["mean"])
    return b


async def active_dtcs(c: asyncpg.Connection, device_id: int, at_ms: int) -> list[str]:
    rows = await c.fetch(
        "SELECT DISTINCT ON (code) code, state FROM dtc_events WHERE device_id = $1 "
        "AND ts <= TIMESTAMPTZ 'epoch' + $2 * INTERVAL '1 ms' ORDER BY code, ts DESC", device_id, at_ms)
    return [r["code"] for r in rows if r["state"] == "active"]


async def evaluate_trip(c: asyncpg.Connection, trip: asyncpg.Record, params: dict, defaults: dict) -> str:
    rows = [dict(r) for r in await c.fetch(
        f"SELECT {TS_MS.format(c='ts')} AS ts, {SAMPLE_COLS} FROM samples WHERE device_id = $1 "
        "AND ts BETWEEN $2 AND $3 ORDER BY ts", trip["device_id"], trip["start_ts"], trip["end_ts"])]
    bl = defaults["baseline"]
    base = await baseline(c, trip["device_id"], trip["start_ms"], bl["trips"], params["coolant_max"]["warm_c"])
    dtcs = await active_dtcs(c, trip["device_id"], trip["end_ms"])
    results = rules.evaluate(rows, params, base, dtcs, bl["min_trips"])
    status = rules.worst(r.status for r in results)
    async with c.transaction():
        for r in results:
            await c.execute(
                "INSERT INTO evaluations (trip_id, rule, value, status, detail) VALUES ($1, $2, $3, $4, $5::jsonb) "
                "ON CONFLICT (trip_id, rule) DO UPDATE SET value = EXCLUDED.value, status = EXCLUDED.status, "
                "detail = EXCLUDED.detail", trip["id"], r.rule, r.value, r.status,
                json.dumps({**r.detail, "baseline_trips": base.trips}))
        await c.execute("DELETE FROM evaluations WHERE trip_id = $1 AND NOT (rule = ANY($2::text[]))",
                        trip["id"], [r.rule for r in results])
        await c.execute("UPDATE trips SET status = $2, evaluated_at = greatest(now(), updated_at) WHERE id = $1",
                        trip["id"], status)
    return status


async def evaluate_pending(c: asyncpg.Connection, defaults: dict) -> list[int]:
    params = await load_params(c, defaults)
    pending = await c.fetch(
        f"SELECT id, device_id, start_ts, end_ts, {TS_MS.format(c='start_ts')} AS start_ms, "
        f"{TS_MS.format(c='end_ts')} AS end_ms FROM trips t "
        "WHERE (NOT open OR EXISTS (SELECT 1 FROM trips l WHERE l.device_id = t.device_id AND l.start_ts > t.start_ts)) "
        "AND (evaluated_at IS NULL OR evaluated_at < updated_at) ORDER BY start_ts")
    done = []
    for t in pending:  # oldest first: each trip's baseline only uses trips before it
        status = await evaluate_trip(c, t, params, defaults)
        log.info("trip evaluated", extra={"trip": t["id"], "status": status})
        done.append(t["id"])
    return done


async def notify_changes(c: asyncpg.Connection, notifiers: list[notify.Notifier], rule_keys) -> list[tuple[str, str]]:
    """Send each rule's status change once per channel; each channel keeps its own last-sent state,
    so a channel that failed is retried next pass even if another channel delivered."""
    sent = []
    for rule in rule_keys:
        cur = await c.fetchrow(
            "SELECT e.trip_id, e.status, e.value, e.detail FROM evaluations e JOIN trips t ON t.id = e.trip_id "
            "WHERE e.rule = $1 AND e.status <> 'unknown' ORDER BY t.start_ts DESC LIMIT 1", rule)
        if cur is None:
            continue
        detail = json.loads(cur["detail"]) if isinstance(cur["detail"], str) else cur["detail"]
        m = notify.message(rule, cur["status"], cur["value"], detail, cur["trip_id"])
        delivered = []
        for n in notifiers:
            last = await c.fetchval("SELECT status FROM notifications_sent WHERE rule = $1 AND channel = $2 "
                                    "ORDER BY id DESC LIMIT 1", rule, n.channel) or "ok"
            if cur["status"] == last:
                continue
            try:
                n.send(m)
            except Exception as e:  # noqa: BLE001 - one channel failing must not stop the others
                log.warning("notification failed", extra={"channel": n.channel, "rule": rule, "error": str(e)})
                await events.record(c, "warning", f"notification via {n.channel} failed: {e}")
                continue  # not recorded: retried next pass
            await c.execute("INSERT INTO notifications_sent (rule, status, trip_id, channel, message) "
                            "VALUES ($1, $2, $3, $4, $5)", rule, cur["status"], cur["trip_id"], n.channel,
                            f"{m.title}\n{m.body}")
            delivered.append(n.channel)
        if delivered:
            log.info("notification sent", extra={"rule": rule, "status": cur["status"], "channels": delivered})
            sent.append((rule, cur["status"]))
    return sent
