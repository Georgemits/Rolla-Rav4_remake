"""S0: api handlers against a real database through a real uvicorn socket."""
import json
import threading
import time
from pathlib import Path

import httpx
import jsonschema
import pytest
from conftest import ApiServer, add_device, q
from mtf_api.models import IngestRequest, Sample

CONTRACT = Path(__file__).resolve().parents[2] / "docs" / "contract"
NOW = int(time.time() * 1000)


def body(samples, **kw):
    return {"device": "mikethefreak-pi", "sw": "0.1.0", "boot_id": "b1", "time_synced": True,
            "samples": samples, **kw}


def samples(n, start=None, step=1000, **values):
    start = start if start is not None else NOW - 3_600_000
    return [{"ts": start + i * step, "rpm": 800 + i, "kph": 0, **values} for i in range(n)]


def post(api, token, payload, **kw):
    return httpx.post(api.url + "/ingest", json=payload, headers={"Authorization": f"Bearer {token}"}, **kw)


def test_healthz_503_when_database_is_gone(timescale):
    dsn = timescale.new_db()
    s = ApiServer(dsn)
    try:
        assert httpx.get(s.url + "/healthz").status_code == 200
        name = dsn.rsplit("/", 1)[1]
        admin = timescale.admin
        q(admin, f'ALTER DATABASE "{name}" ALLOW_CONNECTIONS false')
        q(admin, "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = $1", name)
        r = httpx.get(s.url + "/healthz", timeout=15)
        assert r.status_code == 503 and r.json()["db"] is False
    finally:
        s.stop()


def test_rotated_or_deleted_token_is_rejected_at_once(api, dsn):
    token = add_device(dsn)
    assert post(api, token, body(samples(1, start=NOW - 9000))).status_code == 200
    q(dsn, "UPDATE devices SET token_sha256 = 'rotated'")
    assert post(api, token, body(samples(1, start=NOW - 8000))).status_code == 401
    t2 = add_device(dsn, "other")
    assert post(api, t2, body(samples(1, start=NOW - 7000), device="other")).status_code == 200
    q(dsn, "DELETE FROM devices WHERE name = 'other'")
    assert post(api, t2, body(samples(1, start=NOW - 6000), device="other")).status_code == 401


def test_ingest_writes_a_json_log_line(api, dsn, caplog):
    from mtf_api.logs import JsonFormatter
    token = add_device(dsn)
    with caplog.at_level("INFO", logger="mtf.api"):
        post(api, token, body(samples(3, start=NOW - 30_000)))
    recs = [r for r in caplog.records if r.getMessage() == "ingest"]
    assert len(recs) == 1
    line = json.loads(JsonFormatter().format(recs[0]))
    assert line["level"] == "info" and line["msg"] == "ingest" and line["logger"] == "mtf.api"
    assert line["device"] == "mikethefreak-pi" and line["accepted"] == 3 and line["duplicates"] == 0
    assert line["ts"].endswith("Z")


def test_healthz(api):
    r = httpx.get(api.url + "/healthz")
    assert r.status_code == 200
    assert r.json()["db"] is True and r.json()["version"] == (CONTRACT.parents[1] / "VERSION").read_text().strip()


def test_ingest_stores_every_field_exactly(api, dsn):
    token = add_device(dsn)
    s = {"ts": NOW - 1000, "rpm": 2150.25, "kph": 54, "coolant_c": 88, "iat_c": 21, "throttle_pct": 18.4,
         "load_pct": 34.1, "map_kpa": 62, "maf_gs": None, "stft_pct": 1.6, "ltft_pct": -2.3, "battery_v": 14.1,
         "engine_run_s": 312, "lat": 38.2466, "lon": 21.7346}
    r = post(api, token, body([s]))
    assert r.status_code == 200 and r.json() == {"accepted": 1, "duplicates": 0}
    row = q(dsn, "SELECT (extract(epoch FROM ts)*1000)::bigint AS ts, rpm, kph, coolant_c, iat_c, throttle_pct, "
                 "load_pct, map_kpa, maf_gs, stft_pct, ltft_pct, battery_v, engine_run_s, lat, lon, boot_id, "
                 "time_synced FROM samples")[0]
    for k, v in s.items():
        assert row[k] == pytest.approx(v) if v is not None else row[k] is None, k
    assert row["boot_id"] == "b1" and row["time_synced"] is True


def test_ingest_is_idempotent(api, dsn):
    token = add_device(dsn)
    batch = samples(50)
    assert post(api, token, body(batch)).json() == {"accepted": 50, "duplicates": 0}
    assert post(api, token, body(batch[25:] + samples(10, start=NOW - 1_000_000))).json() == \
        {"accepted": 10, "duplicates": 25}
    assert q(dsn, "SELECT count(*) FROM samples")[0][0] == 60


def test_duplicate_ts_inside_one_batch(api, dsn):
    token = add_device(dsn)
    s = samples(1)[0]
    assert post(api, token, body([s, dict(s, rpm=9999)])).json() == {"accepted": 1, "duplicates": 1}
    assert q(dsn, "SELECT rpm FROM samples")[0][0] == s["rpm"]  # the first one wins


def test_same_ts_different_devices_are_separate(api, dsn):
    t1, t2 = add_device(dsn, "a"), add_device(dsn, "b")
    batch = samples(3)
    assert post(api, t1, body(batch, device="a")).json()["accepted"] == 3
    assert post(api, t2, body(batch, device="b")).json()["accepted"] == 3


@pytest.mark.parametrize("header", [None, "Bearer", "Bearer wrong-token", "Basic abc"])
def test_ingest_401(api, dsn, header):
    add_device(dsn)
    h = {"Authorization": header} if header else {}
    r = httpx.post(api.url + "/ingest", json=body(samples(1)), headers=h)
    assert r.status_code == 401
    assert q(dsn, "SELECT count(*) FROM samples")[0][0] == 0


def test_token_is_stored_hashed(dsn, api):
    token = add_device(dsn)
    stored = q(dsn, "SELECT token_sha256 FROM devices")[0][0]
    assert token not in stored and len(stored) == 64


def test_413_too_many_samples(api, dsn):
    token = add_device(dsn)
    assert post(api, token, body(samples(1001))).status_code == 413
    assert post(api, token, body(samples(1000))).status_code == 200


def test_413_body_over_512kb(api, dsn):
    token = add_device(dsn)
    payload = json.dumps(body(samples(10))) + " " * (512 * 1024)
    r = httpx.post(api.url + "/ingest", content=payload,
                   headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    assert r.status_code == 413

    def chunks():  # no Content-Length: the streamed size is enforced too
        yield json.dumps(body(samples(10)))[:-1].encode()
        for _ in range(600):
            yield b" " * 1024
        yield b"}"
    r = httpx.post(api.url + "/ingest", content=chunks(),
                   headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    assert r.status_code == 413
    assert q(dsn, "SELECT count(*) FROM samples")[0][0] == 0


@pytest.mark.parametrize("payload", [
    {"samples": []},                                                   # no device
    body([{"rpm": 1}]),                                                # sample without ts
    body([{"ts": NOW, "rpm": -1}]),                                    # out of range
    body([{"ts": NOW, "speed": 5}]),                                   # unknown field
    body([], dtc=["X1234"]),                                           # bad DTC
    body([{"ts": NOW + 25 * 3600 * 1000}]),                            # > 1 day in the future
    body([{"ts": 1000}]),                                              # absurd (1970) timestamp
])
def test_422_bad_schema(api, dsn, payload):
    token = add_device(dsn)
    assert post(api, token, payload).status_code == 422
    assert q(dsn, "SELECT count(*) FROM samples")[0][0] == 0


def test_422_not_json(api, dsn):
    token = add_device(dsn)
    r = httpx.post(api.url + "/ingest", content=b"{nope", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 422


def test_time_synced_false_is_accepted_and_flagged(api, dsn):
    token = add_device(dsn)
    assert post(api, token, body(samples(3), time_synced=False)).json()["accepted"] == 3
    assert q(dsn, "SELECT bool_or(time_synced) FROM samples")[0][0] is False


def test_rate_limit_per_device(dsn):
    s = ApiServer(dsn, rate_per_s=0.001, rate_burst=3)
    try:
        t1, t2 = add_device(dsn, "a"), add_device(dsn, "b")
        codes = [post(s, t1, body(samples(1, start=NOW - 10_000 - i))).status_code for i in range(5)]
        assert codes == [200, 200, 200, 429, 429]
        assert post(s, t2, body(samples(1), device="b")).status_code == 200
    finally:
        s.stop()


def test_dtc_events_record_changes_only(api, dsn):
    token = add_device(dsn)
    post(api, token, body(samples(1, start=NOW - 5000), dtc=["P0171"]))
    post(api, token, body(samples(1, start=NOW - 4000), dtc=["P0171"]))
    post(api, token, body(samples(1, start=NOW - 3000), dtc=["P0171", "P0300"]))
    post(api, token, body(samples(1, start=NOW - 2000), dtc=[]))
    post(api, token, body(samples(1, start=NOW - 1000)))  # no dtc key: no change
    ev = [(r["code"], r["state"]) for r in q(dsn, "SELECT code, state FROM dtc_events ORDER BY ts, code")]
    assert ev == [("P0171", "active"), ("P0300", "active"), ("P0171", "cleared"), ("P0300", "cleared")]


def test_pydantic_models_match_contract():
    """The api's models and docs/contract must not drift."""
    schema = json.loads((CONTRACT / "sample.schema.json").read_text())
    props = schema["properties"]
    assert set(Sample.model_fields) == set(props)
    for name, f in Sample.model_fields.items():
        lo = next((m.ge for m in f.metadata if hasattr(m, "ge")), None)
        hi = next((m.le for m in f.metadata if hasattr(m, "le")), None)
        assert lo == props[name].get("minimum"), name
        assert hi == props[name].get("maximum"), name
    ingest = json.loads((CONTRACT / "ingest.schema.json").read_text())
    assert set(IngestRequest.model_fields) == set(ingest["properties"])
    assert set(IngestRequest.model_json_schema()["required"]) == set(ingest["required"])


def test_ingest_response_matches_contract(api, dsn):
    token = add_device(dsn)
    v = jsonschema.Draft202012Validator(json.loads((CONTRACT / "ingest-response.schema.json").read_text()))
    v.validate(post(api, token, body(samples(2))).json())


# ------------------------------------------------------------------ SSE


class SseReader:
    def __init__(self, url):
        self.events = []
        self.client = httpx.Client(timeout=None)
        self._resp = None
        self.ready = threading.Event()
        self.t = threading.Thread(target=self._run, args=(url,), daemon=True)
        self.t.start()
        assert self.ready.wait(10)

    def _run(self, url):
        try:
            with self.client.stream("GET", url) as r:
                self._resp = r
                self.headers = r.headers
                ev = {}
                for line in r.iter_lines():
                    if line.startswith("event:"):
                        ev["event"] = line[6:].strip()
                    elif line.startswith("data:"):
                        ev["data"] = json.loads(line[5:])
                    elif line == "" and ev:
                        self.events.append(ev)
                        if ev["event"] == "status":
                            self.ready.set()
                        ev = {}
        except (httpx.HTTPError, RuntimeError):
            pass

    def of(self, kind):
        return [e["data"] for e in self.events if e.get("event") == kind]

    def wait_for(self, pred, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            if pred(self):
                return True
            time.sleep(0.02)
        return False

    def close(self):
        self.client.close()


def test_sse_one_event_per_accepted_sample_and_status(dsn):
    s = ApiServer(dsn, status_interval_s=0.3)
    token = add_device(dsn)
    a, b = SseReader(s.url + "/api/live"), SseReader(s.url + "/api/live")
    try:
        assert a.headers["content-type"].startswith("text/event-stream")
        assert a.of("status")[0] == {"last_ts": None, "connected": False}
        batch = samples(5, start=NOW - 10_000)
        post(s, token, body(batch))
        post(s, token, body(batch[3:] + samples(2, start=NOW - 2000)))  # 2 duplicates, 2 new
        for r in (a, b):
            assert r.wait_for(lambda r: len(r.of("sample")) >= 7)
        time.sleep(0.4)
        assert [e["ts"] for e in a.of("sample")] == [x["ts"] for x in batch] + [NOW - 2000, NOW - 1000]
        assert a.of("sample")[0]["rpm"] == 800
        assert a.wait_for(lambda r: r.of("status")[-1] == {"last_ts": NOW - 1000, "connected": True})
    finally:
        a.close()
        b.close()
        s.stop()


def test_sse_status_last_ts_survives_restart(dsn):
    s = ApiServer(dsn)
    token = add_device(dsn)
    post(s, token, body(samples(3, start=NOW - 5000)))
    s.stop()
    s2 = ApiServer(dsn)
    r = SseReader(s2.url + "/api/live")
    try:
        assert r.of("status")[0] == {"last_ts": NOW - 3000, "connected": False}
    finally:
        r.close()
        s2.stop()


# ------------------------------------------------------------------ trips read API


def test_trips_endpoints(api, dsn):
    token = add_device(dsn)
    start = NOW - 7_200_000
    batch = [{"ts": start + i * 1000, "rpm": 2000, "kph": 36, "coolant_c": 85} for i in range(600)]
    post(api, token, body(batch))
    tid = q(dsn, "INSERT INTO trips(device_id, start_ts, end_ts, km, minutes, open) VALUES (1, "
                 "TIMESTAMPTZ 'epoch' + $1 * INTERVAL '1 ms', TIMESTAMPTZ 'epoch' + $2 * INTERVAL '1 ms', 6, 10, false)"
                 " RETURNING id", start, start + 599_000)[0][0]
    q(dsn, "INSERT INTO evaluations(trip_id, rule, value, status) VALUES ($1, 'coolant_max', 85, 'ok'), "
           "($1, 'charging', 12.9, 'warning')", tid)

    lst = httpx.get(api.url + "/api/trips").json()["trips"]
    assert len(lst) == 1 and lst[0]["id"] == tid and lst[0]["status"] == "warning"
    assert lst[0]["start_ts"] == start and lst[0]["end_ts"] == start + 599_000 and lst[0]["device"] == "mikethefreak-pi"
    assert httpx.get(api.url + "/api/trips", params={"from": start + 700_000}).json()["trips"] == []
    assert httpx.get(api.url + "/api/trips", params={"to": start - 1}).json()["trips"] == []
    assert httpx.get(api.url + "/api/trips", params={"limit": 0}).status_code == 422

    assert httpx.get(api.url + f"/api/trips/{tid}").json()["km"] == 6
    assert httpx.get(api.url + "/api/trips/999999").status_code == 404

    raw = httpx.get(api.url + f"/api/trips/{tid}/samples", params={"fields": "rpm,kph"}).json()
    assert len(raw["ts"]) == 600 and raw["ts"][0] == start and set(raw["kph"]) == {36}
    s10 = httpx.get(api.url + f"/api/trips/{tid}/samples", params={"fields": "kph", "resolution": "10s"}).json()
    assert 60 <= len(s10["ts"]) <= 61 and set(s10["kph"]) == {36}
    m1 = httpx.get(api.url + f"/api/trips/{tid}/samples", params={"fields": "rpm", "resolution": "1m"}).json()
    assert 10 <= len(m1["ts"]) <= 11 and set(m1["rpm"]) == {2000}
    assert httpx.get(api.url + f"/api/trips/{tid}/samples", params={"fields": "rpm;DROP"}).status_code == 422
    assert httpx.get(api.url + f"/api/trips/{tid}/samples", params={"resolution": "5s"}).status_code == 422

    ev = httpx.get(api.url + f"/api/trips/{tid}/evaluation").json()
    assert [(r["rule"], r["status"]) for r in ev["rules"]] == [("charging", "warning"), ("coolant_max", "ok")]


@pytest.mark.parametrize("backend", ["timescale", "plain_pg"])
def test_trip_samples_aggregates_are_exact_and_per_device(request, backend):
    dsn = request.getfixturevalue(backend).new_db()
    s = ApiServer(dsn)
    try:
        t1, t2 = add_device(dsn, "a"), add_device(dsn, "b")
        start = (NOW - 7_200_000) // 60_000 * 60_000  # minute-aligned, so 10 s and 1 m buckets align too
        a = [{"ts": start + i * 1000, "rpm": 1000 + i, "kph": i % 7} for i in range(120)]
        b = [{"ts": start + i * 1000, "rpm": 5000, "kph": 99} for i in range(120)]  # same ts, other device
        assert post(s, t1, body(a, device="a")).json()["accepted"] == 120
        assert post(s, t2, body(b, device="b")).json()["accepted"] == 120
        tid = q(dsn, "INSERT INTO trips(device_id, start_ts, end_ts) VALUES (1, "
                     "TIMESTAMPTZ 'epoch' + $1 * INTERVAL '1 ms', TIMESTAMPTZ 'epoch' + $2 * INTERVAL '1 ms') "
                     "RETURNING id", start, start + 119_000)[0][0]
        raw = httpx.get(s.url + f"/api/trips/{tid}/samples", params={"fields": "rpm,kph"}).json()
        assert raw["rpm"] == [1000 + i for i in range(120)] and raw["kph"] == [i % 7 for i in range(120)]
        s10 = httpx.get(s.url + f"/api/trips/{tid}/samples", params={"fields": "rpm", "resolution": "10s"}).json()
        assert s10["ts"] == [start + k * 10_000 for k in range(12)]
        assert s10["rpm"] == [1004.5 + 10 * k for k in range(12)]   # mean of 1000+10k … 1009+10k
        m1 = httpx.get(s.url + f"/api/trips/{tid}/samples", params={"fields": "rpm,kph", "resolution": "1m"}).json()
        assert m1["ts"] == [start, start + 60_000]
        assert m1["rpm"] == [1029.5, 1089.5]
        assert m1["kph"] == [round(sum(i % 7 for i in range(60)) / 60, 2), round(sum(i % 7 for i in range(60, 120)) / 60, 2)]
    finally:
        s.stop()


def test_trip_without_evaluations_is_unknown(api, dsn):
    add_device(dsn)
    q(dsn, "INSERT INTO trips(device_id, start_ts, end_ts) VALUES (1, now() - interval '1 h', now())")
    assert httpx.get(api.url + "/api/trips").json()["trips"][0]["status"] == "unknown"
