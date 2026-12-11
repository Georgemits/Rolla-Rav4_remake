"""Υγεία + Ρυθμίσεις endpoints: editable rule thresholds, fuel log, vehicle health, devices.

Rule defaults come from the worker's rules.default.yaml (also copied into the api image); the
`rules` table holds overrides. Only the thresholds listed in EDITABLE can be changed from the UI,
and they are validated here (the form validates too, but the server is the authority): HTTP 422
with one Greek message per bad field.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import yaml
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

TS_MS = "(extract(epoch FROM {c}) * 1000)::bigint"
MS = "TIMESTAMPTZ 'epoch' + ${} * INTERVAL '1 millisecond'"


def _defaults_file() -> Path:
    env = os.environ.get("MTF_RULES_FILE")
    if env:
        return Path(env)
    here = Path(__file__).resolve()
    for p in (here.parents[1] / "rules.default.yaml", here.parents[2] / "worker" / "rules.default.yaml"):
        if p.exists():
            return p
    return here.parents[1] / "rules.default.yaml"


def load_defaults() -> dict:
    return yaml.safe_load(_defaults_file().read_text())["rules"]


# rule → param → (min, max, Greek label, unit). Cross-field checks are in validate().
EDITABLE: dict[str, dict[str, tuple[float, float, str, str]]] = {
    "coolant_max": {"warn_c": (90, 125, "Ψυκτικό, warning", "°C"),
                    "crit_c": (95, 130, "Ψυκτικό, critical", "°C")},
    "fuel_trim": {"warn_pct": (1, 30, "Fuel trim, warning", "%"),
                  "crit_pct": (2, 40, "Fuel trim, critical", "%")},
    "charging": {"min_v": (12, 14.5, "Φόρτιση min", "V"),
                 "max_v": (13.5, 15.5, "Φόρτιση max", "V")},
}
CROSS = [  # (rule, lower param, higher param, message)
    ("coolant_max", "warn_c", "crit_c", "Το warning ψυκτικού πρέπει να είναι μικρότερο από το critical."),
    ("fuel_trim", "warn_pct", "crit_pct", "Το warning fuel trim πρέπει να είναι μικρότερο από το critical."),
    ("charging", "min_v", "max_v", "Το min τάσης πρέπει να είναι μικρότερο από το max."),
]

FUEL_MAX_L = 60  # Corolla E11 tank ~50 l
ODOMETER_MIN_KM = 1000


def _fmt(v: float) -> str:
    return f"{v:g}"


def validate(body: object, effective: dict) -> tuple[dict, list[dict]]:
    """Returns (changes {rule: {param: float}}, errors [{field, message}]); field is 'rule.param'."""
    errors: list[dict] = []
    changes: dict[str, dict[str, float]] = {}
    if not isinstance(body, dict):
        return {}, [{"field": "", "message": "Μη έγκυρο σώμα αιτήματος."}]
    for rule, params in body.items():
        if rule not in EDITABLE or not isinstance(params, dict):
            errors.append({"field": str(rule), "message": "Ο κανόνας δεν ρυθμίζεται από εδώ."})
            continue
        for name, v in params.items():
            field = f"{rule}.{name}"
            if name not in EDITABLE[rule]:
                errors.append({"field": field, "message": "Η παράμετρος δεν ρυθμίζεται από εδώ."})
                continue
            lo, hi, label, unit = EDITABLE[rule][name]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v in (float("inf"), float("-inf")):
                errors.append({"field": field, "message": f"{label}: δώσε αριθμό."})
                continue
            if not lo <= v <= hi:
                errors.append({"field": field, "message": f"{label}: πρέπει να είναι {_fmt(lo)}–{_fmt(hi)} {unit}."})
                continue
            changes.setdefault(rule, {})[name] = float(v)
    if not errors:
        for rule, a, b, msg in CROSS:
            if rule not in changes:
                continue
            merged = {**effective.get(rule, {}), **changes[rule]}
            if merged[a] >= merged[b]:
                errors.append({"field": f"{rule}.{a if a in changes[rule] else b}", "message": msg})
    return changes, errors


def router(pool) -> APIRouter:
    r = APIRouter()

    async def effective_rules(c) -> tuple[dict, dict]:
        defaults = load_defaults()
        overrides = {row["key"]: (json.loads(row["params"]) if isinstance(row["params"], str) else row["params"])
                     for row in await c.fetch("SELECT key, params FROM rules")}
        eff = {k: {**(v or {}), **overrides.get(k, {})} for k, v in defaults.items()}
        return eff, overrides

    def rules_body(eff: dict, overrides: dict) -> dict:
        return {
            "rules": {k: {p: eff[k][p] for p in ps} for k, ps in EDITABLE.items()},
            "limits": {k: {p: {"min": v[0], "max": v[1], "label": v[2], "unit": v[3]} for p, v in ps.items()}
                       for k, ps in EDITABLE.items()},
            "overridden": sorted(f"{k}.{p}" for k, ps in overrides.items() if k in EDITABLE for p in ps
                                 if p in EDITABLE[k]),
        }

    @r.get("/api/rules")
    async def get_rules(request: Request):
        async with pool(request).acquire() as c:
            return rules_body(*await effective_rules(c))

    @r.put("/api/rules")
    async def put_rules(request: Request):
        try:
            body = json.loads(await request.body())
        except ValueError:
            body = None
        async with pool(request).acquire() as c:
            async with c.transaction():
                eff, overrides = await effective_rules(c)
                changes, errors = validate(body, eff)
                if errors:
                    return JSONResponse({"detail": errors}, status_code=422)
                for rule, params in changes.items():
                    await c.execute(
                        "INSERT INTO rules (key, params, updated_at) VALUES ($1, $2::jsonb, now()) "
                        "ON CONFLICT (key) DO UPDATE SET params = rules.params || EXCLUDED.params, updated_at = now()",
                        rule, json.dumps(params))
                return rules_body(*await effective_rules(c))

    # ------------------------------------------------------------ fuel log

    async def fuel_body(c) -> dict:
        rows = await c.fetch("SELECT id, " + TS_MS.format(c="ts") + " AS ts, litres, odometer_km FROM fuel_log "
                             "ORDER BY ts DESC, id DESC LIMIT 50")
        cal = await c.fetchval("SELECT value FROM worker_state WHERE key = 'fuel_calibration'")
        cal = json.loads(cal) if isinstance(cal, str) else cal
        return {"entries": [dict(x) for x in rows],
                "calibration": cal or {"factor": 1.0, "ve": 0.8, "pairs": 0}}

    @r.get("/api/fuel")
    async def get_fuel(request: Request):
        async with pool(request).acquire() as c:
            return await fuel_body(c)

    @r.post("/api/fuel")
    async def post_fuel(request: Request):
        try:
            body = json.loads(await request.body())
        except ValueError:
            body = None
        errors = []
        if not isinstance(body, dict):
            body = {}
        litres, odo, ts = body.get("litres"), body.get("odometer_km"), body.get("ts")

        def number(v):
            return not isinstance(v, bool) and isinstance(v, (int, float)) and v == v and abs(v) != float("inf")
        if not number(litres):
            errors.append({"field": "litres", "message": "Συμπλήρωσε τα λίτρα."})
        elif not 0 < litres <= FUEL_MAX_L:
            errors.append({"field": "litres", "message": f"Τα λίτρα πρέπει να είναι 0–{FUEL_MAX_L} (ρεζερβουάρ ~50 l)."})
        if not number(odo):
            errors.append({"field": "odometer_km", "message": "Συμπλήρωσε τα χιλιόμετρα."})
        elif odo < ODOMETER_MIN_KM or odo > 2_000_000:
            errors.append({"field": "odometer_km", "message": "Βάλε την ένδειξη του οδόμετρου σε km."})
        now_ms = int(time.time() * 1000)
        if ts is None:
            ts = now_ms
        elif not number(ts) or ts > now_ms + 60_000 or ts < 1_577_836_800_000:
            errors.append({"field": "ts", "message": "Μη έγκυρη ημερομηνία."})
        async with pool(request).acquire() as c:
            async with c.transaction():
                if not errors:
                    prev = await c.fetchval("SELECT max(odometer_km) FROM fuel_log WHERE ts <= " + MS.format(1),
                                            int(ts))
                    nxt = await c.fetchval("SELECT min(odometer_km) FROM fuel_log WHERE ts > " + MS.format(1),
                                           int(ts))
                    if prev is not None and odo <= prev:
                        errors.append({"field": "odometer_km",
                                       "message": f"Το οδόμετρο πρέπει να είναι πάνω από το προηγούμενο ({prev:g} km)."})
                    elif nxt is not None and odo >= nxt:
                        errors.append({"field": "odometer_km",
                                       "message": f"Το οδόμετρο πρέπει να είναι κάτω από το επόμενο γέμισμα ({nxt:g} km)."})
                if errors:
                    return JSONResponse({"detail": errors}, status_code=422)
                await c.execute("INSERT INTO fuel_log (ts, litres, odometer_km) VALUES (" + MS.format(1) + ", $2, $3)",
                                int(ts), float(litres), float(odo))
                return JSONResponse(await fuel_body(c), status_code=201)

    # ------------------------------------------------------------ health

    @r.get("/api/vehicle/health")
    async def health(request: Request, weeks: int = 8):
        weeks = max(1, min(weeks, 52))
        async with pool(request).acquire() as c:
            trip = await c.fetchrow(
                "SELECT id, " + TS_MS.format(c="start_ts") + " AS start_ts, " + TS_MS.format(c="end_ts")
                + " AS end_ts, status FROM trips WHERE evaluated_at IS NOT NULL ORDER BY start_ts DESC LIMIT 1")
            rules = []
            if trip:
                rules = [{**dict(x), "detail": json.loads(x["detail"]) if isinstance(x["detail"], str) else x["detail"]}
                         for x in await c.fetch("SELECT rule, value, status, detail FROM evaluations "
                                                "WHERE trip_id = $1 ORDER BY rule", trip["id"])]
            dtcs = await c.fetch(
                "SELECT code, " + TS_MS.format(c="ts") + " AS since FROM (SELECT DISTINCT ON (device_id, code) "
                "device_id, code, state, ts FROM dtc_events ORDER BY device_id, code, ts DESC) x "
                "WHERE state = 'active' ORDER BY code")
            checked = await c.fetchval("SELECT " + TS_MS.format(c="max(dtc_checked_at)") + " FROM devices")
            # weekly mean LTFT at warm idle (the mockup's bars), oldest first
            ltft = await c.fetch(
                "SELECT " + TS_MS.format(c="date_trunc('week', ts)") + " AS week, avg(ltft_pct)::float8 AS ltft_pct, "
                "count(*) AS samples FROM samples WHERE ts >= date_trunc('week', now()) - ($1 - 1) * INTERVAL '1 week' "
                "AND ltft_pct IS NOT NULL AND coolant_c >= 80 AND coalesce(kph, 0) < 1 AND rpm > 0 "
                "GROUP BY 1 ORDER BY 1", weeks)
            return {
                "trip": dict(trip) if trip else None,
                "rules": rules,
                "dtc": {"active": [dict(x) for x in dtcs], "checked_ts": checked},
                "ltft_weekly": [{"week": x["week"], "ltft_pct": round(x["ltft_pct"], 2), "samples": x["samples"]}
                                for x in ltft],
            }

    @r.get("/api/devices")
    async def devices(request: Request):
        rows = await pool(request).fetch(
            "SELECT name, sw, " + TS_MS.format(c="created_at") + " AS created_at, "
            + TS_MS.format(c="last_seen_at") + " AS last_seen_at FROM devices ORDER BY name")
        return {"devices": [dict(x) for x in rows]}

    return r
