"""S0: auto-pairing through a fake `bluetoothctl` executable (real subprocess, real pipes)."""
import asyncio
import json
import os
import sys

import pytest
from mtf_node import pairing

FAKE = r'''#!PYTHON
import sys, os, json
log = os.environ["BT_LOG"]
mode = os.environ.get("BT_MODE", "ok")
def note(x):
    with open(log, "a") as f: f.write(x + "\n")
args = sys.argv[1:]
note("ARGS " + " ".join(args))
if args[:1] == ["devices"]:
    print("Device 11:22:33:44:55:66 JBL Flip")
    print("Device 00:1D:A5:68:98:8B OBDII")
    print("Device 00:1D:A5:00:00:01 V-LINK")
    sys.exit(0)
if args:
    sys.exit(0)
# interactive mode
for line in sys.stdin:
    line = line.strip()
    note("IN " + line)
    if line.startswith("pair "):
        if mode == "fail":
            print("Failed to pair: org.bluez.Error.AuthenticationFailed", flush=True)
        else:
            print("Attempting to pair with " + line[5:], flush=True)
            print("[agent] Enter PIN code: ", end="", flush=True)
    elif line == os.environ.get("BT_PIN", "1234"):
        print("\nPairing successful", flush=True)
    elif line == "quit":
        break
'''


@pytest.fixture
def fake_btctl(tmp_path):
    p = tmp_path / "bluetoothctl"
    p.write_text(FAKE.replace("PYTHON", sys.executable))
    p.chmod(0o755)
    os.environ["BT_LOG"] = str(tmp_path / "bt.log")
    yield str(p), tmp_path / "bt.log"
    os.environ.pop("BT_MODE", None)


def test_pick_prefers_hint_order():
    out = "Device AA:AA:AA:AA:AA:01 V-LINK\nDevice AA:AA:AA:AA:AA:02 OBDII\nDevice AA:AA:AA:AA:AA:03 Phone"
    assert pairing.pick(out, ["OBDII", "V-LINK"]) == ("AA:AA:AA:AA:AA:02", "OBDII")
    assert pairing.pick(out, ["icar2"]) is None


def test_scan_pair_trust_and_remember(tmp_path, fake_btctl):
    btctl, log = fake_btctl
    state = tmp_path / "state.json"
    mac = asyncio.run(pairing.ensure_paired("", ["iCar2", "OBDII"], "1234", state, btctl=btctl, scan_s=1))
    assert mac == "00:1D:A5:68:98:8B"
    lines = log.read_text().splitlines()
    assert "ARGS power on" in lines and "ARGS --timeout 1 scan on" in lines
    ins = [x[3:] for x in lines if x.startswith("IN ")]
    assert ins == ["agent KeyboardOnly", "default-agent", "pair 00:1D:A5:68:98:8B", "1234",
                   "trust 00:1D:A5:68:98:8B", "quit"]
    assert json.loads(state.read_text())["obd_mac"] == mac
    log.write_text("")
    # afterwards: only the remembered MAC, no scanning
    assert asyncio.run(pairing.ensure_paired("", ["OBDII"], "1234", state, btctl=btctl)) == mac
    assert log.read_text() == ""


def test_config_mac_wins(tmp_path, fake_btctl):
    btctl, log = fake_btctl
    assert asyncio.run(pairing.ensure_paired("aa:bb:cc:dd:ee:ff", ["OBDII"], "1234", tmp_path / "s.json",
                                             btctl=btctl)) == "AA:BB:CC:DD:EE:FF"
    assert not log.exists()


def test_pair_failure_is_reported_and_nothing_remembered(tmp_path, fake_btctl):
    btctl, _ = fake_btctl
    os.environ["BT_MODE"] = "fail"
    state = tmp_path / "state.json"
    with pytest.raises(pairing.PairingError, match="AuthenticationFailed"):
        asyncio.run(pairing.ensure_paired("", ["OBDII"], "1234", state, btctl=btctl, scan_s=1))
    assert not state.exists()


def test_no_matching_device(tmp_path, fake_btctl):
    btctl, _ = fake_btctl
    with pytest.raises(pairing.PairingError, match="no Bluetooth device"):
        asyncio.run(pairing.ensure_paired("", ["iCar2"], "1234", tmp_path / "s.json", btctl=btctl, scan_s=1))
