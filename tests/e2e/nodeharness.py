"""Shared by S1–S4: the ELM327 emulator and the real node as subprocesses, plus the ground-truth
comparison (values the node uploaded == values the emulator served, in order, at the right time)."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

from tests.e2e.stack import ROOT, free_port

FIELDS = {"rpm", "kph", "throttle_pct", "load_pct", "coolant_c", "stft_pct", "ltft_pct", "map_kpa", "iat_c",
          "maf_gs", "engine_run_s", "battery_v"}


def wait_for(pred, timeout: float, what: str, interval: float = 0.2):
    end = time.time() + timeout
    while time.time() < end:
        v = pred()
        if v:
            return v
        time.sleep(interval)
    raise AssertionError(f"timed out after {timeout:.0f} s waiting for {what}")


class EmulatorProc:
    def __init__(self, *, pty: bool = False, faults=(), seed: int = 7, latency: str = "20-40", speedup: float = 1):
        self.tmp = Path(tempfile.mkdtemp(prefix="mtf-emu-"))
        self.control_port = free_port()
        args = [sys.executable, "-m", "sim.elm327.emulator", "--control-port", str(self.control_port),
                "--seed", str(seed), "--latency", latency, "--speedup", str(speedup)]
        if pty:
            self.pty_link = self.tmp / "obd"
            args += ["--pty", "--pty-link", str(self.pty_link)]
        else:
            self.tcp_port = free_port()
            args += ["--tcp", str(self.tcp_port)]
        for f in faults:
            args += ["--fault", f]
        self.log = open(self.tmp / "emulator.log", "w")
        self.p = subprocess.Popen(args, cwd=ROOT, stdout=self.log, stderr=subprocess.STDOUT)
        self.control = f"http://127.0.0.1:{self.control_port}"
        wait_for(self._up, 20, "emulator control port")

    def _up(self):
        assert self.p.poll() is None, (self.tmp / "emulator.log").read_text()
        try:
            return httpx.get(self.control + "/state", timeout=2).status_code == 200
        except httpx.HTTPError:
            return False

    def fault(self, name: str, on: bool = True):
        r = httpx.request("POST" if on else "DELETE", f"{self.control}/fault/{name}", timeout=5)
        r.raise_for_status()

    def post(self, path: str) -> dict:
        """Control endpoint, e.g. /engine/stop and /engine/start (ignition off/on)."""
        r = httpx.post(self.control + path, timeout=5)
        r.raise_for_status()
        return r.json()

    def truth(self, since: int = 0) -> list[dict]:
        return httpx.get(f"{self.control}/truth", params={"since": since}, timeout=10).json()["truth"]

    def stop(self):
        self.p.terminate()
        try:
            self.p.wait(10)
        except subprocess.TimeoutExpired:
            self.p.kill()
        self.log.close()


def toml(cfg: dict) -> str:
    def val(v):
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, (int, float)):
            return repr(v)
        if isinstance(v, list):
            return "[" + ", ".join(val(x) for x in v) + "]"
        return json.dumps(str(v))
    return "\n".join(f"[{sec}]\n" + "\n".join(f"{k} = {val(v)}" for k, v in body.items()) + "\n"
                     for sec, body in cfg.items())


class NodeProc:
    """The real node (`mtf-node run`) with a generated config. `skew_s` starts its wall clock wrong."""

    def __init__(self, obd: dict, endpoints: list[str], token: str, *, device="mikethefreak-pi",
                 sync_probe="always", skew_s: float | None = None, extra: dict | None = None):
        self.tmp = Path(tempfile.mkdtemp(prefix="mtf-node-"))
        self.status_file = self.tmp / "status.json"
        cfg = {
            "node": {"device": device, "data_dir": str(self.tmp / "data"), "status_file": str(self.status_file),
                     "log_level": "INFO"},
            "obd": {"protocol": "3", "timeout_s": 2.0, **obd},
            "sampler": {"dtc_interval_s": 30.0},
            "server": {"endpoints": endpoints, "token": token, "timeout_s": 5.0},
            "uplink": {"live_interval_s": 2.0, "backoff_initial_s": 0.5, "backoff_max_s": 4.0},
            "clock": {"sync_probe": sync_probe},
        }
        for sec, body in (extra or {}).items():
            cfg.setdefault(sec, {}).update(body)
        self.config = self.tmp / "config.toml"
        self.config.write_text(toml(cfg))
        self.env = {**os.environ, "PYTHONPATH": str(ROOT / "node")}
        if skew_s is not None:
            self.skew_file = self.tmp / "skew"
            self.skew_file.write_text(str(skew_s))
            self.env["MTF_TEST_SKEW_FILE"] = str(self.skew_file)
        self.logs = []
        self.p = None
        self.start()

    def start(self):
        log = open(self.tmp / f"node-{len(self.logs)}.log", "w")
        self.logs.append(log)
        self.p = subprocess.Popen([sys.executable, str(ROOT / "tests/e2e/node_launcher.py"), "run", "--config",
                                   str(self.config)], cwd=self.tmp, env=self.env, stdout=log,
                                  stderr=subprocess.STDOUT)

    def log_text(self) -> str:
        return "\n".join(Path(f.name).read_text() for f in self.logs)

    def status(self) -> dict:
        assert self.p.poll() is None, f"node exited ({self.p.returncode}):\n{self.log_text()[-3000:]}"
        try:
            return json.loads(self.status_file.read_text())
        except (OSError, ValueError):
            return {}

    def cli_status(self) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-m", "mtf_node", "status", "--config", str(self.config), "--json"],
                              env=self.env, capture_output=True, text=True, timeout=30)

    def wait_samples(self, n: int, timeout: float = 120) -> dict:
        return wait_for(lambda: (s := self.status()) and s["sampling"]["samples"] >= n and s, timeout,
                        f"{n} samples")

    def wait_drained(self, timeout: float = 120) -> dict:
        """Sampling paused (caller turned on no-ecu) and every buffered row uploaded."""
        def ok():
            s = self.status()
            return s and s["obd"]["link"] == "no-ecu" and s["buffer"]["depth"] == 0 and s
        return wait_for(ok, timeout, "buffer drained with sampling paused")

    def kill(self, sig=signal.SIGKILL):
        self.p.send_signal(sig)
        self.p.wait(20)

    def stop(self):
        if self.p and self.p.poll() is None:
            self.kill(signal.SIGTERM)
        for f in self.logs:
            f.close()


def compare(samples: list[dict], truth: list[dict], *, max_lost_per_field: int, max_delay_ms: int = 3000,
            min_samples: int = 10) -> dict:
    """Ground-truth check. A sample is stamped when its cycle ends, so for every field it carries, its
    value must be the LAST value of that field the emulator served before the sample's ts, served at
    most max_delay_ms earlier, and no served value may be claimed by two samples. Served values between
    the first and last sample that no sample carries (a cycle cut by a kill / ignition off) are counted.
    """
    import bisect
    samples = sorted(samples, key=lambda s: s["ts"])
    assert len(samples) >= min_samples, f"only {len(samples)} samples"
    assert len({s["ts"] for s in samples}) == len(samples), "duplicate timestamps"
    lost = {}
    for f in FIELDS:
        got = [(s["ts"], s[f]) for s in samples if f in s]
        served = sorted((t["ts"], t["value"]) for t in truth if t["field"] == f and t["value"] is not None)
        if not got:
            continue
        times = [t for t, _ in served]
        used = set()
        for ts, v in got:
            # +10 ms: the node stamps mono+offset, the emulator wall time; they can differ by ~1 ms.
            # Far below one K-line reply (>= 20 ms here), so the next served value is never taken.
            k = bisect.bisect_right(times, ts + 10) - 1
            assert k >= 0, f"{f}: sample at {ts} precedes every served value"
            sts, sv = served[k]
            assert sv == v, f"{f}: sample at {ts} has {v}, the emulator last served {sv} at {sts}"
            assert -10 <= ts - sts <= max_delay_ms, f"{f}: sample at {ts} is {ts - sts} ms after its value was served"
            assert k not in used, f"{f}: served value at {sts} appears in two samples"
            used.add(k)
        lo, hi = min(used), max(used)
        lost[f] = (hi - lo + 1) - len(used)
        assert lost[f] <= max_lost_per_field, f"{f}: {lost[f]} served values missing from the samples"
    assert "rpm" in lost and "coolant_c" in lost, f"fields seen: {sorted(lost)}"
    return lost


# ------------------------------------------------------------------ against the real compose stack

SAMPLE_COLS = ["rpm", "kph", "coolant_c", "iat_c", "throttle_pct", "load_pct", "map_kpa", "maf_gs", "stft_pct",
               "ltft_pct", "battery_v", "engine_run_s"]


def db_samples(stack, device: str = "mikethefreak-pi") -> list[dict]:
    """Samples of one device as the DB holds them (ts in epoch ms, NULL columns dropped)."""
    cols = ", ".join(SAMPLE_COLS)
    out = stack.psql(
        "SELECT coalesce(json_agg(t ORDER BY t.ts), '[]') FROM (SELECT (extract(epoch FROM s.ts) * 1000)::bigint "
        f"AS ts, {cols}, s.time_synced, s.boot_id, (extract(epoch FROM s.received_at) * 1000)::bigint AS rx "
        f"FROM samples s JOIN devices d ON d.id = s.device_id WHERE d.name = '{device}') t")
    rows = []
    for r in json.loads(out):
        rows.append({k: (round(v, 2) if isinstance(v, float) else v) for k, v in r.items() if v is not None})
    return rows


class Proxy:
    """TCP proxy in front of the ingest port. cut() makes the uplink fail (every new connection is
    reset, open ones are closed); restore() lets traffic through again."""

    def __init__(self, target_host: str, target_port: int):
        import socket
        import threading
        self.target = (target_host, target_port)
        self.open = True
        self.conns: list = []
        self.lock = threading.Lock()
        self.srv = socket.create_server(("127.0.0.1", 0))
        self.port = self.srv.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}/ingest"
        self.attempts_while_cut = 0
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        import socket
        import threading
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            if not self.open:
                self.attempts_while_cut += 1
                c.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\x01\x00\x00\x00\x00\x00\x00\x00")
                c.close()  # RST
                continue
            try:
                u = socket.create_connection(self.target, timeout=5)
            except OSError:
                c.close()
                continue
            with self.lock:
                self.conns += [c, u]
            for a, b in ((c, u), (u, c)):
                threading.Thread(target=self._pipe, args=(a, b), daemon=True).start()

    @staticmethod
    def _pipe(a, b):
        try:
            while data := a.recv(65536):
                b.sendall(data)
        except OSError:
            pass
        finally:
            for s in (a, b):
                try:
                    s.close()
                except OSError:
                    pass

    def cut(self):
        self.open = False
        with self.lock:
            for s in self.conns:
                try:
                    s.close()
                except OSError:
                    pass
            self.conns.clear()

    def restore(self):
        self.open = True

    def close(self):
        self.cut()
        self.srv.close()
