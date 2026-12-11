"""Buffer: SQLite on the data partition, crash-safe (WAL + synchronous=FULL).

Rows are deleted only after the server answered 200. Size-capped: beyond max_rows the oldest
rows are dropped and counted. Unsynced rows (clock not yet right) are rebased when the clock
syncs within the same boot; they are not uploaded before that.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    ts       INTEGER NOT NULL,      -- epoch ms (placeholder wall clock while synced = 0)
    mono_ms  INTEGER NOT NULL,
    boot_id  TEXT NOT NULL,
    synced   INTEGER NOT NULL,      -- 1: ts is real
    data     TEXT NOT NULL          -- JSON of the metrics (Sample without ts)
);
CREATE INDEX IF NOT EXISTS samples_boot_synced ON samples (boot_id, synced);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


@dataclass
class Batch:
    ids: list[int]
    boot_id: str
    synced: bool
    samples: list[dict]


class Buffer:
    def __init__(self, path: str | Path, max_rows: int = 2_000_000):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.max_rows = max_rows
        self.lock = threading.Lock()
        self.db = sqlite3.connect(str(self.path), isolation_level=None, check_same_thread=False, timeout=30)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript(SCHEMA)

    # ------------------------------------------------------------ writes

    def add(self, ts: int, mono_ms: int, boot_id: str, synced: bool, data: dict) -> int:
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                cur = self.db.execute("INSERT INTO samples(ts, mono_ms, boot_id, synced, data) VALUES (?,?,?,?,?)",
                                      (ts, mono_ms, boot_id, int(synced), json.dumps(data, separators=(",", ":"))))
                rid = cur.lastrowid
                self._enforce_cap()
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
            return rid

    def _enforce_cap(self) -> None:
        n = self.db.execute("SELECT count(*) FROM samples").fetchone()[0]
        excess = n - self.max_rows
        if excess > 0:
            self.db.execute("DELETE FROM samples WHERE id IN (SELECT id FROM samples ORDER BY id LIMIT ?)", (excess,))
            self.db.execute("INSERT INTO meta(key, value) VALUES ('dropped', ?) "
                            "ON CONFLICT(key) DO UPDATE SET value = CAST(value AS INTEGER) + ?", (excess, excess))

    def rebase(self, boot_id: str, offset_ms: int) -> int:
        """Give unsynced rows of this boot their real time: ts = mono_ms + offset."""
        with self.lock:
            cur = self.db.execute("UPDATE samples SET ts = mono_ms + ?, synced = 1 WHERE boot_id = ? AND synced = 0",
                                  (offset_ms, boot_id))
            return cur.rowcount

    def delete(self, ids: list[int]) -> None:
        """Called only after the server acknowledged the rows with a 200."""
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            self.db.executemany("DELETE FROM samples WHERE id = ?", [(i,) for i in ids])
            self.db.execute("COMMIT")

    # ------------------------------------------------------------ reads

    def next_batch(self, limit: int, current_boot: str, newest: bool = False, after_id: int = 0) -> Batch | None:
        """One upload batch of a single (boot_id, synced) group, oldest first.

        Uploadable: synced rows, and unsynced rows of *older* boots (they can never be rebased:
        their monotonic clock is gone; sent with time_synced=false). Unsynced rows of the current
        boot wait for the clock. ``newest`` + ``after_id`` select the live tail instead of the backlog.
        """
        with self.lock:
            cond = "(synced = 1 OR boot_id != ?) AND id > ?"
            order = "DESC" if newest else "ASC"
            first = self.db.execute(f"SELECT boot_id, synced FROM samples WHERE {cond} ORDER BY id {order} LIMIT 1",
                                    (current_boot, after_id)).fetchone()
            if first is None:
                return None
            boot, synced = first
            rows = self.db.execute(
                f"SELECT id, ts, data FROM samples WHERE boot_id = ? AND synced = ? AND id > ? "
                f"ORDER BY id {order} LIMIT ?", (boot, synced, after_id, limit)).fetchall()
        rows.sort()
        samples, seen = [], set()
        ids = []
        for rid, ts, data in rows:
            ids.append(rid)
            if ts in seen:  # two samples in the same ms: the server keeps one (PK); avoid the duplicate
                continue
            seen.add(ts)
            samples.append({"ts": ts, **json.loads(data)})
        return Batch(ids, boot, bool(synced), samples)

    def depth(self) -> int:
        with self.lock:
            return self.db.execute("SELECT count(*) FROM samples").fetchone()[0]

    def pending_unsynced(self, boot: str) -> int:
        with self.lock:
            return self.db.execute("SELECT count(*) FROM samples WHERE boot_id = ? AND synced = 0", (boot,)).fetchone()[0]

    def max_id(self) -> int:
        with self.lock:
            return self.db.execute("SELECT coalesce(max(id), 0) FROM samples").fetchone()[0]

    def dropped(self) -> int:
        with self.lock:
            r = self.db.execute("SELECT value FROM meta WHERE key = 'dropped'").fetchone()
            return int(r[0]) if r else 0

    def integrity_ok(self) -> bool:
        with self.lock:
            return self.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"

    def close(self) -> None:
        with self.lock:
            self.db.close()
