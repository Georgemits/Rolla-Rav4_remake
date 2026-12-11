"""S0: SQLite buffer: grouping, rebasing, cap, and crash safety under kill -9."""
import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from mtf_node.buffer import Buffer

NODE = Path(__file__).resolve().parents[1]


def test_pragmas_are_crash_safe(tmp_path):
    b = Buffer(tmp_path / "b.db")
    assert b.db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert b.db.execute("PRAGMA synchronous").fetchone()[0] == 2  # FULL


def test_batches_group_by_boot_and_sync_state_oldest_first(tmp_path):
    b = Buffer(tmp_path / "b.db")
    b.add(1000, 1, "old", False, {"rpm": 1})   # old boot, never synced: uploadable as time_synced=false
    b.add(2000, 2, "cur", True, {"rpm": 2})
    b.add(3000, 3, "cur", True, {"rpm": 3})
    b.add(4000, 4, "cur", False, {"rpm": 4})   # current boot, waiting for the clock
    first = b.next_batch(10, "cur")
    assert (first.boot_id, first.synced, [s["rpm"] for s in first.samples]) == ("old", False, [1])
    b.delete(first.ids)
    second = b.next_batch(10, "cur")
    assert (second.boot_id, second.synced, [s["ts"] for s in second.samples]) == ("cur", True, [2000, 3000])
    b.delete(second.ids)
    assert b.next_batch(10, "cur") is None      # the unsynced current-boot row is held back
    assert b.pending_unsynced("cur") == 1 and b.depth() == 1


def test_newest_batch_is_the_live_tail(tmp_path):
    b = Buffer(tmp_path / "b.db")
    for i in range(10):
        b.add(1000 + i, i, "cur", True, {"rpm": i})
    live = b.next_batch(3, "cur", newest=True)
    assert [s["rpm"] for s in live.samples] == [7, 8, 9]  # newest 3, sent in ts order
    backlog = b.next_batch(3, "cur")
    assert [s["rpm"] for s in backlog.samples] == [0, 1, 2]


def test_rebase_only_touches_this_boots_unsynced_rows(tmp_path):
    b = Buffer(tmp_path / "b.db")
    b.add(5, 1_000, "cur", False, {"rpm": 1})
    b.add(6, 2_000, "cur", False, {"rpm": 2})
    b.add(7, 3_000, "old", False, {"rpm": 3})
    b.add(1_765_380_009_000, 9_000, "cur", True, {"rpm": 4})
    assert b.rebase("cur", 1_765_380_000_000) == 2
    rows = b.db.execute("SELECT boot_id, ts, synced FROM samples ORDER BY id").fetchall()
    assert rows == [("cur", 1_765_380_001_000, 1), ("cur", 1_765_380_002_000, 1), ("old", 7, 0),
                    ("cur", 1_765_380_009_000, 1)]


def test_cap_drops_oldest_and_counts(tmp_path):
    b = Buffer(tmp_path / "b.db", max_rows=5)
    for i in range(8):
        b.add(i, i, "cur", True, {"rpm": i})
    assert b.depth() == 5 and b.dropped() == 3
    assert [s["rpm"] for s in b.next_batch(10, "cur").samples] == [3, 4, 5, 6, 7]


def test_same_millisecond_samples_are_sent_once(tmp_path):
    b = Buffer(tmp_path / "b.db")
    b.add(1000, 1, "cur", True, {"rpm": 1})
    b.add(1000, 2, "cur", True, {"rpm": 2})
    batch = b.next_batch(10, "cur")
    assert len(batch.ids) == 2 and [s["rpm"] for s in batch.samples] == [1]


def test_survives_reopen(tmp_path):
    b = Buffer(tmp_path / "b.db")
    b.add(1000, 1, "cur", True, {"rpm": 1})
    b.close()
    assert Buffer(tmp_path / "b.db").depth() == 1


WRITER = r"""
import sys, time
sys.path[:0] = [sys.argv[2]]
from mtf_node.buffer import Buffer
b = Buffer(sys.argv[1])
start = int(sys.argv[3])
i = start
while True:
    rid = b.add(1_765_380_000_000 + i, i, "boot", True, {"rpm": i})
    print(i, flush=True)   # printed only after COMMIT returned: this row is acknowledged
    i += 1
    if i % 7 == 0:          # the uplink deleting acknowledged rows concurrently
        batch = b.next_batch(3, "boot")
        if batch:
            # announce before deleting: a kill between delete and print must not look like a loss
            print("del", " ".join(str(s["rpm"]) for s in batch.samples), flush=True)
            b.delete(batch.ids)
"""


def test_kill_dash_nine_loop_loses_no_committed_row(tmp_path):
    db = tmp_path / "buffer.db"
    script = tmp_path / "writer.py"
    script.write_text(WRITER)
    committed, deleted = set(), set()
    nxt = 0
    for round_ in range(12):
        p = subprocess.Popen([sys.executable, str(script), str(db), str(NODE), str(nxt)],
                             stdout=subprocess.PIPE, text=True)
        time.sleep(0.15 + 0.05 * (round_ % 3))
        os.kill(p.pid, signal.SIGKILL)
        out, _ = p.communicate()
        for line in out.splitlines():
            if line.startswith("del"):
                deleted |= {int(x) for x in line.split()[1:]}
            elif line.strip():
                committed.add(int(line))
        nxt = max(committed | {nxt}) + 1000  # new ids range per round
        conn = sqlite3.connect(db)
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        present = {json.loads(d)["rpm"] for (d,) in conn.execute("SELECT data FROM samples")}
        conn.close()
        missing = committed - deleted - present
        assert not missing, f"round {round_}: acknowledged rows lost: {sorted(missing)[:10]}"
    assert len(committed) > 100
