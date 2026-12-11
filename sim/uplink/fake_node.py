"""Fake node: posts realistic batches straight to POST /ingest, without any node code.

Used for server load/soak/outage tests and UI development.

    python3 -m sim.uplink.fake_node --endpoint http://127.0.0.1:8081/ingest --token T \\
        --trips 3 --speedup 20 --scenario normal --outages

Timestamps: with --speedup 1 samples are stamped in real time (live data for the UI).
With any other speedup the whole run is stamped so that it ends at the start time
(history back-fill), so no timestamp is ever in the future.
Prints one JSON summary line at the end; --dump FILE writes every generated sample (ground truth).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field

from sim.elm327 import protocol as P
from sim.elm327.driving_model import DrivingModel
from sim.elm327.faults import FaultSet

SCENARIOS = {
    "normal": [],
    "overheat": ["overheat"],
    "lean": ["lean"],
    "weak-alternator": ["weak-alternator"],
    "dtc": ["dtc"],
}
GAP_BETWEEN_TRIPS_S = 20 * 60  # engine off between trips (> 5 min, so the worker splits trips)
SAMPLE_INTERVAL_S = 1.0
BATCH_INTERVAL_S = 3.0  # live batches every 2–5 s
MAX_BATCH = 500


class FatalHttp(Exception):
    """A response that retrying cannot fix (401/413/422)."""


def quantize(snap: dict) -> dict:
    """Pass true values through the OBD encoders, as a real node would see them."""
    out = {}
    for k, v in snap.items():
        pid = P.FIELD_TO_PID.get(k)
        if v is None or pid is None:
            out[k] = v
        else:
            out[k] = P.decode_pid(pid, P.encode_pid(pid, v))
    if snap.get("battery_v") is not None:
        out["battery_v"] = round(snap["battery_v"], 1)
    return out


@dataclass
class Stats:
    generated: int = 0
    accepted: int = 0
    duplicates: int = 0
    posts: int = 0
    failed_posts: int = 0
    outage_skips: int = 0
    trips: int = 0
    first_ts: int | None = None
    last_ts: int | None = None
    boot_ids: list[str] = field(default_factory=list)


class FakeNode:
    def __init__(self, endpoint: str, token: str, device: str = "fake-node", sw: str = "fake-node",
                 timeout: float = 10.0, sleep=time.sleep):
        self.endpoint, self.token, self.device, self.sw = endpoint, token, device, sw
        self.timeout = timeout
        self.sleep = sleep
        self.buffer: list[dict] = []
        self.stats = Stats()
        self.network_up = True
        self.boot_id = str(uuid.uuid4())
        self.dtc: list[str] = []

    def post(self, samples: list[dict]) -> dict:
        body = json.dumps({"device": self.device, "sw": self.sw, "boot_id": self.boot_id,
                           "time_synced": True, "samples": samples, "dtc": self.dtc}).encode()
        req = urllib.request.Request(self.endpoint, data=body, method="POST", headers={
            "Authorization": f"Bearer {self.token}", "Content-Type": "application/json"})
        self.stats.posts += 1
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code in (401, 403, 413, 422):
                raise FatalHttp(f"HTTP {e.code}: {e.read()[:300]!r}") from e
            raise

    def flush(self, everything: bool = False, max_attempts: int = 1_000_000) -> None:
        """Send buffered samples in chunks ≤ 500; delete them only after a 200."""
        attempts, backoff = 0, 0.2
        while self.buffer:
            if not self.network_up:
                self.stats.outage_skips += 1
                return
            chunk = self.buffer[:MAX_BATCH]
            try:
                res = self.post(chunk)
            except FatalHttp:
                raise
            except (urllib.error.URLError, OSError, ValueError):
                self.stats.failed_posts += 1
                attempts += 1
                if attempts >= max_attempts:
                    return
                self.sleep(backoff)
                backoff = min(backoff * 2, 5.0)
                continue
            del self.buffer[: len(chunk)]
            self.stats.accepted += int(res.get("accepted", 0))
            self.stats.duplicates += int(res.get("duplicates", 0))
            backoff = 0.2
            if not everything:
                return

    def run(self, trips: int, trip_minutes: float, speedup: float, scenario: str, outages: bool,
            seed: int, dump=None) -> Stats:
        faults = FaultSet(SCENARIOS[scenario])
        model = DrivingModel(seed=seed, faults=faults)
        trip_s = trip_minutes * 60
        # Planned simulated length: trips + final idle/brake margin + gaps.
        planned = trips * (trip_s + 90) + (trips - 1) * GAP_BETWEEN_TRIPS_S
        start_ms = int(time.time() * 1000)
        if speedup != 1:
            start_ms -= int(planned * 1000)
        sim_t = 0.0
        for i in range(trips):
            self.boot_id = str(uuid.uuid4())  # the Pi boots with the ignition
            self.stats.boot_ids.append(self.boot_id)
            self.dtc = faults.dtcs()
            model.trip_s = trip_s
            if i > 0:
                model.soak(GAP_BETWEEN_TRIPS_S)
                sim_t += GAP_BETWEEN_TRIPS_S
                model.start_engine()
            since_batch = 0.0
            trip_t = 0.0
            for t, snap in model.samples(trip_s + 600, SAMPLE_INTERVAL_S):
                trip_t = t
                ts = start_ms + int((sim_t + t) * 1000)
                sample = {"ts": ts, **quantize(snap), "lat": None, "lon": None}
                self.buffer.append(sample)
                if dump is not None:
                    dump.write(json.dumps(sample) + "\n")
                self.stats.generated += 1
                self.stats.first_ts = self.stats.first_ts if self.stats.first_ts is not None else ts
                self.stats.last_ts = ts
                # Deterministic outage: minutes 2–5 of the second trip (or the only trip).
                if outages:
                    self.network_up = not ((i == min(1, trips - 1)) and 120 <= t < 300)
                since_batch += SAMPLE_INTERVAL_S
                if since_batch >= BATCH_INTERVAL_S:
                    since_batch = 0.0
                    self.flush()  # one live batch (or one backlog chunk) per interval
                if speedup > 0:
                    self.sleep(SAMPLE_INTERVAL_S / speedup)
            sim_t += trip_t
            self.network_up = True
            self.flush(everything=True)
            self.stats.trips += 1
        self.network_up = True
        self.flush(everything=True)
        return self.stats


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m sim.uplink.fake_node", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--endpoint", required=True, help="e.g. http://127.0.0.1:8081/ingest")
    ap.add_argument("--token", required=True)
    ap.add_argument("--device", default="fake-node")
    ap.add_argument("--trips", type=int, default=3)
    ap.add_argument("--trip-minutes", type=float, default=15)
    ap.add_argument("--speedup", type=float, default=20, help="0 = as fast as possible")
    ap.add_argument("--scenario", choices=sorted(SCENARIOS), default="normal")
    ap.add_argument("--outages", action="store_true", help="cut the uplink for 3 min in one trip")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--dump", help="write every generated sample as JSON lines (ground truth)")
    args = ap.parse_args(argv)
    node = FakeNode(args.endpoint, args.token, args.device)
    dump = open(args.dump, "w") if args.dump else None
    try:
        stats = node.run(args.trips, args.trip_minutes, args.speedup, args.scenario, args.outages,
                         args.seed, dump)
    except FatalHttp as e:
        print(f"fake_node: fatal: {e}", file=sys.stderr)
        return 2
    finally:
        if dump:
            dump.close()
    print(json.dumps(stats.__dict__), flush=True)
    return 0 if not node.buffer else 1


if __name__ == "__main__":
    sys.exit(main())
