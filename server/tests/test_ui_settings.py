"""S0: PWA preferences on the server (D-024), GET/PUT /api/ui. Real database, real uvicorn socket."""
import asyncio
import re
from pathlib import Path

import asyncpg
import httpx
import pytest
from mtf_api import ui

THEME_TS = Path(__file__).resolve().parents[1] / "web" / "src" / "lib" / "theme.ts"


def put(api, body):
    return httpx.put(api.url + "/api/ui", json=body, timeout=10)


def test_accent_ids_match_the_pwa_palette():
    """The server validates ids, the PWA maps them to colours: the two lists must be the same."""
    ids = re.findall(r"\{ id: '([a-z]+)', label:", THEME_TS.read_text())
    assert ids, "ACCENTS not found in theme.ts"
    assert tuple(ids) == ui.ACCENT_IDS
    assert re.search(rf"DEFAULT_ACCENT = '{ui.DEFAULTS['accent']}'", THEME_TS.read_text())


def test_default_is_purple_until_someone_chooses(api):
    r = httpx.get(api.url + "/api/ui")
    assert r.status_code == 200 and r.json() == {"accent": "purple"}


def test_put_is_stored_and_seen_by_every_client(api, dsn):
    r = put(api, {"accent": "teal"})
    assert r.status_code == 200, r.text
    assert r.json() == {"accent": "teal"}
    # another client (a new connection, nothing cached) sees it
    with httpx.Client() as other:
        assert other.get(api.url + "/api/ui").json() == {"accent": "teal"}
    assert put(api, {"accent": "pink"}).json() == {"accent": "pink"}

    async def row():
        c = await asyncpg.connect(dsn)
        try:
            return await c.fetch("SELECT key, value FROM ui_settings")
        finally:
            await c.close()
    rows = asyncio.run(row())
    assert [(x["key"], x["value"]) for x in rows] == [("accent", '"pink"')]


@pytest.mark.parametrize("body, field, text", [
    ({"accent": "red"}, "accent", "Άγνωστο χρώμα."),
    ({"accent": "#ff0000"}, "accent", "Άγνωστο χρώμα."),
    ({"accent": None}, "accent", "Άγνωστο χρώμα."),
    ({"font": "comic"}, "font", "Η ρύθμιση δεν υπάρχει."),
    ({}, "", "Μη έγκυρο σώμα αιτήματος."),
    (["blue"], "", "Μη έγκυρο σώμα αιτήματος."),
])
def test_invalid_put_is_422_with_a_greek_message_and_nothing_changes(api, body, field, text):
    assert put(api, {"accent": "blue"}).status_code == 200
    r = put(api, body)
    assert r.status_code == 422
    assert {"field": field, "message": text} in r.json()["detail"]
    assert httpx.get(api.url + "/api/ui").json() == {"accent": "blue"}


def test_one_bad_key_stores_nothing(api):
    r = put(api, {"accent": "silver", "font": "comic"})
    assert r.status_code == 422
    assert httpx.get(api.url + "/api/ui").json() == {"accent": "purple"}


def test_body_that_is_not_json_is_422(api):
    r = httpx.put(api.url + "/api/ui", content=b"{nope", headers={"Content-Type": "application/json"})
    assert r.status_code == 422


def test_an_id_no_longer_in_the_palette_reads_as_the_default(api, dsn):
    async def plant():
        c = await asyncpg.connect(dsn)
        try:
            await c.execute("INSERT INTO ui_settings (key, value) VALUES ('accent', '\"orange\"')")
        finally:
            await c.close()
    asyncio.run(plant())
    assert httpx.get(api.url + "/api/ui").json() == {"accent": "purple"}
