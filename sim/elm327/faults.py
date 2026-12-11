"""Fault injection for the driving model and the ELM327 emulator.

Two kinds:
  * vehicle faults change what the ECU reports (overheat, lean, weak-alternator, dtc)
  * link faults change how the adapter behaves (drop, slow, garbled, no-ecu)
Names use hyphens on the CLI and HTTP control endpoint; underscores are accepted too.
"""
from __future__ import annotations

from dataclasses import dataclass

VEHICLE_FAULTS = {
    "overheat": "coolant climbs to ~116 °C after warm-up (thermostat/fan failure)",
    "lean": "fuel trims +18 % (vacuum leak); also sets P0171",
    "weak-alternator": "battery voltage 12.9 V with the engine running",
    "dtc": "stored DTC P0171 (MIL on)",
}

LINK_FAULTS = {
    "drop": "adapter closes the connection on the next request (Bluetooth drop)",
    "slow": "responses take 1.0–1.5 s instead of 60–120 ms",
    "garbled": "about 1 in 4 responses is corrupted on the wire",
    "stopped": "the next OBD request answers STOPPED (adapter interrupted), one-shot",
    "no-ecu": "ignition off: OBD requests answer BUS INIT: ...ERROR / UNABLE TO CONNECT",
}

ALL_FAULTS = {**VEHICLE_FAULTS, **LINK_FAULTS}


def normalize(name: str) -> str:
    n = name.strip().lower().replace("_", "-")
    aliases = {"weak-alt": "weak-alternator", "p0171": "dtc", "dropped": "drop", "dropped-connection": "drop"}
    n = aliases.get(n, n)
    if n not in ALL_FAULTS:
        raise ValueError(f"unknown fault {name!r}; known: {', '.join(sorted(ALL_FAULTS))}")
    return n


@dataclass
class FaultSet:
    """Active faults. Mutable so the control endpoint can toggle them at runtime."""

    active: set[str]

    def __init__(self, names: list[str] | tuple[str, ...] | set[str] = ()):
        self.active = {normalize(n) for n in names}

    def on(self, name: str) -> None:
        self.active.add(normalize(name))

    def off(self, name: str) -> None:
        self.active.discard(normalize(name))

    def clear(self) -> None:
        self.active.clear()

    def __contains__(self, name: str) -> bool:
        return normalize(name) in self.active

    def dtcs(self) -> list[str]:
        """DTCs the ECU stores because of active vehicle faults."""
        return ["P0171"] if ("dtc" in self.active or "lean" in self.active) else []
