"""S0: uplink against a real HTTP receiver: delete-after-200, retry/backoff, endpoint fallback,
idempotent resend, quarantine, live-then-backlog order."""
import asyncio
import json
import socket

import pytest
from mtf_node.buffer import Buffer
from mtf_node.uplink import Uplink

from node.tests.helpers import Receiver

T0 = 1_765_380_000_000


@pytest.fixture
def rx():
    r = Receiver()
    yield r
    r.close()


def dead_url():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()  # nothing listens here: connection refused
    return f"http://127.0.0.1:{port}/ingest"


def make(tmp_path, endpoints, n=0, boot="cur", **kw):
    b = Buffer(tmp_path / "b.db")
    for i in range(n):
        b.add(T0 + i * 1000, i * 1000, boot, True, {"rpm": 800 + i})
    sleeps = []

    async def sleep(s):
        sleeps.append(s)
        await asyncio.sleep(0)  # yield like a real sleep, without waiting
    up = Uplink(b, endpoints, "t0k3n", "mikethefreak-pi", "0.1.0", "cur", sleep=sleep, **kw)
    return b, up, sleeps


def test_rows_deleted_only_after_200(tmp_path, rx):
    rx.script = [503]
    b, up, _ = make(tmp_path, [rx.url], n=5)
    assert asyncio.run(up.tick()) is False
    assert b.depth() == 5 and "503" in up.state.last_error
    assert asyncio.run(up.tick()) is True
    assert b.depth() == 0 and sorted(rx.rows) == [T0 + i * 1000 for i in range(5)]
    body = rx.bodies[0]
    assert body["device"] == "mikethefreak-pi" and body["sw"] == "0.1.0" and body["boot_id"] == "cur"
    assert body["time_synced"] is True and body["samples"][0] == {"ts": T0, "rpm": 800}


def test_lost_response_resend_is_idempotent(tmp_path, rx):
    b, up, _ = make(tmp_path, [rx.url], n=3)
    batch = b.next_batch(10, "cur")
    asyncio.run(up.send(batch, live=False))
    # pretend the 200 got lost: the same rows are sent again
    for i in range(3):
        b.add(T0 + i * 1000, i * 1000, "cur", True, {"rpm": 800 + i})
    asyncio.run(up.tick())
    assert len(rx.rows) == 3 and up.state.duplicates == 3 and b.depth() == 0


def test_endpoint_fallback_in_order(tmp_path, rx):
    b, up, _ = make(tmp_path, [dead_url(), rx.url], n=2)
    assert asyncio.run(up.tick()) is True
    assert up.state.endpoint == rx.url and b.depth() == 0


def test_all_endpoints_down_exponential_backoff_capped(tmp_path):
    b, up, sleeps = make(tmp_path, [dead_url(), dead_url()], n=2, backoff_initial_s=1, backoff_max_s=8)
    stop = asyncio.Event()

    async def go():
        async def stopper():
            while len(sleeps) < 6:
                await asyncio.sleep(0.01)
            stop.set()
        await asyncio.gather(up.run(stop), stopper())
    asyncio.run(asyncio.wait_for(go(), 30))
    assert sleeps[:6] == [1, 2, 4, 8, 8, 8]
    assert b.depth() == 2 and up.state.consecutive_failures >= 6


def test_live_tail_first_then_backlog_chunks(tmp_path, rx):
    b, up, _ = make(tmp_path, [rx.url], n=12, chunk=5)
    asyncio.run(up.tick())
    first, second = rx.bodies[0]["samples"], rx.bodies[1]["samples"]
    assert [s["rpm"] for s in first] == [807, 808, 809, 810, 811]      # newest (live)
    assert [s["rpm"] for s in second] == [800, 801, 802, 803, 804]     # oldest (backlog)
    asyncio.run(up.tick())
    assert len(rx.rows) == 12 and b.depth() == 0


def test_run_drains_backlog_quickly_then_waits_live_interval(tmp_path, rx):
    b, up, sleeps = make(tmp_path, [rx.url], n=20, chunk=5, live_interval_s=3.0)
    stop = asyncio.Event()

    async def go():
        async def stopper():
            while b.depth() and len(sleeps) < 50:
                await asyncio.sleep(0.01)
            while len(sleeps) < 3:
                await asyncio.sleep(0.01)
            stop.set()
        await asyncio.gather(up.run(stop), stopper())
    asyncio.run(asyncio.wait_for(go(), 30))
    assert sleeps[0] == 0.2 and 3.0 in sleeps
    assert len(rx.rows) == 20


def test_unsynced_current_boot_rows_wait_old_boot_rows_go_flagged(tmp_path, rx):
    b, up, _ = make(tmp_path, [rx.url])
    b.add(T0, 1, "cur", False, {"rpm": 1})
    b.add(T0 - 86_400_000, 5, "old", False, {"rpm": 2})
    asyncio.run(up.tick())
    assert [x["time_synced"] for x in rx.bodies] == [False]
    assert rx.bodies[0]["boot_id"] == "old" and b.depth() == 1
    b.rebase("cur", T0)
    asyncio.run(up.tick())
    assert rx.bodies[-1]["boot_id"] == "cur" and rx.bodies[-1]["time_synced"] is True


def test_422_quarantines_instead_of_blocking(tmp_path, rx):
    rx.script = [422]
    b, up, _ = make(tmp_path, [rx.url], n=3)
    assert asyncio.run(up.tick()) is True
    assert b.depth() == 0 and up.state.quarantined == 3
    assert b.db.execute("SELECT count(*) FROM quarantine").fetchone()[0] == 3


def test_413_halves_the_chunk(tmp_path, rx):
    rx.script = [413]
    b, up, _ = make(tmp_path, [rx.url], n=8, chunk=8)
    assert asyncio.run(up.tick()) is False and up.chunk == 4 and b.depth() == 8
    asyncio.run(up.tick())
    asyncio.run(up.tick())
    assert len(rx.rows) == 8


def test_401_keeps_rows(tmp_path, rx):
    b, up, _ = make(tmp_path, [rx.url], n=2)
    up.token = "wrong"
    assert asyncio.run(up.tick()) is False
    assert b.depth() == 2 and "401" in up.state.last_error


def test_dtc_only_on_live_batches(tmp_path, rx):
    b, up, _ = make(tmp_path, [rx.url], n=6, chunk=3)
    up.dtc_source = lambda: ["P0171"]
    asyncio.run(up.tick())
    assert rx.bodies[0]["dtc"] == ["P0171"] and "dtc" not in rx.bodies[1]
    up.dtc_source = lambda: None   # not read yet: no dtc key (the server keeps its state)
    b.add(T0 + 99_000, 99, "cur", True, {"rpm": 1})
    asyncio.run(up.tick())
    assert "dtc" not in rx.bodies[-1]
    assert json.dumps(rx.bodies)  # bodies are plain JSON
