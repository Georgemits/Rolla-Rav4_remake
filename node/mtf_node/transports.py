"""ObdTransport implementations. The core logic only sees this interface.

    open()                     connect
    write(data: bytes)         send
    read_until(b">", timeout)  read up to and including the delimiter (TimeoutError / ConnectionError)
    close()
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import socket
import termios
import tty
from abc import ABC, abstractmethod

log = logging.getLogger("mtf.transport")


class ObdTransport(ABC):
    name = "transport"

    @abstractmethod
    async def open(self) -> None: ...

    @abstractmethod
    async def write(self, data: bytes) -> None: ...

    @abstractmethod
    async def read_until(self, delim: bytes = b">", timeout: float = 2.0) -> bytes: ...

    @abstractmethod
    async def close(self) -> None: ...

    def describe(self) -> str:
        return self.name


class _StreamTransport(ObdTransport):
    """Shared code for transports that end up as an asyncio stream pair."""

    def __init__(self):
        self.reader: asyncio.StreamReader | None = None
        self.writer: asyncio.StreamWriter | None = None

    async def write(self, data: bytes) -> None:
        if self.writer is None:
            raise ConnectionError("not open")
        self.writer.write(data)
        await self.writer.drain()

    async def read_until(self, delim: bytes = b">", timeout: float = 2.0) -> bytes:
        if self.reader is None:
            raise ConnectionError("not open")
        try:
            return await asyncio.wait_for(self.reader.readuntil(delim), timeout)
        except asyncio.IncompleteReadError as e:
            raise ConnectionError("adapter closed the connection") from e

    async def close(self) -> None:
        if self.writer is not None:
            self.writer.close()
            try:
                await self.writer.wait_closed()
            except (OSError, ConnectionError):
                pass
        self.reader = self.writer = None


class TcpTransport(_StreamTransport):
    """ELM327 emulator and Wi-Fi ELM adapters (usually port 35000)."""

    def __init__(self, host: str, port: int, connect_timeout: float = 5.0):
        super().__init__()
        self.host, self.port, self.connect_timeout = host, port, connect_timeout
        self.name = f"tcp {host}:{port}"

    async def open(self) -> None:
        self.reader, self.writer = await asyncio.wait_for(
            asyncio.open_connection(self.host, self.port), self.connect_timeout)


def sdp_channel(mac: str, run=None) -> int | None:
    """RFCOMM channel of the Serial Port service from `sdptool browse` (fallback when channel 1 fails)."""
    import subprocess
    run = run or (lambda args: subprocess.run(args, capture_output=True, text=True, timeout=20).stdout)
    try:
        out = run(["sdptool", "browse", mac])
    except (OSError, subprocess.SubprocessError):
        return None
    for block in out.split("Service Name:")[1:]:
        if "Serial" in block.splitlines()[0] or "SPP" in block.splitlines()[0]:
            m = re.search(r"Channel:\s*(\d+)", block)
            if m:
                return int(m.group(1))
    m = re.search(r"Channel:\s*(\d+)", out)
    return int(m.group(1)) if m else None


class RfcommTransport(_StreamTransport):
    """Bluetooth Classic SPP via a native RFCOMM socket (no /dev/rfcomm)."""

    def __init__(self, mac: str, channel: int = 1, connect_timeout: float = 10.0, sdp=sdp_channel):
        super().__init__()
        self.mac, self.channel, self.connect_timeout, self.sdp = mac, channel, connect_timeout, sdp
        self.name = f"rfcomm {mac} ch{channel}"

    async def _connect(self, channel: int) -> socket.socket:
        s = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
        s.setblocking(False)
        try:
            await asyncio.wait_for(asyncio.get_running_loop().sock_connect(s, (self.mac, channel)),
                                   self.connect_timeout)
        except BaseException:
            s.close()
            raise
        return s

    async def open(self) -> None:
        try:
            s = await self._connect(self.channel)
        except (OSError, asyncio.TimeoutError) as first:
            ch = await asyncio.to_thread(self.sdp, self.mac)
            if ch is None or ch == self.channel:
                raise ConnectionError(f"RFCOMM connect to {self.mac} failed: {first}") from first
            log.info("RFCOMM channel %s failed, SDP says %s", self.channel, ch)
            s = await self._connect(ch)
            self.channel = ch
        self.reader, self.writer = await asyncio.open_connection(sock=s)


class SerialTransport(ObdTransport):
    """USB ELM cables and the emulator's PTY (a tty in raw mode)."""

    BAUD = {9600: termios.B9600, 38400: termios.B38400, 57600: termios.B57600, 115200: termios.B115200}

    def __init__(self, path: str, baudrate: int = 38400):
        self.path, self.baudrate = path, baudrate
        self.fd: int | None = None
        self._buf = bytearray()
        self._event = asyncio.Event()
        self._eof = False
        self.name = f"serial {path}"

    async def open(self) -> None:
        fd = os.open(self.path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            tty.setraw(fd)
            attrs = termios.tcgetattr(fd)
            speed = self.BAUD.get(self.baudrate, termios.B38400)
            attrs[4] = attrs[5] = speed
            termios.tcsetattr(fd, termios.TCSANOW, attrs)
            termios.tcflush(fd, termios.TCIOFLUSH)
        except termios.error:
            pass  # a PTY may refuse some settings; raw mode is what matters
        self.fd = fd
        self._buf.clear()
        self._eof = False
        asyncio.get_running_loop().add_reader(fd, self._on_readable)

    def _on_readable(self) -> None:
        try:
            data = os.read(self.fd, 1024)
        except BlockingIOError:
            return
        except OSError:
            data = b""
        if not data:
            self._eof = True
            asyncio.get_running_loop().remove_reader(self.fd)
        self._buf += data
        self._event.set()

    async def write(self, data: bytes) -> None:
        if self.fd is None:
            raise ConnectionError("not open")
        view = memoryview(data)
        while view:
            try:
                n = os.write(self.fd, view)
                view = view[n:]
            except BlockingIOError:
                await asyncio.sleep(0.001)
            except OSError as e:
                raise ConnectionError(str(e)) from e

    async def read_until(self, delim: bytes = b">", timeout: float = 2.0) -> bytes:
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while True:
            i = self._buf.find(delim)
            if i >= 0:
                out = bytes(self._buf[: i + len(delim)])
                del self._buf[: i + len(delim)]
                return out
            if self._eof:
                raise ConnectionError("serial port closed")
            left = end - loop.time()
            if left <= 0:
                raise TimeoutError(f"no {delim!r} within {timeout}s")
            self._event.clear()
            try:
                await asyncio.wait_for(self._event.wait(), left)
            except asyncio.TimeoutError:
                pass

    async def close(self) -> None:
        if self.fd is not None:
            try:
                asyncio.get_running_loop().remove_reader(self.fd)
            except (ValueError, RuntimeError):
                pass
            os.close(self.fd)
            self.fd = None


PtyTransport = SerialTransport  # same thing: the emulator's PTY is a tty


def from_config(obd, mac: str | None = None) -> ObdTransport:
    if obd.mode == "tcp":
        return TcpTransport(obd.tcp_host, obd.tcp_port)
    if obd.mode == "serial":
        return SerialTransport(obd.serial_port, obd.baudrate)
    if obd.mode == "bluetooth":
        if not mac:
            raise ValueError("bluetooth mode needs a MAC (pair first)")
        return RfcommTransport(mac, obd.channel)
    raise ValueError(f"no transport for mode {obd.mode}")
