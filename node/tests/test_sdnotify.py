"""S0: sd_notify / watchdog. Unit tests for the socket forms, and the real node process talking to
a notify socket owned by the test (what systemd does with Type=notify + WatchdogSec)."""
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

from mtf_node import sdnotify

NODE = Path(__file__).resolve().parents[1]


def listener(path):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    s.bind(path)
    s.settimeout(0.2)
    return s


def test_notify_path_and_abstract_socket(tmp_path, monkeypatch):
    s = listener(str(tmp_path / "n.sock"))
    monkeypatch.setenv("NOTIFY_SOCKET", str(tmp_path / "n.sock"))
    assert sdnotify.notify("READY=1") and s.recv(100) == b"READY=1"
    name = f"mtf-test-{os.getpid()}"
    a = listener("\0" + name)
    monkeypatch.setenv("NOTIFY_SOCKET", "@" + name)
    assert sdnotify.notify("WATCHDOG=1") and a.recv(100) == b"WATCHDOG=1"
    monkeypatch.delenv("NOTIFY_SOCKET")
    assert sdnotify.notify("READY=1") is False


def test_watchdog_interval(monkeypatch):
    monkeypatch.delenv("WATCHDOG_USEC", raising=False)
    assert sdnotify.watchdog_interval_s() is None
    monkeypatch.setenv("WATCHDOG_USEC", "30000000")
    monkeypatch.delenv("WATCHDOG_PID", raising=False)
    assert sdnotify.watchdog_interval_s() == 15.0
    monkeypatch.setenv("WATCHDOG_PID", str(os.getpid()))
    assert sdnotify.watchdog_interval_s() == 15.0
    monkeypatch.setenv("WATCHDOG_PID", str(os.getpid() + 1))  # meant for another process
    assert sdnotify.watchdog_interval_s() is None


def test_real_node_ready_watchdog_stopping(tmp_path):
    sock = listener(str(tmp_path / "notify.sock"))
    cfg = tmp_path / "config.toml"
    cfg.write_text(f"""[node]
data_dir = "{tmp_path / 'data'}"
status_file = "{tmp_path / 'status.json'}"
[obd]
mode = "synthetic"
[server]
endpoints = ["http://127.0.0.1:9/ingest"]
token = "x"
[clock]
sync_probe = "always"
""")
    env = {**os.environ, "PYTHONPATH": str(NODE), "NOTIFY_SOCKET": str(tmp_path / "notify.sock"),
           "WATCHDOG_USEC": "2000000"}
    p = subprocess.Popen([sys.executable, "-m", "mtf_node", "run", "--config", str(cfg)], env=env,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    msgs = []
    try:
        end = time.monotonic() + 8
        while time.monotonic() < end:
            try:
                msgs.append((time.monotonic(), sock.recv(1000).decode()))
            except socket.timeout:
                pass
        p.send_signal(signal.SIGTERM)
        end = time.monotonic() + 10
        while time.monotonic() < end:  # read until the process has exited and the socket is empty
            try:
                msgs.append((time.monotonic(), sock.recv(1000).decode()))
            except socket.timeout:
                if p.poll() is not None:
                    break
        assert p.wait(10) == 0, p.stdout.read().decode()[-2000:]
    finally:
        if p.poll() is None:
            p.kill()
    texts = [m for _, m in msgs]
    assert texts[0] == "READY=1", texts[:3]
    pings = [t for t, m in msgs if m == "WATCHDOG=1"]
    assert len(pings) >= 6, texts
    assert max(b - a for a, b in zip(pings, pings[1:], strict=False)) <= 1.0 + 0.3  # WATCHDOG_USEC/2 = 1 s
    assert any(m.startswith("STATUS=link=connected") for m in texts)
    assert "STOPPING=1" in texts and texts.index("STOPPING=1") > texts.index("READY=1")
