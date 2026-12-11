"""S0: evaluation of finished trips and status-change notifications, on a real database.

Trips come from the real driving model; notifications go over real HTTP to a small capturing server
that speaks ntfy's JSON publish API (it can be told to fail, to prove failed sends are retried).
"""
import asyncio
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import asyncpg
import httpx
import pytest
from conftest import q
from mtf_api import migrate
from mtf_worker import evaluate, notify, rules
from mtf_worker.trips import process_device

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from sim.elm327.driving_model import DrivingModel  # noqa: E402
from sim.elm327.faults import FaultSet  # noqa: E402

MIGRATIONS = ROOT / "server" / "db" / "migrations"
DEFAULTS = rules.load_defaults()
T0 = 1_765_380_000_000
TRIP_MS = 25 * 60_000
STEP_MS = 30 * 60_000  # next trip starts 5 min after the previous one ended


def after(k):
    """A moment when trips 0..k-1 are all closed (more than the 5 min gap after trip k-1 ended)."""
    return T0 + k * STEP_MS + 60_000
COLS = ["device_id", "ts", *rules.METRICS, "boot_id"]


class Capture:
    """Records ntfy publishes; answers `fail` errors first."""

    def __init__(self):
        self.messages, self.paths, self.fail = [], [], 0
        cap = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if cap.fail:
                    cap.fail -= 1
                    self.send_response(500)
                else:
                    cap.messages.append(body)
                    cap.paths.append(self.path)
                    self.send_response(200)
                self.end_headers()

            def log_message(self, *a):
                pass
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_port}"

    def by_rule(self):
        out = {}
        for m in self.messages:
            rule = next(t[5:] for t in m["tags"] if t.startswith("rule-"))
            out.setdefault(rule, []).append(m)
        return out


@pytest.fixture
def db(timescale):
    dsn = timescale.new_db()
    asyncio.run(migrate.migrate(dsn, MIGRATIONS))
    q(dsn, "INSERT INTO devices(name, token_sha256) VALUES ('pi', 'x')")
    return dsn


@pytest.fixture
def ntfy():
    c = Capture()
    yield c
    c.srv.shutdown()


def add_trip(dsn, k, faults=(), seed=None, boot=None):
    """Trip k (0-based) of 25 min from the driving model, at T0 + k × 30 min."""
    m = DrivingModel(seed=seed or 10 + k, faults=FaultSet(faults), ambient_c=15.0)
    start = T0 + k * STEP_MS
    recs = [(1, None, *[s[c] for c in rules.METRICS], boot or f"boot{k}") for _, s in m.samples(TRIP_MS / 1000)]
    for i, r in enumerate(recs):
        recs[i] = (r[0], start + (i + 1) * 1000, *r[2:])

    async def go():
        c = await asyncpg.connect(dsn)
        try:
            await c.executemany(
                "INSERT INTO samples (" + ", ".join(COLS) + ") VALUES ($1, TIMESTAMPTZ 'epoch' + $2 * "
                "INTERVAL '1 ms', " + ", ".join(f"${i}" for i in range(3, len(COLS) + 1)) + ")", recs)
        finally:
            await c.close()
    asyncio.run(go())
    return start


def dtc(dsn, at_ms, code, state):
    q(dsn, "INSERT INTO dtc_events (device_id, ts, code, state) VALUES (1, TIMESTAMPTZ 'epoch' + $1 * "
           "INTERVAL '1 ms', $2, $3)", at_ms, code, state)


def worker_pass(dsn, now_ms, notifiers, defaults=DEFAULTS):
    async def go():
        c = await asyncpg.connect(dsn)
        try:
            await process_device(c, 1, now_ms)
            done = await evaluate.evaluate_pending(c, defaults)
            sent = await evaluate.notify_changes(c, notifiers, defaults["rules"].keys())
            return done, sent
        finally:
            await c.close()
    return asyncio.run(go())


def statuses(dsn):
    rows = q(dsn, "SELECT t.id, e.rule, e.status FROM evaluations e JOIN trips t ON t.id = e.trip_id "
                  "ORDER BY t.start_ts, e.rule")
    out = {}
    for r in rows:
        out.setdefault(r["id"], {})[r["rule"]] = r["status"]
    return out


def test_single_pass_after_recovery_sends_nothing(db, ntfy):
    n = [notify.Ntfy(ntfy.url, "corolla")]
    add_trip(db, 0)                                     # normal
    s1 = add_trip(db, 1, ["overheat", "dtc"])           # fault appears
    dtc(db, s1 + 2000, "P0171", "active")
    add_trip(db, 2, ["overheat", "dtc"])                # fault persists: nothing new
    s3 = add_trip(db, 3)                                # repaired
    dtc(db, s3 + 2000, "P0171", "cleared")
    worker_pass(db, after(4), n)
    st = list(statuses(db).values())
    assert len(st) == 4
    assert [t["coolant_max"] for t in st] == ["ok", "critical", "critical", "ok"]
    assert [t["dtc_present"] for t in st] == ["ok", "critical", "critical", "ok"]
    # trip status = worst rule
    assert [r["status"] for r in q(db, "SELECT status FROM trips ORDER BY start_ts")] == ["ok", "critical",
                                                                                         "critical", "ok"]
    # notifications reflect the newest state only: everything is ok again, nothing was ever sent → nothing now
    assert ntfy.messages == []


def test_notifications_follow_the_trips_one_by_one(db, ntfy):
    n = [notify.Ntfy(ntfy.url, "corolla")]
    add_trip(db, 0)
    worker_pass(db, after(1), n)
    assert ntfy.messages == []                                          # first trip ok: no message
    s1 = add_trip(db, 1, ["overheat", "dtc"])
    dtc(db, s1 + 2000, "P0171", "active")
    _, sent = worker_pass(db, after(2), n)
    assert sorted(sent) == [("coolant_max", "critical"), ("dtc_present", "critical")]
    add_trip(db, 2, ["overheat", "dtc"])
    _, sent = worker_pass(db, after(3), n)
    assert sent == []                                                   # still critical: no repeat
    s3 = add_trip(db, 3)
    dtc(db, s3 + 2000, "P0171", "cleared")
    _, sent = worker_pass(db, after(4), n)
    assert sorted(sent) == [("coolant_max", "ok"), ("dtc_present", "ok")]
    _, sent = worker_pass(db, after(4) + 60_000, n)
    assert sent == []                                                   # nothing changed: nothing sent
    got = ntfy.by_rule()
    assert set(got) == {"coolant_max", "dtc_present"}                  # no other rule ever fired
    assert [m["priority"] for m in got["coolant_max"]] == [5, 3]       # exactly one alert + one recovery
    assert got["coolant_max"][0]["title"] == "Corolla: Θερμοκρασία ψυκτικού: Κρίσιμο"
    second = q(db, "SELECT id FROM trips ORDER BY start_ts")[1]["id"]
    assert "°C" in got["coolant_max"][0]["message"] and f"διαδρομή #{second}" in got["coolant_max"][0]["message"]
    assert "P0171" in got["dtc_present"][0]["message"]
    assert all(m["topic"] == "corolla" for m in ntfy.messages)
    rows = q(db, "SELECT rule, status, channel FROM notifications_sent ORDER BY id")
    assert [(r["rule"], r["status"], r["channel"]) for r in rows] == [
        ("coolant_max", "critical", "ntfy"), ("dtc_present", "critical", "ntfy"),
        ("coolant_max", "ok", "ntfy"), ("dtc_present", "ok", "ntfy")]


def test_failed_send_is_retried_next_pass_and_not_duplicated(db, ntfy):
    n = [notify.Ntfy(ntfy.url, "corolla")]
    add_trip(db, 0, ["weak-alternator"])
    ntfy.fail = 1
    _, sent = worker_pass(db, after(1), n)
    assert sent == [] and ntfy.messages == []
    assert q(db, "SELECT count(*) AS n FROM notifications_sent")[0]["n"] == 0
    _, sent = worker_pass(db, after(1) + 2000, n)
    assert sent == [("charging", "warning")] and len(ntfy.messages) == 1
    _, sent = worker_pass(db, after(1) + 4000, n)
    assert sent == [] and len(ntfy.messages) == 1


def test_open_trip_is_not_evaluated_until_finished_by_gap_or_new_boot(db, ntfy):
    add_trip(db, 0)
    done, _ = worker_pass(db, T0 + TRIP_MS + 60_000, [])          # 1 min after the end: still open
    assert done == [] and statuses(db) == {}
    add_trip(db, 1)                                                # a later trip (new boot) finishes trip 0
    done, _ = worker_pass(db, T0 + STEP_MS + TRIP_MS + 60_000, [])
    assert len(done) == 1 and len(statuses(db)) == 1
    done, _ = worker_pass(db, after(2), [])                # trip 1 closes by the gap
    assert len(done) == 1 and len(statuses(db)) == 2
    done, _ = worker_pass(db, after(2) + 5000, [])         # nothing changed: nothing re-evaluated
    assert done == []


def test_late_backlog_reevaluates_the_trip(db, ntfy):
    start = add_trip(db, 0)
    # an uplink outage: minutes 20–22 of the trip arrive later (the node buffered them)
    lo, hi = start + 20 * 60_000, start + 22 * 60_000
    q(db, "CREATE TABLE late AS SELECT * FROM samples WHERE ts BETWEEN TIMESTAMPTZ 'epoch' + $1 * INTERVAL '1 ms' "
          "AND TIMESTAMPTZ 'epoch' + $2 * INTERVAL '1 ms'", lo, hi)
    q(db, "DELETE FROM samples WHERE ts BETWEEN TIMESTAMPTZ 'epoch' + $1 * INTERVAL '1 ms' "
          "AND TIMESTAMPTZ 'epoch' + $2 * INTERVAL '1 ms'", lo, hi)
    worker_pass(db, after(1), [])
    before = q(db, "SELECT value FROM evaluations WHERE rule = 'coolant_max'")[0]["value"]
    # the backlog arrives, with one hot reading in it
    q(db, "UPDATE late SET coolant_c = 113, received_at = clock_timestamp() WHERE ts = "
          "TIMESTAMPTZ 'epoch' + $1 * INTERVAL '1 ms'", lo + 30_000)
    q(db, "UPDATE late SET received_at = clock_timestamp()")
    q(db, "INSERT INTO samples SELECT * FROM late")
    done, _ = worker_pass(db, after(1) + 5000, [])
    assert len(done) == 1
    now = q(db, "SELECT value, status FROM evaluations WHERE rule = 'coolant_max'")[0]
    assert before < 100 and (now["value"], now["status"]) == (113.0, "critical")


def test_baseline_grows_with_trips_and_overrides_apply(db, ntfy):
    for k in range(4):
        add_trip(db, k)
    q(db, "INSERT INTO rules (key, params) VALUES ('coolant_max', '{\"warn_c\": 85}'::jsonb)")  # stricter
    worker_pass(db, after(4), [])
    rows = q(db, "SELECT e.status, e.detail FROM evaluations e JOIN trips t ON t.id = e.trip_id "
                 "WHERE e.rule = 'coolant_max' ORDER BY t.start_ts")
    details = [json.loads(r["detail"]) if isinstance(r["detail"], str) else r["detail"] for r in rows]
    assert [d["baseline_trips"] for d in details] == [0, 1, 2, 3]
    assert "baseline_p5_p95" not in details[0] and len(details[3]["baseline_p5_p95"]) == 2
    lo, hi = details[3]["baseline_p5_p95"]
    assert 80 <= lo <= hi <= 95                                     # warm coolant band of this car
    assert {r["status"] for r in rows} == {"warning"}               # 85 °C override applied (normal ~89–92)
    assert {d["warn_c"] for d in details} == {85}


def detail_of(dsn, rule):
    rows = q(dsn, "SELECT e.detail FROM evaluations e JOIN trips t ON t.id = e.trip_id WHERE e.rule = $1 "
                  "ORDER BY t.start_ts", rule)
    return [json.loads(r["detail"]) if isinstance(r["detail"], str) else r["detail"] for r in rows]


def test_baseline_is_capped_at_n_trips_then_rolls(db, ntfy):
    for k in range(4):
        add_trip(db, k)
    small = {**DEFAULTS, "baseline": {**DEFAULTS["baseline"], "trips": 2}}
    worker_pass(db, after(4), [], small)
    assert [d["baseline_trips"] for d in detail_of(db, "coolant_max")] == [0, 1, 2, 2]


def test_warmup_and_idle_baselines_come_from_earlier_evaluations(db, ntfy):
    # cold starts: each trip at the same 15 °C ambient, so their start IATs are similar
    for k in range(4):
        add_trip(db, k)
    worker_pass(db, after(4), [])
    idle = detail_of(db, "idle_stability")
    warm = detail_of(db, "warmup_time")
    assert idle[0]["baseline_mean"] is None and idle[3]["baseline_mean"] is not None
    # baseline = earlier trips' idle means as stored in their own evaluations
    assert idle[3]["baseline_mean"] == pytest.approx(sorted(d["mean"] for d in idle[:3])[1], abs=0.11)
    assert all(d["reached"] for d in warm)
    assert [d["baseline_from"] for d in warm] == ["default", "default", "default", "similar trips"]


def test_change_between_two_problem_states_is_sent(db, ntfy):
    n = [notify.Ntfy(ntfy.url, "corolla")]
    q(db, "INSERT INTO rules (key, params) VALUES ('charging', '{\"min_v\": 14.0}'::jsonb)")
    add_trip(db, 0, ["weak-alternator"])            # 12.9 V: warning
    worker_pass(db, after(1), n)
    q(db, "INSERT INTO rules (key, params) VALUES ('coolant_max', '{\"warn_c\": 85}'::jsonb)")
    add_trip(db, 1, ["overheat"])                   # coolant critical; charging back to ok
    _, sent = worker_pass(db, after(2), n)
    assert sorted(sent) == [("charging", "ok"), ("coolant_max", "critical")]
    add_trip(db, 2, ["overheat"])
    q(db, "UPDATE rules SET params = '{\"warn_c\": 100, \"crit_c\": 300}'::jsonb WHERE key = 'coolant_max'")
    _, sent = worker_pass(db, after(3), n)          # critical → warning is a change too
    assert sent == [("coolant_max", "warning")]


class Broken(notify.Notifier):
    channel = "telegram"

    def __init__(self):
        self.fail = True

    def send(self, m):
        if self.fail:
            raise RuntimeError("telegram down")


def test_each_channel_keeps_its_own_state(db, ntfy):
    tg = Broken()
    n = [notify.Ntfy(ntfy.url, "corolla"), tg]
    add_trip(db, 0, ["weak-alternator"])
    _, sent = worker_pass(db, after(1), n)
    assert sent == [("charging", "warning")] and len(ntfy.messages) == 1
    tg.fail = False
    _, sent = worker_pass(db, after(1) + 2000, n)   # only the channel that failed is retried
    assert sent == [("charging", "warning")] and len(ntfy.messages) == 1
    rows = q(db, "SELECT channel FROM notifications_sent ORDER BY id")
    assert [r["channel"] for r in rows] == ["ntfy", "telegram"]
    _, sent = worker_pass(db, after(1) + 4000, n)
    assert sent == []


def test_configured_channels_and_telegram_request(ntfy):
    assert notify.configured({}) == []
    only = notify.configured({"NTFY_URL": "http://ntfy:80", "NTFY_TOPIC": "x"})
    assert [type(c) for c in only] == [notify.Ntfy]
    for half in ({"TELEGRAM_BOT_TOKEN": "t"}, {"TELEGRAM_CHAT_ID": "1"}, {"TELEGRAM_BOT_TOKEN": "", "TELEGRAM_CHAT_ID": "1"}):
        assert notify.configured(half) == []                       # disabled unless both are set
    both = notify.configured({"NTFY_URL": "http://ntfy:80", "TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_CHAT_ID": "1"})
    assert [type(c) for c in both] == [notify.Ntfy, notify.Telegram]
    tg = notify.Telegram("123:abc", "42", api=ntfy.url)
    tg.send(notify.message("charging", "warning", 12.9, {}, 7))
    assert ntfy.paths == ["/bot123:abc/sendMessage"]
    assert ntfy.messages[0]["chat_id"] == "42" and ntfy.messages[0]["text"].startswith("Corolla: ")
    ntfy.fail = 1
    with pytest.raises(httpx.HTTPStatusError):
        tg.send(notify.message("charging", "warning", 12.9, {}, 7))
