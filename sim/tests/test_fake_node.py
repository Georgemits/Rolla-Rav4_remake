"""S0: fake node against a real local HTTP server (real sockets, real urllib)."""
import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import jsonschema
import pytest
from referencing import Registry, Resource

from sim.uplink import fake_node

ROOT = Path(__file__).resolve().parents[2]
CONTRACT = ROOT / "docs" / "contract"


def ingest_validator():
    schemas = [json.loads(p.read_text()) for p in CONTRACT.glob("*.schema.json")]
    reg = Registry().with_resources((s["$id"].rsplit("/", 1)[-1], Resource.from_contents(s)) for s in schemas)
    return jsonschema.Draft202012Validator(json.loads((CONTRACT / "ingest.schema.json").read_text()), registry=reg)


class Ingest:
    """A tiny stand-in for POST /ingest that stores by (device, ts) like the real PK."""

    def __init__(self, token="secret", fail_every=0, status_override=None):
        self.token, self.fail_every, self.status_override = token, fail_every, status_override
        self.rows: dict[int, dict] = {}
        self.bodies: list[dict] = []
        self.calls = 0
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                outer.calls += 1
                body = self.rfile.read(int(self.headers["Content-Length"]))
                if self.headers.get("Authorization") != f"Bearer {outer.token}":
                    return self._send(401, {"detail": "bad token"})
                if outer.status_override:
                    return self._send(outer.status_override, {"detail": "nope"})
                if outer.fail_every and outer.calls % outer.fail_every == 0:
                    return self._send(503, {"detail": "flaky"})
                data = json.loads(body)
                outer.bodies.append(data)
                acc = dup = 0
                for s in data["samples"]:
                    if s["ts"] in outer.rows:
                        dup += 1
                    else:
                        outer.rows[s["ts"]] = {**s, "boot_id": data["boot_id"]}
                        acc += 1
                self._send(200, {"accepted": acc, "duplicates": dup})

            def _send(self, code, obj):
                b = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/ingest"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture
def server():
    made = []

    def make(**kw):
        s = Ingest(**kw)
        made.append(s)
        return s

    yield make
    for s in made:
        s.close()


def run_node(url, token="secret", trips=2, minutes=4, scenario="normal", outages=False, seed=1, dump=None):
    node = fake_node.FakeNode(url, token, sleep=lambda s: None)
    stats = node.run(trips, minutes, 0, scenario, outages, seed, dump)
    return node, stats


def test_all_samples_arrive_once_in_order_and_match_the_contract(server, tmp_path):
    srv = server()
    dump = tmp_path / "truth.jsonl"
    with open(dump, "w") as f:
        node, stats = run_node(srv.url, dump=f)
    generated = [json.loads(line) for line in dump.read_text().splitlines()]
    assert stats.generated == len(generated) > 400
    assert sorted(srv.rows) == [s["ts"] for s in generated]          # nothing lost, ts unique & increasing
    assert all(srv.rows[s["ts"]]["rpm"] == s["rpm"] for s in generated)
    assert stats.accepted == len(generated) and stats.duplicates == 0
    v = ingest_validator()
    for b in srv.bodies:
        v.validate(b)
        assert len(b["samples"]) <= 500
    assert not node.buffer


def test_trips_have_new_boot_id_and_gap_over_5_minutes(server):
    srv = server()
    _, stats = run_node(srv.url, trips=3, minutes=3)
    assert stats.trips == 3 and len(set(stats.boot_ids)) == 3
    rows = [srv.rows[t] for t in sorted(srv.rows)]
    gaps = [(b["ts"] - a["ts"], a["boot_id"] != b["boot_id"]) for a, b in zip(rows, rows[1:], strict=False)]
    big = [g for g, new_boot in gaps if g > 5 * 60_000]
    assert len(big) == 2 and all(new for g, new in gaps if g > 5 * 60_000)
    assert all(g <= 1500 for g, new in gaps if not new)


def test_timestamps_never_in_the_future_with_speedup(server):
    import time
    srv = server()
    run_node(srv.url, trips=1, minutes=2)
    assert max(srv.rows) <= time.time() * 1000


def test_outage_buffers_and_drains_without_loss(server):
    srv = server()
    node, stats = run_node(srv.url, trips=2, minutes=6, outages=True)
    assert stats.outage_skips > 30
    assert len(srv.rows) == stats.generated
    assert stats.duplicates == 0 and stats.accepted == stats.generated
    sent = [s["ts"] for b in srv.bodies for s in b["samples"]]
    assert sent == sorted(sent) and len(sent) == len(set(sent))  # in order, each sent once
    big = [b for b in srv.bodies if len(b["samples"]) > 100]
    assert big, "backlog should be drained in large chunks after the outage"


def test_server_errors_are_retried_without_loss(server):
    srv = server(fail_every=3)
    node, stats = run_node(srv.url, trips=1, minutes=3)
    assert stats.failed_posts > 5
    assert len(srv.rows) == stats.generated


def test_retry_after_lost_response_produces_duplicates_not_double_rows(server):
    srv = server()
    node = fake_node.FakeNode(srv.url, "secret", sleep=lambda s: None)
    batch = [{"ts": 1_700_000_000_000 + i * 1000, "rpm": 800} for i in range(5)]
    assert node.post(batch) == {"accepted": 5, "duplicates": 0}
    assert node.post(batch) == {"accepted": 0, "duplicates": 5}
    assert len(srv.rows) == 5


def test_dtc_scenario_reports_p0171(server):
    srv = server()
    run_node(srv.url, trips=1, minutes=2, scenario="dtc")
    assert all(b["dtc"] == ["P0171"] for b in srv.bodies)
    srv2 = server()
    run_node(srv2.url, trips=1, minutes=2, scenario="normal")
    assert all(b["dtc"] == [] for b in srv2.bodies)


@pytest.mark.parametrize("scenario,field,check", [
    ("weak-alternator", "battery_v", lambda vs: max(vs) < 13.2),
    ("lean", "ltft_pct", lambda vs: min(vs) > 14),
])
def test_scenarios_change_values(server, scenario, field, check):
    srv = server()
    run_node(srv.url, trips=1, minutes=2, scenario=scenario)
    assert check([r[field] for r in srv.rows.values()])


def test_speedup_paces_one_sample_per_interval(server):
    srv = server()
    sleeps = []
    node = fake_node.FakeNode(srv.url, "secret", sleep=sleeps.append)
    stats = node.run(1, 1, 20, "normal", False, 1)
    pacing = [s for s in sleeps if s == pytest.approx(1 / 20)]
    assert len(pacing) == stats.generated
    assert sum(sleeps) == pytest.approx(stats.generated / 20, rel=0.01)


def test_speedup_1_stamps_live_time(server):
    import time
    srv = server()
    node = fake_node.FakeNode(srv.url, "secret", sleep=lambda s: None)
    t0 = time.time() * 1000
    node.run(1, 1, 1, "normal", False, 1)
    first = min(srv.rows)
    assert t0 < first < t0 + 5000  # starts now, not back-dated


@pytest.mark.parametrize("code", [413, 422, 403])
def test_non_retryable_status_is_fatal(server, code):
    srv = server(status_override=code)

    def no_retries(_):  # a retry would sleep first: fail fast instead of looping
        raise AssertionError(f"HTTP {code} was retried")
    node = fake_node.FakeNode(srv.url, "secret", sleep=no_retries)
    with pytest.raises(fake_node.FatalHttp):
        node.run(1, 1, 0, "normal", False, 1)
    assert srv.calls == 1


def test_cli_bad_token_exits_2(server):
    srv = server()
    p = subprocess.run([sys.executable, "-m", "sim.uplink.fake_node", "--endpoint", srv.url, "--token", "wrong",
                        "--trips", "1", "--trip-minutes", "1", "--speedup", "0"],
                       cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert p.returncode == 2 and "401" in p.stderr
    assert not srv.rows


def test_cli_summary(server):
    srv = server()
    p = subprocess.run([sys.executable, "-m", "sim.uplink.fake_node", "--endpoint", srv.url, "--token", "secret",
                        "--trips", "1", "--trip-minutes", "1", "--speedup", "0", "--scenario", "overheat"],
                       cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    summary = json.loads(p.stdout.strip().splitlines()[-1])
    assert summary["accepted"] == summary["generated"] == len(srv.rows) > 50
