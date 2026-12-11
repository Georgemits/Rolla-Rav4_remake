"""PWA preferences stored on the server (D-024): GET/PUT /api/ui.

Today only the accent colour of Ρυθμίσεις → Εμφάνιση. The server keeps the id, never a colour value:
the ids below must match ACCENTS in server/web/src/lib/theme.ts (tests/test_ui_settings.py checks it).
Unknown ids are refused with HTTP 422 and a Greek message, like /api/rules.
"""
from __future__ import annotations

import json

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

ACCENT_IDS = ("purple", "blue", "teal", "pink", "silver")
DEFAULTS = {"accent": "purple"}


def validate(body: object) -> tuple[dict, list[dict]]:
    """Returns (changes, errors [{field, message}])."""
    if not isinstance(body, dict) or not body:
        return {}, [{"field": "", "message": "Μη έγκυρο σώμα αιτήματος."}]
    changes, errors = {}, []
    for k, v in body.items():
        if k != "accent":
            errors.append({"field": str(k), "message": "Η ρύθμιση δεν υπάρχει."})
        elif v not in ACCENT_IDS:
            errors.append({"field": "accent", "message": "Άγνωστο χρώμα."})
        else:
            changes[k] = v
    return changes, errors


def router(pool) -> APIRouter:
    r = APIRouter()

    async def current(c) -> dict:
        rows = await c.fetch("SELECT key, value FROM ui_settings")
        stored = {row["key"]: json.loads(row["value"]) if isinstance(row["value"], str) else row["value"]
                  for row in rows}
        out = {**DEFAULTS, **{k: v for k, v in stored.items() if k in DEFAULTS}}
        if out["accent"] not in ACCENT_IDS:  # an id removed from the palette later: back to the default
            out["accent"] = DEFAULTS["accent"]
        return out

    @r.get("/api/ui")
    async def get_ui(request: Request):
        async with pool(request).acquire() as c:
            return await current(c)

    @r.put("/api/ui")
    async def put_ui(request: Request):
        try:
            body = json.loads(await request.body())
        except ValueError:
            body = None
        changes, errors = validate(body)
        if errors:
            return JSONResponse({"detail": errors}, status_code=422)
        async with pool(request).acquire() as c:
            async with c.transaction():
                for k, v in changes.items():
                    await c.execute(
                        "INSERT INTO ui_settings (key, value, updated_at) VALUES ($1, $2::jsonb, now()) "
                        "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()",
                        k, json.dumps(v))
                return await current(c)

    return r
