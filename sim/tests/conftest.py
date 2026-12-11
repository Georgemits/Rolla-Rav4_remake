import asyncio
import socket
import threading
import time

import pytest

from sim.elm327.emulator import Ecu, Emulator
from sim.elm327.faults import FaultSet


class EmulatorThread:
    """Runs a real Emulator (TCP + control HTTP on ephemeral ports) in a background event loop."""

    def __init__(self, faults=(), latency=(0, 0), speedup=1.0, has_maf=True, seed=1):
        self.ecu = Ecu(seed=seed, faults=FaultSet(faults), speedup=speedup, has_maf=has_maf)
        self.emu = Emulator(self.ecu, latency, seed=seed)
        self.loop = asyncio.new_event_loop()
        ready = threading.Event()

        def run():
            asyncio.set_event_loop(self.loop)
            self.tcp = self.loop.run_until_complete(self.emu.start_tcp("127.0.0.1", 0))
            self.ctl = self.loop.run_until_complete(self.emu.start_control("127.0.0.1", 0))
            ready.set()
            self.loop.run_forever()

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        assert ready.wait(5)
        self.port = self.tcp.sockets[0].getsockname()[1]
        self.ctl_port = self.ctl.sockets[0].getsockname()[1]

    def run(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(10)

    def stop(self):
        self.run(self.emu.close())
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)
        self.loop.close()


class ElmClient:
    """Minimal blocking test client over a real TCP socket."""

    def __init__(self, port, timeout=5):
        self.s = socket.create_connection(("127.0.0.1", port), timeout=timeout)

    def ask(self, cmd: str) -> str:
        self.s.sendall((cmd + "\r").encode())
        buf = b""
        while not buf.endswith(b">"):
            chunk = self.s.recv(1024)
            if not chunk:
                raise ConnectionError(f"closed after {buf!r}")
            buf += chunk
        return buf.decode()

    def close(self):
        self.s.close()


@pytest.fixture
def emulator_factory():
    made = []

    def make(**kw):
        e = EmulatorThread(**kw)
        made.append(e)
        return e

    yield make
    for e in made:
        e.stop()


@pytest.fixture
def emu(emulator_factory):
    return emulator_factory()


@pytest.fixture
def client(emu):
    c = ElmClient(emu.port)
    yield c
    c.close()


def wait_for(pred, timeout=5.0, interval=0.02):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(interval)
    return False
