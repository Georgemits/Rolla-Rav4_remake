"""mtf-node command line.

    mtf-node run    [--config PATH]          the service (systemd runs this)
    mtf-node status [--config PATH] [--json] health: Bluetooth, last sample, buffer, last upload, clock
    mtf-node pair   [--config PATH]          scan + pair the adapter now (forgets the remembered MAC)
    mtf-node check-config [--config PATH]
    mtf-node version
Exit code of `status`: 0 healthy, 1 degraded (see the reasons), 2 not running / no status.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

from . import __version__
from .config import DEFAULT_PATH, ConfigError, load


def _ago(ms: int | None, now_ms: int) -> str:
    if not ms:
        return "never"
    s = max(0, (now_ms - ms) // 1000)
    return f"{s} s ago" if s < 120 else f"{s // 60} min ago" if s < 7200 else f"{s // 3600} h ago"


def assess(st: dict, now_ms: int) -> list[str]:
    """Reasons the node is not healthy (empty list = OK)."""
    problems = []
    if now_ms - st.get("updated_ms", 0) > 15_000:
        problems.append("status file is stale: is mtf-node running? (systemctl status mtf-node)")
    link = st["obd"]["link"]
    if link != "connected":
        hint = {"no-ecu": "adapter OK but the ECU does not answer: ignition on?",
                "pairing": "adapter not paired yet: adapter plugged in, ignition on?",
                "reconnecting": "lost the adapter, reconnecting"}.get(link, "")
        problems.append(f"OBD link is {link}" + (f": {hint}" if hint else ""))
    last = st["sampling"]["last_sample_ts"]
    if link == "connected" and (not last or now_ms - last > 30_000) and st["clock"]["synced"]:
        problems.append("no sample in the last 30 s")
    if st["uplink"]["last_error"]:
        problems.append(f"upload failing: {st['uplink']['last_error'][:160]}")
    if not st["clock"]["synced"]:
        problems.append("clock not synced yet (samples are kept and re-timed once it is)")
    if st["buffer"]["dropped"]:
        problems.append(f"{st['buffer']['dropped']} samples dropped because the buffer was full")
    return problems


def render(st: dict, now_ms: int) -> str:
    o, s, b, u, c = st["obd"], st["sampling"], st["buffer"], st["uplink"], st["clock"]
    v = s.get("last_values") or {}
    lines = [
        f"mtf-node {st['version']}  (up {st['uptime_s'] // 60} min)",
        f"OBD       : {o['link']}  mode={o['mode']}  adapter={o['adapter'] or '-'}  mac={o['mac'] or '-'}",
        f"            supported={','.join(o['supported']) or '-'}  disabled={','.join(o['disabled']) or '-'}",
        f"Sampling  : {s['samples']} samples, last {_ago(s['last_sample_ts'], now_ms) if c['synced'] else 'n/a (clock)'}"
        + (f"  rpm={v.get('rpm')} kph={v.get('kph')} coolant={v.get('coolant_c')}°C" if v else ""),
        f"DTC       : {', '.join(s['dtc']) if s['dtc'] else ('none' if s['dtc'] == [] else 'not read yet')}",
        f"Buffer    : {b['depth']} rows waiting, {b['waiting_for_clock']} waiting for the clock, {b['dropped']} dropped",
        f"Upload    : last OK {_ago(u['last_ok_ms'], now_ms)} via {u['endpoint'] or '-'}; "
        f"accepted {u['accepted']}, duplicates {u['duplicates']}, quarantined {u['quarantined']}",
        f"Clock     : {'synced' if c['synced'] else 'NOT synced'}  boot={c['boot_id'][:8]}",
    ]
    return "\n".join(lines)


def cmd_status(args) -> int:
    try:
        path = Path(load(args.config).node.status_file)
    except (OSError, ConfigError):
        path = Path(args.status_file or "/run/mtf-node/status.json")
    if args.status_file:
        path = Path(args.status_file)
    try:
        st = json.loads(path.read_text())
    except (OSError, ValueError):
        print(f"no status at {path}: mtf-node is not running (journalctl -u mtf-node -e)")
        return 2
    now = int(time.time() * 1000)
    problems = assess(st, now)
    if args.json:
        print(json.dumps({**st, "problems": problems}, indent=1))
    else:
        print(render(st, now))
        print("State     : " + ("OK" if not problems else "ATTENTION"))
        for p in problems:
            print(f"  - {p}")
    if now - st.get("updated_ms", 0) > 15_000 or st.get("stopped"):
        return 2
    return 0 if not problems else 1


def cmd_pair(args) -> int:
    from . import pairing
    cfg = load(args.config)
    state = pairing.load_state(cfg.state_path)
    state.pop("obd_mac", None)
    pairing.save_state(cfg.state_path, state)
    mac = asyncio.run(pairing.ensure_paired("", cfg.obd.name_hints, cfg.obd.pin, cfg.state_path))
    print(f"paired: {mac}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="mtf-node", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("run", "status", "pair", "check-config"):
        p = sub.add_parser(name)
        p.add_argument("--config", default=str(DEFAULT_PATH))
        if name == "status":
            p.add_argument("--json", action="store_true")
            p.add_argument("--status-file")
    sub.add_parser("version")
    args = ap.parse_args(argv)
    if args.cmd == "version":
        print(__version__)
        return 0
    if args.cmd == "status":
        return cmd_status(args)
    try:
        cfg = load(args.config)
    except (OSError, ConfigError) as e:
        print(f"config error ({args.config}): {e}", file=sys.stderr)
        return 3
    if args.cmd == "check-config":
        print("config OK")
        return 0
    if args.cmd == "pair":
        return cmd_pair(args)
    from .service import main as run
    run(cfg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
