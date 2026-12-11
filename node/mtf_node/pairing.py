"""Auto-pairing: on first start with no MAC, scan for the adapter by name, pair with its
PIN and trust it via bluetoothctl (BlueZ), and remember the MAC. Afterwards only that MAC is used.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from pathlib import Path

log = logging.getLogger("mtf.pairing")
MAC_RE = re.compile(r"Device ((?:[0-9A-F]{2}:){5}[0-9A-F]{2}) (.+)$", re.I)


class PairingError(RuntimeError):
    pass


async def _run(*args: str, timeout: float = 60) -> str:
    p = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        out, _ = await asyncio.wait_for(p.communicate(), timeout)
    except asyncio.TimeoutError:
        p.kill()
        raise
    return out.decode(errors="replace")


def pick(devices_output: str, hints: list[str]) -> tuple[str, str] | None:
    """First device whose name contains a hint (hints in priority order, case-insensitive)."""
    devs = []
    for line in devices_output.splitlines():
        m = MAC_RE.search(line.strip())
        if m:
            devs.append((m.group(1).upper(), m.group(2).strip()))
    for hint in hints:
        for mac, name in devs:
            if hint.lower() in name.lower():
                return mac, name
    return None


async def scan(hints: list[str], seconds: int = 20, btctl: str = "bluetoothctl") -> tuple[str, str]:
    await _run(btctl, "power", "on", timeout=15)
    await _run(btctl, "--timeout", str(seconds), "scan", "on", timeout=seconds + 15)
    found = pick(await _run(btctl, "devices", timeout=15), hints)
    if found is None:
        raise PairingError(f"no Bluetooth device named like {hints} found (adapter powered? ignition on?)")
    return found


async def pair(mac: str, pin: str, btctl: str = "bluetoothctl", timeout: float = 60) -> None:
    """Interactive pairing: answers the PIN prompt, then trusts the device."""
    p = await asyncio.create_subprocess_exec(btctl, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                             stderr=asyncio.subprocess.STDOUT)

    async def send(line: str):
        p.stdin.write((line + "\n").encode())
        await p.stdin.drain()

    try:
        await send("agent KeyboardOnly")
        await send("default-agent")
        await send(f"pair {mac}")
        buf = ""
        result = None
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while result is None:
            chunk = await asyncio.wait_for(p.stdout.read(256), max(0.1, end - loop.time()))
            if not chunk:
                break
            buf += chunk.decode(errors="replace")
            if re.search(r"(Enter PIN code|Request PIN code|PIN code:)", buf, re.I):
                buf = re.sub(r"(Enter PIN code|Request PIN code|PIN code:)", "", buf, flags=re.I)
                await send(pin)
            if re.search(r"Pairing successful|AlreadyExists|Paired: yes", buf):
                result = True
            elif m := re.search(r"Failed to pair: (\S+)", buf):
                result = m.group(1)
        if result is not True:
            raise PairingError(f"pairing with {mac} failed: {result or 'no answer'}")
        await send(f"trust {mac}")
        await send("quit")
        await asyncio.wait_for(p.wait(), 15)
    finally:
        if p.returncode is None:
            p.kill()
            await p.wait()


def load_state(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2))
    tmp.replace(path)  # atomic


async def ensure_paired(cfg_mac: str, hints: list[str], pin: str, state_path: Path,
                        btctl: str = "bluetoothctl", scan_s: int = 20) -> str:
    """MAC from config, else the remembered one, else scan + pair + remember."""
    if cfg_mac:
        return cfg_mac.upper()
    state = load_state(state_path)
    if state.get("obd_mac"):
        return state["obd_mac"]
    mac, name = await scan(hints, scan_s, btctl)
    log.info("adapter found, pairing", extra={"mac": mac, "name": name})
    await pair(mac, pin, btctl)
    state.update(obd_mac=mac, obd_name=name)
    save_state(state_path, state)
    log.info("adapter paired and remembered", extra={"mac": mac})
    return mac
