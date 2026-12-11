"""Minimal sd_notify (no dependency): READY=1, WATCHDOG=1, STATUS=… to $NOTIFY_SOCKET."""
from __future__ import annotations

import os
import socket


def notify(msg: str) -> bool:
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return False
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
        s.connect(addr)
        s.sendall(msg.encode())
    return True


def watchdog_interval_s() -> float | None:
    """Half of WatchdogSec when systemd asked for pings (WATCHDOG_USEC), else None."""
    usec = os.environ.get("WATCHDOG_USEC")
    if not usec or (os.environ.get("WATCHDOG_PID") and int(os.environ["WATCHDOG_PID"]) != os.getpid()):
        return None
    return int(usec) / 2_000_000
