"""S0: `mtf-node status` exit codes and messages from a status file."""
import json
import time

from mtf_node import cli


def status(**over):
    now = int(time.time() * 1000)
    st = {"version": "0.1.0", "updated_ms": now, "uptime_s": 120,
          "obd": {"mode": "bluetooth", "mac": "00:1D:A5:68:98:8B", "link": "connected", "pair_error": None,
                  "adapter": "ELM327 v1.5", "supported": ["0C"], "disabled": [], "last_error": None,
                  "garbled": 0, "reconnects": 0},
          "sampling": {"samples": 50, "last_sample_ts": now - 500, "last_values": {"rpm": 800}, "dtc": []},
          "buffer": {"depth": 3, "dropped": 0, "waiting_for_clock": 0},
          "uplink": {"last_ok_ms": now - 2000, "endpoint": "http://x/ingest", "last_error": None, "accepted": 47,
                     "duplicates": 0, "quarantined": 0, "retry_s": 1.0},
          "clock": {"synced": True, "boot_id": "abcdef123456", "offset_ms": 1}}
    for path, v in over.items():
        sec, key = path.split("__")
        st[sec][key] = v
    return st


def run(tmp_path, st, capsys, *extra):
    f = tmp_path / "status.json"
    if st is not None:
        f.write_text(json.dumps(st))
    code = cli.main(["status", "--config", str(tmp_path / "none.toml"), "--status-file", str(f), *extra])
    return code, capsys.readouterr().out


def test_healthy(tmp_path, capsys):
    code, out = run(tmp_path, status(), capsys)
    assert code == 0 and "State     : OK" in out and "rpm=800" in out


def test_missing_and_stale(tmp_path, capsys):
    assert run(tmp_path, None, capsys)[0] == 2
    st = status()
    st["updated_ms"] -= 60_000
    code, out = run(tmp_path, st, capsys)
    assert code == 2 and "stale" in out


def test_degraded_reasons(tmp_path, capsys):
    code, out = run(tmp_path, status(obd__link="no-ecu", uplink__last_error="ConnectError: refused",
                                     buffer__dropped=7), capsys)
    assert code == 1
    assert "ignition on?" in out and "upload failing" in out and "7 samples dropped" in out
    code, out = run(tmp_path, status(clock__synced=False), capsys, "--json")
    assert code == 1 and any("clock not synced" in p for p in json.loads(out)["problems"])
