"""Elm327Client: our own ELM327 driver on top of the shared protocol module (no python-OBD).

Init: ATZ, ATE0, ATL0, ATS0, ATH0, ATSP<p>, ATAT1, 0100. Then reads the supported-PID bitmaps
(0100/0120/0140) and polls only those. A PID that answers NO DATA 5 times in a row is disabled.
Mode 04 (clear DTCs) is refused unless allow_clear_dtc is set.
"""
from __future__ import annotations

import asyncio
import logging

from mtf_elm import protocol as P

from .transports import ObdTransport

log = logging.getLogger("mtf.elm")

INIT = ["ATZ", "ATE0", "ATL0", "ATS0", "ATH0"]


class ElmTimeout(P.ElmError):
    """No prompt from the adapter within the timeout."""


class ClearDtcRefused(PermissionError):
    pass


class Elm327Client:
    def __init__(self, transport: ObdTransport, timeout: float = 2.0, protocol: str = "0",
                 allow_clear_dtc: bool = False, disable_after: int = 5):
        self.t = transport
        self.timeout = timeout
        self.protocol = protocol
        self.allow_clear_dtc = allow_clear_dtc
        self.disable_after = disable_after
        self.supported: set[int] = set()
        self.disabled: set[int] = set()
        self.no_data: dict[int, int] = {}
        self.adapter = ""
        self.connected = False
        self.lock = asyncio.Lock()

    # ------------------------------------------------------------ low level

    async def command(self, cmd: str, timeout: float | None = None) -> str:
        """Send one command, return the reply text up to the '>' prompt."""
        async with self.lock:
            try:
                await self.t.write(cmd.encode("ascii") + b"\r")
                raw = await self.t.read_until(b">", timeout or self.timeout)
            except (TimeoutError, asyncio.TimeoutError) as e:
                await self._resync()
                raise ElmTimeout(f"{cmd}: no prompt within {timeout or self.timeout}s") from e
            except (ConnectionError, OSError):
                self.connected = False
                raise
        return raw.decode("ascii", errors="replace")

    async def _resync(self) -> None:
        """After a timeout the late reply may still arrive: wait briefly and drop it."""
        try:
            await self.t.read_until(b">", 1.5)
        except (TimeoutError, asyncio.TimeoutError):
            pass
        except (ConnectionError, OSError):
            self.connected = False

    # ------------------------------------------------------------ session

    async def connect(self) -> None:
        await self.t.open()
        try:
            raw = await self.command("ATZ", timeout=max(self.timeout, 3.0))
            self.adapter = next((ln for ln in P.clean_lines(raw, "ATZ") if "ELM" in ln.upper()), "")
            for cmd in INIT[1:] + [f"ATSP{self.protocol}", "ATAT1"]:
                reply = P.clean_lines(await self.command(cmd), cmd)
                if reply and reply[-1] == "?":
                    raise P.Unknown(f"adapter rejected {cmd}")
            # First OBD request triggers the bus init (5-baud on K-line: slow).
            self.supported = await self._read_supported()
            self.connected = True
            log.info("connected", extra={"adapter": self.adapter, "transport": self.t.describe(),
                                         "supported": sorted(f"{p:02X}" for p in self.supported)})
        except BaseException:
            await self.close()
            raise

    async def _read_supported(self) -> set[int]:
        supported: set[int] = set()
        for base in P.BITMAP_PIDS:
            if base != 0x00 and base not in supported:
                break
            raw = await self.command(P.command(1, base), timeout=max(self.timeout, 8.0) if base == 0 else None)
            # On CAN every ECU answers (engine, gearbox…): take the union, so a gearbox ECU
            # that answers first cannot hide the engine's PIDs.
            for data in P.parse_responses(raw, 1, base):
                supported |= P.decode_supported(base, data)
        return supported

    async def close(self) -> None:
        self.connected = False
        await self.t.close()

    # ------------------------------------------------------------ queries

    def pollable(self, pids: list[int]) -> list[int]:
        return [p for p in pids if p in self.supported and p not in self.disabled and p in P.PIDS]

    async def query(self, pid: int) -> float | int | None:
        """Mode 01 value, or None for NO DATA (counted; disables the PID after N in a row).

        Raises BusError (ignition off / no ECU), ElmTimeout, ValueError (garbled), ConnectionError.
        """
        raw = await self.command(P.command(1, pid))
        try:
            data = P.parse_response(raw, 1, pid)
        except P.NoData:
            n = self.no_data.get(pid, 0) + 1
            self.no_data[pid] = n
            if n >= self.disable_after and pid not in self.disabled:
                self.disabled.add(pid)
                log.warning("PID disabled after repeated NO DATA", extra={"pid": f"{pid:02X}", "count": n})
            return None
        self.no_data[pid] = 0
        return P.decode_pid(pid, data)

    async def voltage(self) -> float:
        return P.parse_voltage(await self.command("ATRV"))

    async def dtcs(self) -> list[str]:
        raw = await self.command("03", timeout=max(self.timeout, 5.0))
        try:
            return P.decode_mode03(P.parse_frames(raw))
        except P.NoData:
            return []

    async def clear_dtcs(self) -> None:
        """Mode 04: clears stored DTCs and turns the MIL off. Off unless explicitly enabled."""
        if not self.allow_clear_dtc:
            raise ClearDtcRefused("Mode 04 is disabled (obd.allow_clear_dtc = false)")
        P.parse_frames(await self.command("04", timeout=max(self.timeout, 5.0)))
