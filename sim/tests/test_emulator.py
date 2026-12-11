"""S0: ELM327 emulator over real TCP sockets, a real PTY and its CLI."""
import json
import os
import re
import select
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

from sim.elm327 import protocol as P
from sim.tests.conftest import ElmClient

ROOT = Path(__file__).resolve().parents[2]


def init(c, echo=False, spaces=True, headers=False):
    c.ask("ATZ")
    c.ask("ATE1" if echo else "ATE0")
    c.ask("ATS1" if spaces else "ATS0")
    c.ask("ATH1" if headers else "ATH0")


def test_atz_identifies_and_every_reply_ends_with_double_cr_prompt(client):
    r = client.ask("ATZ")
    assert "ELM327 v2.1" in r
    for cmd in ["ATE0", "ATL0", "ATS0", "ATH0", "ATSP0", "ATAT1", "ATST32", "ATAL", "ATD", "AT@1",
                "ATI", "ATDPN", "ATRV", "ATXYZ", "0100", "010C", "01FF", "03", "HELLO"]:
        r = client.ask(cmd)
        assert r.endswith("\r\r>"), (cmd, r)


def test_at_command_replies(client):
    client.ask("ATE0")
    assert client.ask("ATXYZ") == "OK\r\r>"            # unknown AT → OK
    assert client.ask("ATAL") == "OK\r\r>"
    assert client.ask("ATST32") == "OK\r\r>"
    assert client.ask("ATAT1") == "OK\r\r>"
    assert client.ask("ATSP3") == "OK\r\r>"
    assert client.ask("ATSPZ") == "?\r\r>"
    assert client.ask("ATSTZZ") == "?\r\r>"
    assert client.ask("AT@1") == "OBDII to RS232 Interpreter\r\r>"
    assert client.ask("ATI") == "ELM327 v2.1\r\r>"
    assert re.fullmatch(r"\d{1,2}\.\dV\r\r>", client.ask("ATRV"))
    assert client.ask("ATDP") == "ISO 9141-2\r\r>"


def test_atd_restores_defaults_but_keeps_echo(client):
    client.ask("ATE0")
    client.ask("ATS0")
    client.ask("ATH1")
    client.ask("ATL1")
    assert client.ask("ATD") == "OK\r\r>"
    r = client.ask("010D")
    assert re.fullmatch(r"(SEARCHING\.\.\.\r)?41 0D [0-9A-F]{2}\r\r>", r), r


def test_atz_restores_echo_and_defaults(client):
    client.ask("ATE0")
    client.ask("ATH1")
    r = client.ask("ATZ")
    assert r.startswith("ATZ\r")
    client.ask("ATE0")
    assert re.fullmatch(r"(SEARCHING\.\.\.\r)?41 0D [0-9A-F]{2}\r\r>", client.ask("010D"))


def test_empty_line_repeats_last_command(client):
    init(client)
    client.ask("010D")
    assert re.fullmatch(r"41 0D [0-9A-F]{2}\r\r>", client.ask(""))


def test_response_count_digit_is_accepted(client):
    init(client)
    client.ask("010D")
    assert P.parse_response(client.ask("010C1"), 1, 0x0C)


def test_echo_on_by_default_then_off(client):
    assert client.ask("ATI").startswith("ATI\r")
    client.ask("ATE0")
    assert client.ask("ATI") == "ELM327 v2.1\r\r>"


def test_linefeeds(client):
    client.ask("ATE0")
    client.ask("ATL1")
    assert client.ask("ATI") == "ELM327 v2.1\r\n\r\n>"


def test_spaces_and_headers_variants(client):
    init(client, spaces=True)
    assert re.fullmatch(r"(SEARCHING\.\.\.\r)?41 0D [0-9A-F]{2}\r\r>", client.ask("010D"))
    client.ask("ATS0")
    assert re.fullmatch(r"410D[0-9A-F]{2}\r\r>", client.ask("010D"))
    client.ask("ATH1")
    r = client.ask("010D")
    assert re.fullmatch(r"486B10410D[0-9A-F]{4}\r\r>", r)
    assert P.parse_response(r, 1, 0x0D, headers=True) is not None  # checksum valid


def test_searching_only_on_first_request_after_auto_protocol(client):
    init(client)
    client.ask("ATSP0")
    assert client.ask("010D").startswith("SEARCHING...")
    assert not client.ask("010D").startswith("SEARCHING")
    assert client.ask("ATDPN").startswith("A3")
    client.ask("ATSP3")
    assert not client.ask("010D").startswith("SEARCHING")
    assert client.ask("ATDPN").startswith("3")


def test_supported_pid_bitmaps(client):
    init(client)
    pids = P.decode_supported(0, P.parse_response(client.ask("0100"), 1, 0x00))
    assert {0x04, 0x05, 0x06, 0x07, 0x0B, 0x0C, 0x0D, 0x0F, 0x10, 0x11, 0x1F, 0x20} <= pids
    assert P.decode_supported(0x20, P.parse_response(client.ask("0120"), 1, 0x20)) == set()
    assert "NO DATA" in client.ask("0140")


def test_unsupported_pid_and_mode_no_data_garbage_question_mark(client):
    init(client)
    assert "NO DATA" in client.ask("01FF")
    assert "NO DATA" in client.ask("0902")
    assert client.ask("HELLO") == "?\r\r>"
    assert client.ask("01G1") == "?\r\r>"


def test_no_maf_ecu(emulator_factory):
    e = emulator_factory(has_maf=False)
    c = ElmClient(e.port)
    init(c)
    pids = P.decode_supported(0, P.parse_response(c.ask("0100"), 1, 0x00))
    assert 0x10 not in pids and 0x0B in pids
    assert "NO DATA" in c.ask("0110")
    c.close()


def test_values_served_equal_ground_truth(emu, client):
    init(client)
    served = []
    for pid in (0x0C, 0x0D, 0x05, 0x0F, 0x11, 0x04, 0x0B, 0x06, 0x07, 0x10, 0x1F):
        data = P.parse_response(client.ask(f"01{pid:02X}"), 1, pid)
        served.append((P.PIDS[pid].field, P.decode_pid(pid, data)))
    volts = P.parse_voltage(client.ask("ATRV"))
    with urllib.request.urlopen(f"http://127.0.0.1:{emu.ctl_port}/truth?since=0") as r:
        truth = json.loads(r.read())["truth"]
    assert [(t["field"], t["value"]) for t in truth] == served + [("battery_v", volts)]
    now = time.time() * 1000
    assert all(now - 10_000 < t["ts"] <= now for t in truth)


def test_ground_truth_since_filter(emu, client):
    init(client)
    client.ask("010C")
    time.sleep(0.02)
    mark = int(time.time() * 1000) + 1
    time.sleep(0.02)
    client.ask("010D")
    with urllib.request.urlopen(f"http://127.0.0.1:{emu.ctl_port}/truth?since={mark}") as r:
        truth = json.loads(r.read())["truth"]
    assert [t["field"] for t in truth] == ["kph"]
    assert all(t["ts"] >= mark for t in truth)


def test_values_are_plausible_for_a_cold_idle(client):
    init(client)
    rpm = P.decode_pid(0x0C, P.parse_response(client.ask("010C"), 1, 0x0C))
    kph = P.decode_pid(0x0D, P.parse_response(client.ask("010D"), 1, 0x0D))
    assert 600 < rpm < 1400 and kph == 0


def test_dtc_mode03_and_mode04_clear(emulator_factory):
    e = emulator_factory(faults=["dtc"])
    c = ElmClient(e.port)
    init(c)
    frames = P.parse_frames(c.ask("03"))
    assert P.decode_mode03(frames) == ["P0171"]
    mil, n = P.decode_monitor_status(P.parse_response(c.ask("0101"), 1, 0x01))
    assert mil and n == 1
    assert P.parse_frames(c.ask("04")) == [b"\x44"]
    assert P.decode_mode03(P.parse_frames(c.ask("03"))) == []
    c.close()


def test_latency_within_kline_range(emulator_factory):
    e = emulator_factory(latency=(60, 120))
    c = ElmClient(e.port)
    init(c)
    c.ask("010C")
    times = []
    for _ in range(8):
        t0 = time.monotonic()
        c.ask("010C")
        times.append(time.monotonic() - t0)
    assert min(times) >= 0.055 and max(times) < 1.0, times
    assert sum(times) / len(times) < 0.3, times
    t0 = time.monotonic()
    c.ask("ATI")  # AT commands are answered by the adapter, not the slow K-line
    assert time.monotonic() - t0 < min(times)
    c.close()


def control(e, method, path):
    req = urllib.request.Request(f"http://127.0.0.1:{e.ctl_port}{path}", method=method)
    with urllib.request.urlopen(req) as r:
        return json.loads(r.read())


def test_control_endpoint_toggles_faults(emu, client):
    init(client)
    assert control(emu, "POST", "/fault/weak-alternator")["faults"] == ["weak-alternator"]
    assert P.parse_voltage(client.ask("ATRV")) < 13.2
    control(emu, "DELETE", "/fault/weak-alternator")
    assert P.parse_voltage(client.ask("ATRV")) > 13.4
    control(emu, "POST", "/fault/lean")
    assert P.decode_mode03(P.parse_frames(client.ask("03"))) == ["P0171"]
    assert control(emu, "POST", "/faults/clear")["faults"] == []
    st = control(emu, "GET", "/state")
    assert st["faults"] == [] and st["running"] and st["requests"] >= 1


def test_drop_fault_closes_connection_once(emu, client):
    init(client)
    before = control(emu, "GET", "/state")["connections"]
    control(emu, "POST", "/fault/drop")
    client.s.settimeout(2)
    client.s.sendall(b"010C\r")
    t0 = time.monotonic()
    try:
        data = client.s.recv(1024)
    except ConnectionResetError:
        data = b""
    assert data == b"" and time.monotonic() - t0 < 1.0  # a real close, not a timeout
    assert "drop" not in control(emu, "GET", "/state")["faults"]
    c2 = ElmClient(emu.port)
    init(c2)
    assert P.parse_response(c2.ask("010C"), 1, 0x0C)
    assert control(emu, "GET", "/state")["connections"] == before + 1
    c2.close()


def test_slow_fault(emu, client):
    init(client)
    control(emu, "POST", "/fault/slow")
    t0 = time.monotonic()
    client.ask("010D")
    assert time.monotonic() - t0 >= 0.95


def test_garbled_fault_corrupts_some_replies(emu, client):
    init(client)
    control(emu, "POST", "/fault/garbled")
    bad = 0
    for _ in range(60):
        try:
            P.parse_response(client.ask("010C"), 1, 0x0C)
        except ValueError:
            bad += 1
    assert 3 <= bad <= 35, bad


def test_no_ecu_and_engine_stop(emu, client):
    init(client)
    control(emu, "POST", "/fault/no-ecu")
    with pytest.raises(P.BusError):
        P.parse_response(client.ask("010C"), 1, 0x0C)
    control(emu, "DELETE", "/fault/no-ecu")
    assert P.parse_response(client.ask("010C"), 1, 0x0C)
    control(emu, "POST", "/engine/stop")
    with pytest.raises(P.BusError):
        P.parse_response(client.ask("010C"), 1, 0x0C)
    assert P.parse_voltage(client.ask("ATRV")) < 13.0  # battery only, engine off
    control(emu, "POST", "/engine/start")
    assert P.parse_response(client.ask("010C"), 1, 0x0C)


def test_speedup_advances_model_time(emulator_factory):
    e = emulator_factory(speedup=600)
    c = ElmClient(e.port)
    init(c)
    first = P.decode_pid(0x1F, P.parse_response(c.ask("011F"), 1, 0x1F))
    time.sleep(0.5)
    second = P.decode_pid(0x1F, P.parse_response(c.ask("011F"), 1, 0x1F))
    assert second - first >= 200  # 0.5 s real ≈ 300 s simulated
    c.close()


def test_two_clients_share_one_car(emu):
    a, b = ElmClient(emu.port), ElmClient(emu.port)
    init(a)
    init(b)
    assert P.parse_response(a.ask("010D"), 1, 0x0D) == P.parse_response(b.ask("010D"), 1, 0x0D)
    a.close()
    b.close()


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def start_cli(*args):
    p = subprocess.Popen([sys.executable, "-m", "sim.elm327.emulator", *args], cwd=ROOT,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    return p


def read_line_matching(p, pattern, timeout=10):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        r, _, _ = select.select([p.stdout], [], [], 0.2)
        if r:
            line = p.stdout.readline()
            m = re.search(pattern, line)
            if m:
                return m
    raise AssertionError(f"no line matching {pattern}")


def test_cli_tcp_with_fault_and_control_port():
    port, ctl = free_port(), free_port()
    p = start_cli("--tcp", str(port), "--seed", "3", "--fault", "dtc", "--control-port", str(ctl), "--latency", "0")
    try:
        read_line_matching(p, r"control http")
        c = ElmClient(port)
        init(c)
        assert P.decode_mode03(P.parse_frames(c.ask("03"))) == ["P0171"]
        c.close()
        with urllib.request.urlopen(f"http://127.0.0.1:{ctl}/state") as r:
            assert json.loads(r.read())["faults"] == ["dtc"]
    finally:
        p.terminate()
        p.wait(5)


def test_cli_pty_transport(tmp_path):
    link = tmp_path / "elm"
    p = start_cli("--pty", "--pty-link", str(link), "--seed", "2", "--latency", "0")
    try:
        m = read_line_matching(p, r"pty (\S+)")
        assert os.path.realpath(link) == m.group(1)
        fd = os.open(str(link), os.O_RDWR | os.O_NOCTTY)
        try:
            def ask(cmd):
                os.write(fd, (cmd + "\r").encode())
                buf = b""
                end = time.monotonic() + 5
                while not buf.endswith(b">") and time.monotonic() < end:
                    r, _, _ = select.select([fd], [], [], 0.2)
                    if r:
                        buf += os.read(fd, 1024)
                return buf.decode()
            assert "ELM327" in ask("ATZ")
            ask("ATE0")
            rpm = P.decode_pid(0x0C, P.parse_response(ask("010C"), 1, 0x0C))
            assert 500 < rpm < 1500
        finally:
            os.close(fd)
    finally:
        p.terminate()
        p.wait(5)


def test_cli_pty_drop_resets_adapter_and_keeps_serving(tmp_path):
    link = tmp_path / "elm"
    ctl = free_port()
    p = start_cli("--pty", "--pty-link", str(link), "--seed", "2", "--latency", "0", "--control-port", str(ctl))
    try:
        read_line_matching(p, r"control http")
        fd = os.open(str(link), os.O_RDWR | os.O_NOCTTY)

        def ask(cmd, timeout=2):
            os.write(fd, (cmd + "\r").encode())
            buf, end = b"", time.monotonic() + timeout
            while not buf.endswith(b">") and time.monotonic() < end:
                r, _, _ = select.select([fd], [], [], 0.1)
                if r:
                    buf += os.read(fd, 1024)
            return buf.decode()
        try:
            ask("ATE0")
            assert ask("ATI") == "ELM327 v2.1\r\r>"
            urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{ctl}/fault/drop", method="POST"))
            assert ask("010C", timeout=0.5) == ""            # dropped: no answer (a hang is caught below)
            assert ask("ATI").startswith("ATI\r")            # new session: echo back on (defaults)
        finally:
            os.close(fd)
    finally:
        p.terminate()
        p.wait(5)


def _bluetooth_usable() -> bool:
    try:
        s = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
        s.bind(("00:00:00:00:00:00", 1))
        s.close()
        return True
    except (AttributeError, OSError):
        return False


@pytest.mark.skipif(_bluetooth_usable(), reason="host has working Bluetooth; RFCOMM is covered by H2 (DECISIONS D-009)")
def test_cli_rfcomm_without_bluetooth_fails_cleanly():
    p = subprocess.run([sys.executable, "-m", "sim.elm327.emulator", "--rfcomm", "1"], cwd=ROOT,
                       capture_output=True, text=True, timeout=20)
    if p.returncode == 0:
        raise AssertionError("expected failure without a Bluetooth adapter")
    assert "Traceback" not in p.stderr and "BlueZ" in p.stderr, p.stderr


def test_cli_requires_a_transport():
    p = subprocess.run([sys.executable, "-m", "sim.elm327.emulator"], cwd=ROOT, capture_output=True, text=True,
                       timeout=10)
    assert p.returncode != 0 and "--tcp" in p.stderr


def test_stopped_fault_answers_stopped_once(emu, client):
    init(client)
    control(emu, "POST", "/fault/stopped")
    with pytest.raises(P.Stopped):
        P.parse_response(client.ask("010C"), 1, 0x0C)
    assert "stopped" not in control(emu, "GET", "/state")["faults"]
    assert P.parse_response(client.ask("010C"), 1, 0x0C)


def test_parked_engine_cools_down_with_scaled_time():
    """Engine off for 10 real seconds at speedup 60 = 10 simulated minutes of soak (Newton cooling)."""
    import math

    from sim.elm327.emulator import Ecu
    now = [0.0]
    ecu = Ecu(seed=2, speedup=60, ambient_c=15.0, clock=lambda: now[0])
    now[0] = 30.0                     # 30 min simulated driving: warm
    warm = ecu.sync()["coolant_c"]
    assert warm > 80
    ecu.stop_engine()
    now[0] = 40.0                     # 10 s parked × 60 = 600 s
    ecu.start_engine()
    expected = 15.0 + (warm - 15.0) * math.exp(-600 / 1800)
    assert abs(ecu.model.snapshot()["coolant_c"] - round(expected, 1)) <= 0.2
    assert ecu.ignition_on()
    # an immediate restart barely cools
    ecu.stop_engine()
    ecu.start_engine()
    assert abs(ecu.model.snapshot()["coolant_c"] - round(expected, 1)) <= 0.3


def test_rfcomm_server_path_serves_the_elm_protocol_on_a_stream_socket():
    """start_rfcomm with a TCP socket in place of the Bluetooth one: everything after the socket (listen,
    SDP registration attempt, serving) is the RFCOMM code path. The Bluetooth link itself is H2."""
    import asyncio
    import socket as s_

    from sim.elm327.emulator import Ecu, Emulator

    def tcp_socket(channel):
        assert channel == 3
        s = s_.socket(s_.AF_INET, s_.SOCK_STREAM)
        s.bind(("127.0.0.1", 0))
        return s

    async def go():
        emu = Emulator(Ecu(seed=1), (0, 0), seed=1)
        srv = await emu.start_rfcomm(3, make_socket=tcp_socket)
        port = srv.sockets[0].getsockname()[1]
        reader, writer = await asyncio.open_connection("127.0.0.1", port)

        async def ask(cmd):
            writer.write(cmd.encode() + b"\r")
            await writer.drain()
            return (await asyncio.wait_for(reader.readuntil(b">"), 5)).decode()
        banner = await ask("ATZ")
        await ask("ATE0")
        rpm = await ask("010C")
        writer.close()
        await emu.close()
        return banner, rpm, emu.connections
    banner, rpm, conns = asyncio.run(go())
    assert "ELM327" in banner and re.search(r"41 ?0C", rpm) and conns == 1


def test_bt_name_setup_script_and_validation():
    """The properties H2 needs from the bluetoothctl script, not its exact wording."""
    from sim.elm327.emulator import bluetooth_setup_script
    lines = bluetooth_setup_script("V-LINK")
    assert lines[0] == "power on"
    assert "system-alias V-LINK" in lines
    assert {"pairable on", "discoverable on", "discoverable-timeout 0"} <= set(lines)
    assert lines.index("discoverable-timeout 0") < lines.index("discoverable on")
    assert lines.index("agent NoInputNoOutput") + 1 == lines.index("default-agent")
    for bad in ("bad;name", "two\nlines", "", "x" * 33):
        with pytest.raises(SystemExit, match="bt-name"):
            bluetooth_setup_script(bad)


FAKE_BTCTL = """#!/bin/sh
# fake bluetoothctl: answers `show`, records the interactive session, stays alive like the real one
if [ "$1" = "show" ]; then echo "Controller 00:11:22:33:44:55 (public)"; exit 0; fi
echo $$ > "$BT_LOG.pid"
cat > "$BT_LOG"
exec sleep 60   # like the real one: stdin closing does not end it, only the emulator's terminate() does
"""


def _fake_btctl(tmp_path, body=FAKE_BTCTL):
    d = tmp_path / "bin"
    d.mkdir()
    (d / "bluetoothctl").write_text(body)
    (d / "bluetoothctl").chmod(0o755)
    return {**os.environ, "PATH": f"{d}:{os.environ['PATH']}", "BT_LOG": str(tmp_path / "bt.log")}


def test_bt_name_runs_the_agent_for_the_emulator_s_lifetime(tmp_path):
    """Real emulator process (TCP socket in place of the Bluetooth one, set by the launcher below) with a
    fake bluetoothctl: it gets the script, keeps running, and is stopped together with the emulator."""
    env = _fake_btctl(tmp_path)
    launcher = (
        "import socket, sys\n"
        "from sim.elm327 import emulator as e\n"
        "def tcp(ch):\n"
        "    s = socket.socket(); s.bind(('127.0.0.1', 0)); return s\n"
        "e.Emulator.rfcomm_socket = staticmethod(tcp)\n"
        "e.main(sys.argv[1:])\n")
    p = subprocess.Popen([sys.executable, "-c", launcher, "--rfcomm", "1", "--bt-name", "OBDII"], cwd=ROOT,
                         env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        pid_file = tmp_path / "bt.log.pid"
        end = time.time() + 15
        while not (pid_file.exists() and pid_file.read_text().strip()) and time.time() < end:
            time.sleep(0.1)
        agent = int(pid_file.read_text())
        time.sleep(0.5)
        os.kill(agent, 0)  # still running: the agent lives in this session
        assert (tmp_path / "bt.log").read_text().splitlines()[:2] == ["power on", "system-alias OBDII"]
    finally:
        p.send_signal(signal.SIGINT)
        out, err = p.communicate(timeout=15)
    assert "bluetooth name 'OBDII'" in out, err
    end = time.time() + 5
    while time.time() < end:
        try:
            os.kill(agent, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        raise AssertionError("bluetoothctl agent still running after the emulator stopped")


def test_bt_name_errors_are_clear(tmp_path):
    from sim.elm327.emulator import start_bluetooth_agent
    env = _fake_btctl(tmp_path, "#!/bin/sh\necho 'No default controller available'\n")
    old = os.environ["PATH"]
    try:
        os.environ["PATH"] = env["PATH"]
        with pytest.raises(SystemExit, match="no Bluetooth controller"):
            start_bluetooth_agent("OBDII")
        os.environ["PATH"] = str(tmp_path / "empty")
        with pytest.raises(SystemExit, match="needs bluetoothctl"):
            start_bluetooth_agent("OBDII")
    finally:
        os.environ["PATH"] = old


def test_bt_name_requires_rfcomm():
    p = subprocess.run([sys.executable, "-m", "sim.elm327.emulator", "--tcp", "0", "--bt-name", "OBDII"], cwd=ROOT,
                       capture_output=True, text=True, timeout=20)
    assert p.returncode != 0 and "--bt-name only makes sense with --rfcomm" in p.stderr
