#!/usr/bin/env python3
"""Quick car check from a laptop: is the adapter there, does the car answer, what does it support?

No Pi, no server, nothing written to the car (read-only: Mode 01, Mode 03, ATRV; never Mode 04).
Uses the node's own ELM327 driver, so a pass here means mtf-node will talk to this car too.

    python3 scripts/car_check.py                     # finds /dev/cu.*V-LINK* / *OBD* by itself (macOS)
    python3 scripts/car_check.py /dev/cu.V-LINK      # or name the serial port
    python3 scripts/car_check.py --protocol 3        # force ISO 9141-2 instead of automatic
    python3 scripts/car_check.py --seconds 30        # watch live values longer (default 15)
"""
from __future__ import annotations

import argparse
import asyncio
import glob
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "node"))

from mtf_elm import protocol as P  # noqa: E402
from mtf_node.elm import Elm327Client  # noqa: E402
from mtf_node.transports import SerialTransport  # noqa: E402

PATTERNS = ["/dev/cu.*V-LINK*", "/dev/cu.*OBD*", "/dev/cu.*iCar*", "/dev/rfcomm*", "/dev/ttyUSB*"]
LIVE = [(0x0C, "rpm", "rpm"), (0x0D, "speed", "km/h"), (0x05, "coolant", "°C"),
        (0x04, "load", "%"), (0x11, "throttle", "%")]


def find_port() -> str | None:
    for pat in PATTERNS:
        hits = sorted(glob.glob(pat))
        if hits:
            return hits[0]
    return None


async def main(args) -> int:
    port = args.port or find_port()
    if not port:
        print("No adapter port found. Pair V-LINK in Bluetooth settings (PIN 1234), then run")
        print("  ls /dev/cu.*   and pass the V-LINK one:  python3 scripts/car_check.py /dev/cu.<name>")
        return 2
    print(f"1. Adapter port : {port}")
    c = Elm327Client(SerialTransport(port, args.baud), timeout=args.timeout, protocol=args.protocol)
    try:
        await c.connect()
    except P.BusError as e:
        print(f"2. Adapter OK, but the car did not answer ({e}).")
        print("   Key at ON (or engine running)? Pin 7 present in the OBD port for the Corolla?")
        return 1
    except Exception as e:  # noqa: BLE001
        print(f"2. Could not talk to the adapter: {type(e).__name__}: {e}")
        print("   Is it plugged in with the key at ON, and not connected to a phone app?")
        return 1
    try:
        dp = P.clean_lines(await c.command("ATDP"), "ATDP")
        print(f"2. Adapter      : {c.adapter or '?'}   car protocol: {dp[-1] if dp else '?'}")
        print(f"3. Supported    : {', '.join(f'{p:02X}' for p in sorted(c.supported)) or 'nothing'}")
        try:
            print(f"   Battery      : {await c.voltage()} V")
        except Exception as e:  # noqa: BLE001
            print(f"   Battery      : ? ({e})")
        codes = await c.dtcs()
        print(f"4. Trouble codes: {', '.join(codes) if codes else 'none'}")
        print(f"5. Live values for {args.seconds} s (Ctrl-C to stop):")
        pids = [x for x in LIVE if x[0] in c.supported]
        end = time.monotonic() + args.seconds
        while time.monotonic() < end:
            parts = []
            for pid, name, unit in pids:
                try:
                    v = await c.query(pid)
                except Exception:  # noqa: BLE001
                    v = None
                parts.append(f"{name} {'-' if v is None else v} {unit}")
            print("   " + "  |  ".join(parts), flush=True)
        print("Done: this car works with Rolla.")
        return 0
    finally:
        await c.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("port", nargs="?", help="serial port of the adapter, e.g. /dev/cu.V-LINK")
    ap.add_argument("--protocol", default="0", help="ATSP value: 0 automatic (default), 3 ISO 9141-2, 6 CAN")
    ap.add_argument("--baud", type=int, default=38400)
    ap.add_argument("--timeout", type=float, default=3.0)
    ap.add_argument("--seconds", type=float, default=15)
    try:
        sys.exit(asyncio.run(main(ap.parse_args())))
    except KeyboardInterrupt:
        sys.exit(130)
