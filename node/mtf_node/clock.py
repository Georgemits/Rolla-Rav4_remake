"""Clock: wall time when it can be trusted, monotonic time + boot_id otherwise.

The Pi 4 has no RTC, so after power-on the system clock is wrong until chrony syncs over the
network (fake-hwclock restores roughly the last shutdown time). Samples taken before that are
stamped with the monotonic clock and flagged unsynced; once the clock is synced the offset
(wall − monotonic) is captured and the buffer rebases those rows: ts = mono + offset.
Monotonic time restarts at every boot, so rebasing only applies within the same boot_id.
"""
from __future__ import annotations

import logging
import subprocess
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

log = logging.getLogger("mtf.clock")

MIN_VALID_WALL_MS = 1_704_067_200_000  # 2024-01-01: anything earlier is certainly not synced


def boot_id() -> str:
    p = Path("/proc/sys/kernel/random/boot_id")
    try:
        return p.read_text().strip()
    except OSError:
        return str(uuid.uuid4())


def _run(args: list[str]) -> str:
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


class SyncProbe:
    """Is the system clock right?  Sources (config clock.sync_probe):
    auto    timedatectl NTPSynchronized=yes, or chronyc leap status Normal, or a valid RTC
    always  trust the clock (development machines)
    file:P  P contains "yes"/"no" (tests: S4 flips it)
    """

    def __init__(self, spec: str = "auto", trust_rtc: bool = True, run: Callable[[list[str]], str] = _run,
                 rtc_dir: str = "/sys/class/rtc/rtc0"):
        self.spec, self.trust_rtc, self.run, self.rtc_dir = spec, trust_rtc, run, Path(rtc_dir)

    def __call__(self) -> bool:
        if self.spec == "always":
            return True
        if self.spec.startswith("file:"):
            try:
                return Path(self.spec[5:]).read_text().strip().lower() in ("yes", "1", "true", "synced")
            except OSError:
                return False
        if self.run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"]).strip() == "yes":
            return True
        if "Leap status     : Normal" in self.run(["chronyc", "tracking"]):
            return True
        return self.trust_rtc and self._rtc_valid()

    def _rtc_valid(self) -> bool:
        # Pi 5 RTC with a battery, or a DS3231: the kernel sets the clock from it at boot (hctosys).
        try:
            since = int((self.rtc_dir / "since_epoch").read_text())
            hctosys = (self.rtc_dir / "hctosys").read_text().strip() == "1"
        except (OSError, ValueError):
            return False
        return hctosys and since * 1000 >= MIN_VALID_WALL_MS


@dataclass
class Stamp:
    ts: int  # epoch ms: real if synced, else the (possibly wrong) wall clock as a placeholder
    mono_ms: int
    boot_id: str
    synced: bool


class Clock:
    def __init__(self, probe: Callable[[], bool], wall: Callable[[], float] = time.time,
                 mono: Callable[[], float] = time.monotonic, boot: str | None = None,
                 recheck_s: float = 5.0):
        self.probe, self.wall, self.mono = probe, wall, mono
        self.boot_id = boot or boot_id()
        self.recheck_s = recheck_s
        self.synced = False
        self.offset_ms: int | None = None  # wall − mono, captured when first synced
        self._last_check = float("-inf")
        self.on_sync: list[Callable[[str, int], None]] = []  # callbacks(boot_id, offset_ms)

    def check(self, force: bool = False) -> bool:
        now = self.mono()
        if not force and (self.synced or now - self._last_check < self.recheck_s):
            return self.synced
        self._last_check = now
        if self.probe() and self.wall() * 1000 >= MIN_VALID_WALL_MS:
            self.offset_ms = int(self.wall() * 1000) - int(self.mono() * 1000)
            self.synced = True
            log.info("clock synced", extra={"offset_ms": self.offset_ms, "boot_id": self.boot_id})
            for cb in self.on_sync:
                cb(self.boot_id, self.offset_ms)
        return self.synced

    def stamp(self) -> Stamp:
        self.check()
        mono_ms = int(self.mono() * 1000)
        if self.synced:
            # Once synced, keep using mono + offset: immune to later steps of the wall clock,
            # and consistent with the rows rebased with the same offset.
            return Stamp(mono_ms + self.offset_ms, mono_ms, self.boot_id, True)
        return Stamp(int(self.wall() * 1000), mono_ms, self.boot_id, False)

    def state(self) -> dict:
        return {"synced": self.synced, "boot_id": self.boot_id, "offset_ms": self.offset_ms}
