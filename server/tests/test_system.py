"""S0: the read-only system view (D-027): POST /ingest/status from the Pi, GET /api/system, the events
written by the api and the worker, and the host report written by make doctor. Real database, real uvicorn."""
import asyncio
import json
from pathlib import Path

import asyncpg
import httpx
import pytest
from conftest import ApiServer, add_device, q
from mtf_api.models import NodeStatus
from mtf_worker import events as worker_events

CONTRACT = Path(__file__).resolve().parents[2] / "docs" / "contract"


def report(**over):
    return {"device": "mikethefreak-pi", "sw": "0.5.0", "boot_id": "b1", "at": 1_765_380_000_000,
            "uptime_s": 600, "problems": [], "obd": {"link": "connected", "mode": "bluetooth", "adapter": "ELM327 v1.5"},
            "buffer": {"depth": 3, "waiting_for_clock": 0, "dropped": 0},
            "upload": {"last_ok": 1_765_379_999_000, "quarantined": 0}, "clock_synced": True, **over}


def send(api, token, body):
    return httpx.post(api.url + "/ingest/status", json=body, headers={"Authorization": f"Bearer {token}"})


def system(api):
    r = httpx.get(api.url + "/api/system", timeout=10)
    assert r.status_code == 200, r.text
    return r.json()


def test_node_status_model_matches_contract():
    schema = json.loads((CONTRACT / "node-status.schema.json").read_text())
    assert set(NodeStatus.model_fields) == set(schema["properties"])
    assert set(NodeStatus.model_json_schema()["required"]) == set(schema["required"])


def test_pi_report_is_kept_and_shown(api, dsn):
    token = add_device(dsn)
    r = send(api, token, report(problems=["OBD link is no-ecu: adapter OK but the ECU does not answer"],
                                future_field={"x": 1}))
    assert r.status_code == 200, r.text
    d = system(api)["devices"][0]
    assert d["name"] == "mikethefreak-pi" and d["sw"] == "0.5.0" and d["status_at"] > 0
    assert d["status"]["problems"] == ["OBD link is no-ecu: adapter OK but the ECU does not answer"]
    assert d["status"]["buffer"]["depth"] == 3 and "future_field" not in d["status"], "unknown fields dropped"


def test_pi_report_needs_the_device_token_and_valid_data(api, dsn):
    token = add_device(dsn)
    assert send(api, "wrong", report()).status_code == 401
    assert send(api, token, report(problems="not a list")).status_code == 422
    assert send(api, token, report(problems=["x"] * 11)).status_code == 422
    assert system(api)["devices"][0]["status"] is None


def test_refused_uploads_are_events_and_repeats_are_counted(api, dsn):
    for _ in range(3):
        r = httpx.post(api.url + "/ingest", json={"device": "x", "samples": []},
                       headers={"Authorization": "Bearer nope"})
        assert r.status_code == 401
    token = add_device(dsn)
    r = httpx.post(api.url + "/ingest", json={"device": "mikethefreak-pi", "samples": [{"ts": 1, "rpm": -5}]},
                   headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 422
    ev = system(api)["events"]
    assert [(e["source"], e["level"], e["count"]) for e in ev] == [("api", "error", 1), ("api", "warning", 3)]
    assert ev[0]["message"].startswith("upload from mikethefreak-pi refused (422): samples.0.rpm")
    assert "unknown device token" in ev[1]["message"] and "nope" not in ev[1]["message"], "never the token"


def test_host_report_missing_unreadable_and_present(dsn, tmp_path):
    path = tmp_path / "doctor.json"
    s = ApiServer(dsn, host_report=path)
    try:
        d = system(s)
        assert d["host"] is None and d["host_missing"] == "missing"
        path.write_text("{not json")
        assert system(s)["host_missing"] == "unreadable"
        path.write_text(json.dumps({"at": 1_765_380_000_000, "version": "0.5.0", "checks": [
            {"level": "ok", "name": "Tailscale", "detail": "100.64.0.9 = TS_BIND_IP", "fix": ""},
            {"level": "boom", "name": "db", "detail": "x" * 1000, "fix": "make logs S=db", "extra": 1}]}))
        d = system(s)
        assert d["host_missing"] is None and d["host"]["at"] == 1_765_380_000_000
        assert d["host"]["checks"][0] == {"level": "ok", "name": "Tailscale", "detail": "100.64.0.9 = TS_BIND_IP", "fix": ""}
        bad = d["host"]["checks"][1]
        assert bad["level"] == "warn" and len(bad["detail"]) == 300 and "extra" not in bad
    finally:
        s.stop()


def test_worker_events_and_heartbeat(api, dsn):
    async def run():
        c = await asyncpg.connect(dsn)
        try:
            await worker_events.record(c, "warning", "notification via ntfy failed: refused")
            await worker_events.record(c, "warning", "notification via ntfy failed: refused")
            for i in range(worker_events.KEEP + 5):
                await c.execute("INSERT INTO events (source, level, message) VALUES ('api', 'warning', $1)", f"m{i}")
            await worker_events.pass_done(c)
        finally:
            await c.close()
    asyncio.run(run())
    assert q(dsn, "SELECT count(*) AS n FROM events")[0]["n"] == worker_events.KEEP
    d = system(api)
    assert d["worker_last_pass"] and d["worker_last_pass"] > 1_765_000_000_000
    assert len(d["events"]) == 50


def test_worker_record_never_raises(dsn):
    async def run():
        c = await asyncpg.connect(dsn)
        await c.close()
        await worker_events.record(c, "error", "x")  # closed connection: logged, not raised
    asyncio.run(run())


@pytest.mark.parametrize("path", ["/api/system"])
def test_system_view_is_read_only(api, path):
    for method in ("POST", "PUT", "DELETE", "PATCH"):
        assert httpx.request(method, api.url + path).status_code == 405
