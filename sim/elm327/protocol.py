"""Shared ELM327 / OBD-II protocol: PID encode/decode, DTCs, response formatting and parsing.

Single source of truth for both sides:
  * the ELM327 emulator encodes values with it (``encode_pid``, ``format_response``)
  * the node decodes adapter replies with it (``parse_response``, ``decode_pid``)
The node installs this file as ``mtf_elm.protocol`` (node/mtf_elm/protocol.py is a symlink to it).
Standard library only.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable

# ------------------------------------------------------------------ PID table


@dataclass(frozen=True)
class Pid:
    pid: int
    field: str  # Sample field name in docs/contract/sample.schema.json ("" for bitmaps)
    nbytes: int
    decode: Callable[[bytes], float | int]
    encode: Callable[[float], bytes]
    lo: float
    hi: float


def _u8(v: float) -> bytes:
    return bytes([max(0, min(255, int(round(v))))])


def _u16(v: float) -> bytes:
    n = max(0, min(0xFFFF, int(round(v))))
    return bytes([n >> 8, n & 0xFF])


def _pct255(b: bytes) -> float:
    return round(b[0] * 100 / 255, 1)


def _trim(b: bytes) -> float:
    return round((b[0] - 128) * 100 / 128, 1)


PIDS: dict[int, Pid] = {p.pid: p for p in [
    Pid(0x04, "load_pct", 1, _pct255, lambda v: _u8(v * 255 / 100), 0, 100),
    Pid(0x05, "coolant_c", 1, lambda b: b[0] - 40, lambda v: _u8(v + 40), -40, 215),
    Pid(0x06, "stft_pct", 1, _trim, lambda v: _u8(v * 128 / 100 + 128), -100, 99.22),
    Pid(0x07, "ltft_pct", 1, _trim, lambda v: _u8(v * 128 / 100 + 128), -100, 99.22),
    Pid(0x0B, "map_kpa", 1, lambda b: b[0], _u8, 0, 255),
    Pid(0x0C, "rpm", 2, lambda b: (b[0] * 256 + b[1]) / 4, lambda v: _u16(v * 4), 0, 16383.75),
    Pid(0x0D, "kph", 1, lambda b: b[0], _u8, 0, 255),
    Pid(0x0F, "iat_c", 1, lambda b: b[0] - 40, lambda v: _u8(v + 40), -40, 215),
    Pid(0x10, "maf_gs", 2, lambda b: round((b[0] * 256 + b[1]) / 100, 2), lambda v: _u16(v * 100), 0, 655.35),
    Pid(0x11, "throttle_pct", 1, _pct255, lambda v: _u8(v * 255 / 100), 0, 100),
    Pid(0x1F, "engine_run_s", 2, lambda b: b[0] * 256 + b[1], _u16, 0, 65535),
]}

FIELD_TO_PID = {p.field: p.pid for p in PIDS.values()}

# Bitmap PIDs: 00 → 01..20, 20 → 21..40, 40 → 41..60
BITMAP_PIDS = (0x00, 0x20, 0x40)
MONITOR_STATUS_PID = 0x01

# Default polling split: fast every cycle, slow every Nth cycle. The node's [sampler]
# fast_pids/slow_pids default to these (node/mtf_node/config.py); a config file may override them.
FAST_PIDS = (0x0C, 0x0D, 0x11)
SLOW_PIDS = (0x04, 0x05, 0x06, 0x07, 0x0B, 0x0F, 0x10, 0x1F)


def encode_pid(pid: int, value: float) -> bytes:
    """Physical value → data bytes (A, B…) as the ECU would send them."""
    return PIDS[pid].encode(value)


def decode_pid(pid: int, data: bytes) -> float | int:
    """Data bytes (A, B…) → physical value. Raises ValueError on a short payload."""
    p = PIDS[pid]
    if len(data) < p.nbytes:
        raise ValueError(f"PID {pid:02X} needs {p.nbytes} bytes, got {len(data)}")
    return p.decode(data[: p.nbytes])


def encode_supported(base: int, supported: set[int]) -> bytes:
    """Bitmap for PID ``base`` (00/20/40): bit 31 = base+1 … bit 0 = base+32."""
    n = 0
    for pid in supported:
        if base < pid <= base + 32:
            n |= 1 << (32 - (pid - base))
    return n.to_bytes(4, "big")


def decode_supported(base: int, data: bytes) -> set[int]:
    if len(data) < 4:
        raise ValueError("supported-PID bitmap needs 4 bytes")
    n = int.from_bytes(data[:4], "big")
    return {base + i for i in range(1, 33) if n & (1 << (32 - i))}


def encode_monitor_status(mil: bool, dtc_count: int) -> bytes:
    return bytes([(0x80 if mil else 0) | min(dtc_count, 0x7F), 0x07, 0x65, 0x00])


def decode_monitor_status(data: bytes) -> tuple[bool, int]:
    return bool(data[0] & 0x80), data[0] & 0x7F


# ------------------------------------------------------------------ DTCs

_DTC_LETTERS = "PCBU"
_DTC_RE = re.compile(r"^[PCBU][0-3][0-9A-F]{3}$")


def encode_dtc(code: str) -> bytes:
    code = code.upper()
    if not _DTC_RE.match(code):
        raise ValueError(f"bad DTC {code!r}")
    first = (_DTC_LETTERS.index(code[0]) << 6) | (int(code[1]) << 4) | int(code[2], 16)
    return bytes([first, int(code[3:5], 16)])


def decode_dtc(two: bytes) -> str | None:
    """Two bytes → 'P0171'; 00 00 is padding and returns None."""
    if two[0] == 0 and two[1] == 0:
        return None
    return f"{_DTC_LETTERS[two[0] >> 6]}{(two[0] >> 4) & 3}{two[0] & 0xF:X}{two[1]:02X}"


def encode_mode03(codes: list[str]) -> list[bytes]:
    """ISO 9141-2 Mode 03 reply: one ``43`` frame per 3 DTCs, padded with 00 00."""
    frames = []
    chunks = [codes[i:i + 3] for i in range(0, len(codes), 3)] or [[]]
    for chunk in chunks:
        body = b"".join(encode_dtc(c) for c in chunk)
        frames.append(b"\x43" + body + b"\x00" * (6 - len(body)))
    return frames


def decode_mode03(frames: list[bytes]) -> list[str]:
    """``43`` frames → DTC strings, for K-line and CAN alike.

    K-line (ISO 9141-2 / KWP2000) sends ``43`` + 3 DTCs (6 bytes, padded with 00 00) per frame.
    CAN (ISO 15765-4) sends one message per ECU: ``43`` + a DTC count byte + 2 bytes per DTC,
    so its body after ``43`` always has an odd length, while a K-line body is always 6 bytes.
    """
    codes: list[str] = []
    for f in frames:
        if not f or f[0] != 0x43:
            continue
        body = f[1:]
        if len(body) % 2:  # CAN: count byte first
            count, body = body[0], body[1:]
            body = body[: 2 * count]
        for i in range(0, len(body) - 1, 2):
            c = decode_dtc(body[i:i + 2])
            if c and c not in codes:
                codes.append(c)
    return codes


# ------------------------------------------------------------------ framing

ISO9141_HEADER = bytes([0x48, 0x6B, 0x10])  # priority, target (tester), source (ECU #1)


def checksum(data: bytes) -> int:
    return sum(data) & 0xFF


def format_frame(payload: bytes, *, spaces: bool = True, headers: bool = False) -> str:
    """Payload (e.g. 41 0C 1A F8) → one text line as the ELM prints it, without line ending."""
    data = payload
    if headers:
        data = ISO9141_HEADER + payload
        data = data + bytes([checksum(data)])
    sep = " " if spaces else ""
    return sep.join(f"{b:02X}" for b in data)


# ------------------------------------------------------------------ parsing replies


class ElmError(Exception):
    """Adapter-level error text instead of data."""


class NoData(ElmError):
    pass


class Unknown(ElmError):
    """'?': the adapter did not understand the command."""


class Stopped(ElmError):
    pass


class BusError(ElmError):
    """UNABLE TO CONNECT, BUS INIT: ...ERROR, BUS ERROR, CAN ERROR, BUFFER FULL…"""


_ERRORS: list[tuple[str, type[ElmError]]] = [
    ("NO DATA", NoData),
    ("STOPPED", Stopped),
    ("UNABLE TO CONNECT", BusError),
    ("BUS INIT", BusError),
    ("BUS ERROR", BusError),
    ("BUS BUSY", BusError),
    ("CAN ERROR", BusError),
    ("BUFFER FULL", BusError),
    ("DATA ERROR", BusError),
    ("FB ERROR", BusError),
    ("LV RESET", BusError),
    ("ACT ALERT", BusError),
]

_HEX_LINE = re.compile(r"^[0-9A-F]+$")


def clean_lines(raw: str, echo: str | None = None) -> list[str]:
    """Split a reply into meaningful lines: drop the prompt, blank lines, echo and SEARCHING."""
    text = raw.replace(">", "").replace("\n", "\r")
    out = []
    for line in text.split("\r"):
        line = line.strip()
        if not line:
            continue
        if line.upper().startswith("SEARCHING"):
            continue
        if echo is not None and line.replace(" ", "").upper() == echo.replace(" ", "").upper():
            continue
        out.append(line)
    return out


def check_errors(lines: list[str]) -> None:
    for line in lines:
        up = line.upper()
        if up == "?":
            raise Unknown(line)
        for marker, exc in _ERRORS:
            if marker in up:
                raise exc(line)


_CAN_LEN_LINE = re.compile(r"^[0-9A-F]{3}$")
_CAN_SEQ_LINE = re.compile(r"^([0-9A-F]):\s*(.*)$")


def _hex_bytes(line: str) -> bytes:
    compact = line.replace(" ", "").upper()
    if not _HEX_LINE.match(compact) or len(compact) % 2:
        raise ValueError(f"garbled reply line {line!r}")
    return bytes.fromhex(compact)


def parse_frames(raw: str, *, headers: bool = False, echo: str | None = None) -> list[bytes]:
    """Reply text → list of payloads (header and checksum stripped when ``headers``).

    CAN multi-frame replies (headers off) come as a 3-digit byte count followed by numbered
    lines (``00E`` / ``0: 43 05 …`` / ``1: …``); they are joined back into one payload.

    Raises an ElmError subclass for adapter error text; ValueError for garbage
    (non-hex characters, odd digit count, bad checksum, a truncated multi-frame reply).
    """
    lines = clean_lines(raw, echo)
    check_errors(lines)
    frames = []
    i = 0
    while i < len(lines):
        line = lines[i]
        compact = line.replace(" ", "").upper()
        if not headers and _CAN_LEN_LINE.match(compact):
            total = int(compact, 16)
            data = b""
            i += 1
            while i < len(lines) and (m := _CAN_SEQ_LINE.match(lines[i].strip().upper())):
                data += _hex_bytes(m.group(2))
                i += 1
            if total == 0 or len(data) < total:
                raise ValueError(f"truncated multi-frame reply {raw!r}")
            frames.append(data[:total])
            continue
        data = _hex_bytes(line)
        if headers:
            if len(data) < 5:
                raise ValueError(f"frame too short for header+checksum: {line!r}")
            if checksum(data[:-1]) != data[-1]:
                raise ValueError(f"bad checksum in {line!r}")
            data = data[3:-1]
        frames.append(data)
        i += 1
    if not frames:
        raise NoData("empty reply")
    return frames


def parse_responses(raw: str, mode: int, pid: int | None = None, *, headers: bool = False,
                    echo: str | None = None) -> list[bytes]:
    """Data bytes after ``4x PP`` of every matching frame: one per answering ECU on CAN."""
    want = bytes([mode + 0x40]) + (bytes([pid]) if pid is not None else b"")
    out = [f[len(want):] for f in parse_frames(raw, headers=headers, echo=echo) if f.startswith(want)]
    if not out:
        raise ValueError(f"no frame for mode {mode:02X} pid {pid} in {raw!r}")
    return out


def parse_response(raw: str, mode: int, pid: int | None = None, *, headers: bool = False,
                   echo: str | None = None) -> bytes:
    """Return the data bytes after the ``4x PP`` service/PID bytes of the first matching frame."""
    return parse_responses(raw, mode, pid, headers=headers, echo=echo)[0]


_VOLT_RE = re.compile(r"(\d{1,2}(?:\.\d{1,2})?)\s*V", re.I)


def parse_voltage(raw: str) -> float:
    lines = clean_lines(raw)
    check_errors(lines)
    for line in lines:
        m = _VOLT_RE.search(line)
        if m:
            return float(m.group(1))
    raise ValueError(f"no voltage in {raw!r}")


def command(mode: int, pid: int | None = None) -> str:
    return f"{mode:02X}" + (f"{pid:02X}" if pid is not None else "")
