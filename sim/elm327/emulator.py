"""ELM327 emulator: a fake Vgate iCar2 + fake Corolla ECU at protocol level.

The node talks to it unchanged except for the transport:
    python3 -m sim.elm327.emulator --tcp 35000 --seed 1
    python3 -m sim.elm327.emulator --pty --pty-link /tmp/elm
    python3 -m sim.elm327.emulator --rfcomm 1          # Bluetooth SPP server (H2, needs BlueZ)
    python3 -m sim.elm327.emulator --rfcomm 1 --bt-name OBDII   # ...and look like an iCar2 to the Pi
Options: --speedup N, --fault NAME (repeatable), --control-port PORT, --latency 60-120 (ms).

Control endpoint (HTTP, 127.0.0.1:--control-port):
    GET  /state              faults, current true values, DTCs, request counters
    GET  /truth?since=<ms>   ground truth: every value served, with wall-clock ms timestamps
    POST /fault/<name>       activate a fault        DELETE /fault/<name>   deactivate
    POST /faults/clear       clear all faults
    POST /engine/stop        ignition off (no-ecu)   POST /engine/start
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import re
import socket
import subprocess
import sys
import time
import tty
from collections import deque
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlparse

from . import protocol as P
from .driving_model import DrivingModel
from .faults import FaultSet, normalize

ELM_VERSION = "ELM327 v2.1"
DEVICE_DESC = "OBDII to RS232 Interpreter"

# Mode 01 PIDs this fake ECU answers (and advertises in the 0100 bitmap). A new PID must be added here too.
SUPPORTED_MODE01 = {0x01, 0x04, 0x05, 0x06, 0x07, 0x0B, 0x0C, 0x0D, 0x0F, 0x10, 0x11, 0x1F, 0x20}


class Drop(Exception):
    """Raised by a session to make the server close the connection (the 'drop' fault)."""


@dataclass
class Truth:
    ts: int  # wall-clock epoch ms when the value was served
    cmd: str
    field: str
    value: float | int | list | None


class Ecu:
    """The fake car: a driving model advanced in (scaled) real time, plus DTC memory."""

    def __init__(self, seed: int = 1, faults: FaultSet | None = None, speedup: float = 1.0,
                 has_maf: bool = True, ambient_c: float | None = None, clock=time.monotonic):
        self.faults = faults if faults is not None else FaultSet()
        self.model = DrivingModel(seed=seed, faults=self.faults, has_maf=has_maf, ambient_c=ambient_c)
        self.speedup = speedup
        self.clock = clock
        self._last = clock()
        self.cleared: set[str] = set()  # DTCs cleared by Mode 04 while their fault persists
        self.supported = set(SUPPORTED_MODE01) - (set() if has_maf else {0x10})
        self.truth: deque[Truth] = deque(maxlen=200_000)
        self.requests = 0

    def sync(self) -> dict:
        now = self.clock()
        elapsed = max(0.0, now - self._last) * self.speedup
        self._last = now
        if elapsed:
            self.model.advance(elapsed)
        return self.model.snapshot()

    def stop_engine(self) -> None:
        self.sync()
        self.model.stop_engine()
        self._stopped_at = self.clock()

    def start_engine(self) -> None:
        """Ignition on again; while parked the engine cooled down (scaled time, like driving)."""
        self.sync()
        stopped = getattr(self, "_stopped_at", None)
        if stopped is not None:
            self.model.soak(max(0.0, self.clock() - stopped) * self.speedup)
            self._stopped_at = None
        self.model.start_engine()

    def ignition_on(self) -> bool:
        return self.model.running and "no-ecu" not in self.faults

    def dtcs(self) -> list[str]:
        return [c for c in self.model.dtcs() if c not in self.cleared]

    def clear_dtcs(self) -> None:
        self.cleared |= set(self.model.dtcs())

    def record(self, cmd: str, field_: str, value) -> None:
        self.truth.append(Truth(int(time.time() * 1000), cmd, field_, value))


@dataclass
class Settings:
    echo: bool = True
    linefeeds: bool = False
    spaces: bool = True
    headers: bool = False
    protocol: int = 0  # 0 = automatic
    adaptive: int = 1
    timeout_hex: int = 0x32
    detected: bool = False


@dataclass
class Session:
    """One adapter connection. ``handle`` turns one command line into the bytes the ELM sends."""

    ecu: Ecu
    latency_ms: tuple[int, int] = (60, 120)
    rng: random.Random = field(default_factory=lambda: random.Random(7))
    st: Settings = field(default_factory=Settings)
    last_cmd: str = ""

    @property
    def eol(self) -> str:
        return "\r\n" if self.st.linefeeds else "\r"

    def _wrap(self, raw_cmd: str, lines: list[str], lead_blank: bool = False) -> str:
        out = ""
        if self.st.echo:
            out += raw_cmd + self.eol
        if lead_blank:
            out += self.eol
        out += self.eol.join(lines) + self.eol + self.eol + ">"
        return out

    async def handle(self, raw: str) -> str:
        raw = raw.strip("\n").strip()
        cmd = raw.replace(" ", "").upper()
        if cmd == "" and self.last_cmd:  # empty line repeats the last command
            cmd = self.last_cmd
        if not cmd:
            return ">"
        self.last_cmd = cmd
        if cmd.startswith("AT"):
            lines, lead = self._at(cmd[2:])
            return self._wrap(raw, lines, lead)
        return await self._obd(raw, cmd)

    # ------------------------------------------------------------ AT commands

    def _at(self, a: str) -> tuple[list[str], bool]:
        st = self.st
        if a in ("Z", "WS"):
            self.st = Settings(echo=True)
            return [ELM_VERSION], True
        if a == "D":
            keep_echo = st.echo
            self.st = Settings(echo=keep_echo)
            return ["OK"], False
        if a == "I":
            return [ELM_VERSION], False
        if a == "@1":
            return [DEVICE_DESC], False
        if a == "RV":
            snap = self.ecu.sync()
            v = snap["battery_v"]
            self.ecu.record("ATRV", "battery_v", round(v, 1))
            return [f"{v:.1f}V"], False
        if a == "DPN":
            return [("A" if st.protocol == 0 else "") + "3"], False
        if a == "DP":
            return [("AUTO, " if st.protocol == 0 else "") + "ISO 9141-2"], False
        if len(a) == 2 and a[0] in "ELSH" and a[1] in "01":
            setattr(st, {"E": "echo", "L": "linefeeds", "S": "spaces", "H": "headers"}[a[0]], a[1] == "1")
            return ["OK"], False
        if a.startswith("SPA") or a.startswith("SP"):
            n = a[3:] if a.startswith("SPA") else a[2:]
            if len(n) == 1 and n in "0123456789ABC":
                st.protocol, st.detected = int(n, 16), False
                return ["OK"], False
            return ["?"], False
        if a.startswith("AT") and len(a) == 3 and a[2] in "012":
            st.adaptive = int(a[2])
            return ["OK"], False
        if a.startswith("ST") and len(a) == 4:
            try:
                st.timeout_hex = int(a[2:], 16)
            except ValueError:
                return ["?"], False
            return ["OK"], False
        return ["OK"], False  # ATAL and anything else: OK

    # ------------------------------------------------------------ OBD requests

    async def _obd(self, raw: str, cmd: str) -> str:
        ecu, f = self.ecu, self.ecu.faults
        if any(c not in "0123456789ABCDEF" for c in cmd) or len(cmd) < 2:
            return self._wrap(raw, ["?"])
        if len(cmd) % 2:  # trailing response-count digit, e.g. "010C1"
            cmd = cmd[:-1]
        ecu.requests += 1
        if "drop" in f:
            f.off("drop")  # one-shot: the node must reconnect
            raise Drop()
        if "stopped" in f:
            f.off("stopped")  # one-shot: what an ELM327 says when a request was interrupted
            return self._wrap(raw, ["STOPPED"])
        delay = self.rng.uniform(*self.latency_ms) / 1000
        if "slow" in f:
            delay = self.rng.uniform(1.0, 1.5)
        if delay:
            await asyncio.sleep(delay)

        lines: list[str] = []
        if self.st.protocol == 0 and not self.st.detected:
            lines.append("SEARCHING...")
        if not ecu.ignition_on():
            lines.append("BUS INIT: ...ERROR" if self.st.protocol in (0, 3, 4, 5) else "UNABLE TO CONNECT")
            return self._wrap(raw, lines)
        self.st.detected = True

        data = bytes.fromhex(cmd)
        mode, rest = data[0], data[1:]
        payloads = self._answer(cmd, mode, rest)
        if payloads is None:
            lines.append("NO DATA")
        else:
            lines += [P.format_frame(p, spaces=self.st.spaces, headers=self.st.headers) for p in payloads]
        if "garbled" in f and self.rng.random() < 0.25 and payloads:
            lines[-1] = self._garble(lines[-1])
        return self._wrap(raw, lines)

    def _answer(self, cmd: str, mode: int, rest: bytes) -> list[bytes] | None:
        ecu = self.ecu
        if mode == 0x01 and len(rest) == 1:
            pid = rest[0]
            if pid in P.BITMAP_PIDS:
                if pid != 0x00 and pid not in ecu.supported:
                    return None
                return [bytes([0x41, pid]) + P.encode_supported(pid, ecu.supported)]
            if pid not in ecu.supported:
                return None
            snap = ecu.sync()
            if pid == P.MONITOR_STATUS_PID:
                d = ecu.dtcs()
                return [bytes([0x41, pid]) + P.encode_monitor_status(bool(d), len(d))]
            spec = P.PIDS[pid]
            value = snap.get(spec.field)
            if value is None:
                return None
            enc = P.encode_pid(pid, value)
            ecu.record(cmd, spec.field, P.decode_pid(pid, enc))
            return [bytes([0x41, pid]) + enc]
        if mode == 0x03 and not rest:
            d = ecu.dtcs()
            ecu.record(cmd, "dtc", d)
            return P.encode_mode03(d)
        if mode == 0x04 and not rest:
            ecu.clear_dtcs()
            ecu.record(cmd, "clear_dtc", True)
            return [b"\x44"]
        return None

    def _garble(self, line: str) -> str:
        r = self.rng.random()
        if r < 0.4:
            return line[: max(1, len(line) // 2)]  # truncated
        pos = self.rng.randrange(len(line))
        return line[:pos] + self.rng.choice("GZ#~") + line[pos + 1:]


# ------------------------------------------------------------ transports


async def serve_connection(session: Session, read, write, close) -> None:
    buf = b""
    try:
        while True:
            data = await read()
            if not data:
                return
            buf += data
            while b"\r" in buf:
                line, buf = buf.split(b"\r", 1)
                try:
                    out = await session.handle(line.decode("ascii", errors="replace"))
                except Drop:
                    return
                await write(out.encode("ascii"))
    finally:
        close()


class Emulator:
    def __init__(self, ecu: Ecu, latency_ms: tuple[int, int] = (60, 120), seed: int = 1):
        self.ecu = ecu
        self.latency_ms = latency_ms
        self.seed = seed
        self._n = 0
        self.connections = 0
        self._writers: set[asyncio.StreamWriter] = set()
        self._servers: list[asyncio.Server] = []

    async def close(self) -> None:
        for srv in self._servers:
            srv.close()
        for w in list(self._writers):
            w.close()
        for srv in self._servers:
            await srv.wait_closed()

    def new_session(self) -> Session:
        self._n += 1
        self.connections += 1
        return Session(self.ecu, self.latency_ms, random.Random(self.seed * 1000 + self._n))

    async def _stream_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        async def write(b: bytes):
            writer.write(b)
            await writer.drain()

        def close():
            self._writers.discard(writer)
            writer.close()

        self._writers.add(writer)
        await serve_connection(self.new_session(), lambda: reader.read(512), write, close)

    async def start_tcp(self, host: str, port: int) -> asyncio.Server:
        srv = await asyncio.start_server(self._stream_client, host, port)
        self._servers.append(srv)
        return srv

    @staticmethod
    def rfcomm_socket(channel: int) -> socket.socket:
        try:
            s = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
            s.bind(("00:00:00:00:00:00", channel))
        except (AttributeError, OSError) as e:
            raise SystemExit(f"--rfcomm needs Linux Bluetooth (BlueZ) and a powered adapter: {e}") from e
        return s

    async def start_rfcomm(self, channel: int, make_socket=None) -> asyncio.Server:
        """Bluetooth SPP server: native RFCOMM socket (Linux/BlueZ), SDP record via sdptool if present.
        `make_socket(channel)` returns the bound stream socket (tests pass a TCP one: same code after it)."""
        s = (make_socket or self.rfcomm_socket)(channel)
        s.listen(1)
        s.setblocking(False)
        try:
            ok = subprocess.run(["sdptool", "add", f"--channel={channel}", "SP"],
                                capture_output=True, timeout=10).returncode == 0
        except (FileNotFoundError, subprocess.TimeoutExpired):
            ok = False
        if not ok:
            print("warning: could not register the SPP SDP record (sdptool); "
                  "the node falls back to channel 1", file=sys.stderr)
        return await asyncio.start_server(self._stream_client, sock=s)

    async def start_pty(self, link: str | None = None) -> str:
        master, slave = os.openpty()
        tty.setraw(slave)
        path = os.ttyname(slave)
        if link:
            try:
                os.unlink(link)
            except FileNotFoundError:
                pass
            os.symlink(path, link)
        os.set_blocking(master, False)
        loop = asyncio.get_running_loop()
        self._pty_keep = slave  # keep the slave open so the master never sees EOF between clients
        queue: asyncio.Queue[bytes] = asyncio.Queue()

        def on_readable():
            try:
                data = os.read(master, 512)
            except (BlockingIOError, OSError):
                return
            queue.put_nowait(data)

        loop.add_reader(master, on_readable)

        async def write(b: bytes):
            view = memoryview(b)
            while view:
                try:
                    n = os.write(master, view)
                    view = view[n:]
                except BlockingIOError:
                    await asyncio.sleep(0.001)

        session = self.new_session()

        async def run():
            # A PTY is one long-lived "connection"; a drop fault just resets the adapter state.
            nonlocal session
            while True:
                await serve_connection(session, queue.get, write, lambda: None)
                session = self.new_session()

        self._pty_task = asyncio.ensure_future(run())
        return path

    # -------------------------------------------------------- control endpoint

    async def start_control(self, host: str, port: int) -> asyncio.Server:
        srv = await asyncio.start_server(self._control_client, host, port)
        self._servers.append(srv)
        return srv

    def state(self) -> dict:
        snap = self.ecu.sync()
        return {"faults": sorted(self.ecu.faults.active), "values": snap, "dtcs": self.ecu.dtcs(),
                "running": self.ecu.model.running, "requests": self.ecu.requests,
                "connections": self.connections}

    async def _control_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            method, target, _ = head.decode().split("\r\n", 1)[0].split(" ", 2)
            length = 0
            for line in head.decode().split("\r\n")[1:]:
                if line.lower().startswith("content-length:"):
                    length = int(line.split(":", 1)[1])
            if length:
                await reader.readexactly(length)
            status, body = self.control(method, target)
        except Exception as e:  # noqa: BLE001 - report any control error to the caller
            status, body = 400, {"error": str(e)}
        data = json.dumps(body).encode()
        writer.write(f"HTTP/1.1 {status} {'OK' if status == 200 else 'ERR'}\r\nContent-Type: application/json\r\n"
                     f"Content-Length: {len(data)}\r\nConnection: close\r\n\r\n".encode() + data)
        await writer.drain()
        writer.close()

    def control(self, method: str, target: str) -> tuple[int, dict]:
        u = urlparse(target)
        parts = [p for p in u.path.split("/") if p]
        f = self.ecu.faults
        if method == "GET" and parts == ["state"]:
            return 200, self.state()
        if method == "GET" and parts == ["truth"]:
            since = int(parse_qs(u.query).get("since", ["0"])[0])
            rows = [t.__dict__ for t in self.ecu.truth if t.ts >= since]
            return 200, {"truth": rows}
        if len(parts) == 2 and parts[0] == "fault" and method in ("POST", "DELETE"):
            name = normalize(parts[1])
            (f.on if method == "POST" else f.off)(name)
            if method == "POST":
                self.ecu.cleared.clear()
            return 200, {"faults": sorted(f.active)}
        if method == "POST" and parts == ["faults", "clear"]:
            f.clear()
            return 200, {"faults": []}
        if method == "POST" and parts == ["engine", "stop"]:
            self.ecu.stop_engine()
            return 200, self.state()
        if method == "POST" and parts == ["engine", "start"]:
            self.ecu.start_engine()
            return 200, self.state()
        return 404, {"error": f"no route {method} {u.path}"}


def bluetooth_setup_script(name: str) -> list[str]:
    """bluetoothctl commands that make this machine look like the adapter to the Pi (H2): advertised under
    the iCar2's name, pairable and discoverable without a timeout, and a NoInputNoOutput agent so the
    Pi's automatic pairing needs nobody at the laptop."""
    if not re.fullmatch(r"[\w .-]{1,32}", name):
        raise SystemExit(f"--bt-name: 1-32 letters, digits, space, dot, dash or underscore: {name!r}")
    return ["power on", f"system-alias {name}", "pairable on", "discoverable-timeout 0", "discoverable on",
            "agent NoInputNoOutput", "default-agent"]


def start_bluetooth_agent(name: str) -> subprocess.Popen:
    """Run bluetoothctl with the setup script; it must keep running, since the agent lives in it."""
    script = bluetooth_setup_script(name)
    try:
        # first a one-shot call: it waits for bluetoothd, so the script below is not sent into the void
        ready = subprocess.run(["bluetoothctl", "show"], capture_output=True, text=True, timeout=20)
    except FileNotFoundError as e:
        raise SystemExit("--bt-name needs bluetoothctl (package bluez)") from e
    except subprocess.TimeoutExpired as e:
        raise SystemExit("--bt-name: bluetoothctl did not answer (is bluetoothd running?)") from e
    if ready.returncode != 0 or "Controller" not in ready.stdout:
        raise SystemExit(f"--bt-name: no Bluetooth controller: {ready.stdout.strip() or ready.stderr.strip()}")
    p = subprocess.Popen(["bluetoothctl"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, text=True)
    p.stdin.write("\n".join(script) + "\n")
    p.stdin.flush()
    return p


def parse_latency(s: str) -> tuple[int, int]:
    if "-" in s:
        a, b = s.split("-", 1)
        return int(a), int(b)
    return int(s), int(s)


async def amain(args: argparse.Namespace) -> None:
    ecu = Ecu(seed=args.seed, faults=FaultSet(args.fault or []), speedup=args.speedup,
              has_maf=not args.no_maf, ambient_c=args.ambient)
    emu = Emulator(ecu, parse_latency(args.latency), seed=args.seed)
    servers = []
    if args.tcp is not None:
        servers.append(await emu.start_tcp(args.host, args.tcp))
        print(f"ELM327 emulator: tcp {args.host}:{args.tcp}", flush=True)
    if args.pty:
        path = await emu.start_pty(args.pty_link)
        print(f"ELM327 emulator: pty {path}" + (f" (link {args.pty_link})" if args.pty_link else ""), flush=True)
    agent = None
    if args.bt_name and args.rfcomm is None:
        raise SystemExit("--bt-name only makes sense with --rfcomm")
    if args.rfcomm is not None:
        servers.append(await emu.start_rfcomm(args.rfcomm))
        print(f"ELM327 emulator: rfcomm channel {args.rfcomm}", flush=True)
        if args.bt_name:
            agent = start_bluetooth_agent(args.bt_name)
            print(f"ELM327 emulator: bluetooth name {args.bt_name!r}, discoverable, pairing agent on", flush=True)
    if args.control_port is not None:
        servers.append(await emu.start_control(args.host, args.control_port))
        print(f"ELM327 emulator: control http://{args.host}:{args.control_port}", flush=True)
    if not servers and not args.pty:
        raise SystemExit("choose at least one of --tcp, --pty, --rfcomm")
    try:
        await asyncio.Event().wait()
    finally:
        if agent is not None:
            agent.terminate()


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python3 -m sim.elm327.emulator", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tcp", type=int, metavar="PORT", help="listen on TCP (Wi-Fi ELM style, usually 35000)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--pty", action="store_true", help="serve on a pseudo-terminal")
    ap.add_argument("--pty-link", help="symlink to create for the PTY slave")
    ap.add_argument("--rfcomm", type=int, nargs="?", const=1, metavar="CHANNEL", help="Bluetooth SPP server")
    ap.add_argument("--bt-name", metavar="NAME", help="with --rfcomm: advertise as NAME (e.g. OBDII, V-LINK, iCar2), "
                    "discoverable, with a pairing agent (needs bluetoothctl)")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--speedup", type=float, default=1.0)
    ap.add_argument("--fault", action="append", help="activate a fault at start (repeatable)")
    ap.add_argument("--control-port", type=int)
    ap.add_argument("--latency", default="60-120", help="K-line response time in ms, e.g. 60-120 or 0")
    ap.add_argument("--no-maf", action="store_true", help="ECU without PID 10 (MAP-only, speed-density)")
    ap.add_argument("--ambient", type=float, help="ambient temperature °C (default: from seed)")
    args = ap.parse_args(argv)
    try:
        asyncio.run(amain(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
