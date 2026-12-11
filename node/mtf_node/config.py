"""Node configuration: /etc/mtf-node/config.toml (0600), written by firstboot.py.

Every key has a default here; config.example.toml documents them.
"""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path

from mtf_elm import protocol as P

DEFAULT_PATH = Path("/etc/mtf-node/config.toml")


@dataclass
class NodeCfg:
    device: str = "mikethefreak-pi"
    data_dir: str = "/data/mtf"  # buffer.db and state.json live here (the writable data partition)
    status_file: str = "/run/mtf-node/status.json"
    log_level: str = "INFO"


@dataclass
class ObdCfg:
    mode: str = "bluetooth"  # bluetooth | tcp | serial | synthetic
    mac: str = ""  # empty: auto-pair on first start (name_hints + pin), then remembered
    name_hints: list[str] = field(default_factory=lambda: ["OBDII", "V-LINK", "iCar2"])
    pin: str = "1234"
    channel: int = 1
    tcp_host: str = "127.0.0.1"
    tcp_port: int = 35000
    serial_port: str = "/dev/ttyUSB0"
    baudrate: int = 38400
    protocol: str = "0"  # ATSP value: 0 = automatic, 3 = ISO 9141-2 (the Corolla)
    timeout_s: float = 2.0
    allow_clear_dtc: bool = False  # Mode 04 is never sent unless this is true
    synthetic_seed: int = 1
    synthetic_faults: list[str] = field(default_factory=list)


@dataclass
class SamplerCfg:
    # defaults: the shared protocol table's split (one place to add a PID, docs/CUSTOMIZE.md §1)
    fast_pids: list[str] = field(default_factory=lambda: [f"{p:02X}" for p in P.FAST_PIDS])
    slow_pids: list[str] = field(default_factory=lambda: [f"{p:02X}" for p in P.SLOW_PIDS])
    slow_every: int = 5
    dtc_interval_s: float = 300.0
    min_cycle_s: float = 0.0  # pause between cycles (0: as fast as the K-line answers)
    disable_after_no_data: int = 5


@dataclass
class ServerCfg:
    endpoints: list[str] = field(default_factory=lambda: ["http://mike-server:8081/ingest"])
    token: str = ""
    timeout_s: float = 10.0


@dataclass
class UplinkCfg:
    live_interval_s: float = 3.0
    backlog_chunk: int = 500
    backoff_initial_s: float = 1.0
    backoff_max_s: float = 60.0


@dataclass
class BufferCfg:
    max_rows: int = 2_000_000  # ~25 days of 1 Hz driving; oldest dropped beyond this (counted)


@dataclass
class ClockCfg:
    # How to decide that the system clock is right: "auto" (timedatectl/chrony, then a valid RTC),
    # "always" (trust it, e.g. tests), or "file:<path>" (file contains yes/no; tests and S4).
    sync_probe: str = "auto"
    trust_rtc: bool = True


@dataclass
class GpsCfg:
    enabled: bool = False
    host: str = "127.0.0.1"
    port: int = 2947


@dataclass
class Config:
    node: NodeCfg = field(default_factory=NodeCfg)
    obd: ObdCfg = field(default_factory=ObdCfg)
    sampler: SamplerCfg = field(default_factory=SamplerCfg)
    server: ServerCfg = field(default_factory=ServerCfg)
    uplink: UplinkCfg = field(default_factory=UplinkCfg)
    buffer: BufferCfg = field(default_factory=BufferCfg)
    clock: ClockCfg = field(default_factory=ClockCfg)
    gps: GpsCfg = field(default_factory=GpsCfg)

    @property
    def buffer_path(self) -> Path:
        return Path(self.node.data_dir) / "buffer.db"

    @property
    def state_path(self) -> Path:
        return Path(self.node.data_dir) / "state.json"


class ConfigError(ValueError):
    pass


def _fill(obj, data: dict, where: str):
    names = {f.name: f for f in fields(obj)}
    for k, v in data.items():
        if k not in names:
            raise ConfigError(f"unknown key {where}{k}")
        cur = getattr(obj, k)
        if is_dataclass(cur):
            if not isinstance(v, dict):
                raise ConfigError(f"[{where}{k}] must be a table")
            _fill(cur, v, f"{where}{k}.")
        else:
            ok = (isinstance(v, bool) if isinstance(cur, bool)
                  else isinstance(v, (int, float)) and not isinstance(v, bool) if isinstance(cur, (int, float))
                  else isinstance(v, list) if isinstance(cur, list)
                  else isinstance(v, str))
            if not ok:
                raise ConfigError(f"{where}{k}: expected {type(cur).__name__}, got {type(v).__name__}")
            if isinstance(cur, float) and isinstance(v, int):
                v = float(v)
            setattr(obj, k, v)


def validate(c: Config) -> Config:
    if c.obd.mode not in ("bluetooth", "tcp", "serial", "synthetic"):
        raise ConfigError(f"obd.mode must be bluetooth|tcp|serial|synthetic, not {c.obd.mode!r}")
    for p in c.sampler.fast_pids + c.sampler.slow_pids:
        if len(p) != 2 or any(ch not in "0123456789abcdefABCDEF" for ch in p):
            raise ConfigError(f"bad PID {p!r} (two hex digits, e.g. \"0C\")")
    if c.sampler.slow_every < 1:
        raise ConfigError("sampler.slow_every must be >= 1")
    if not c.server.endpoints:
        raise ConfigError("server.endpoints is empty")
    if not c.server.token or c.server.token == "applied":
        raise ConfigError("server.token is missing (printed by server/scripts/create-device.sh)")
    if c.obd.mac and len(c.obd.mac.split(":")) != 6:
        raise ConfigError(f"obd.mac {c.obd.mac!r} is not a MAC address")
    if not (2.0 <= c.uplink.live_interval_s <= 5.0):
        raise ConfigError("uplink.live_interval_s must be 2–5 s")
    if not (1 <= c.uplink.backlog_chunk <= 500):
        raise ConfigError("uplink.backlog_chunk must be 1–500")
    return c


def load(path: str | Path = DEFAULT_PATH) -> Config:
    with open(path, "rb") as f:
        data = tomllib.load(f)
    c = Config()
    _fill(c, data, "")
    return validate(c)
