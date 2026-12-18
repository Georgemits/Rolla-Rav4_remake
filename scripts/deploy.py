#!/usr/bin/env python3
"""deploy.toml: every value a deployment needs, in one file (DECISIONS D-026).

  scripts/deploy.py check                                  validate deploy.toml
  scripts/deploy.py env --env-file F [--fresh] [--yes]     write [server] + [notify] into server/.env
  scripts/deploy.py card (--boot DIR | --out FILE) [--yes] new device token + the Pi's mikethefreak.toml

`env` changes only the keys it manages and keeps every other line (secrets, TS_BIND_IP, tuning). When
it would change a value that is already there, it lists the changes and asks first (unless --fresh,
for a .env just copied from the example, or --yes).
`card` checks everything with the Pi's own first-boot validation before it creates the device, so a
bad Wi-Fi password fails here and not in the car. It then removes the one-time Tailscale key from
deploy.toml: the key lives in one place only, and the next card needs a fresh one.

Env: MTF_DEPLOY_FILE (default <repo>/deploy.toml), MTF_ENV_FILE (for card: the server's .env),
MTF_ZONEINFO (default /usr/share/zoneinfo). Standard library only (Python 3.11+).
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULTS = {
    "server": {"name": "mike-server", "data_dir": "/srv/mikethefreak", "ui_port": 8080, "ingest_port": 8081,
               "ntfy_port": 8082, "grafana": False, "grafana_port": 3000, "https": False, "https_port": 8443,
               "https_host": ""},
    "notify": {"ntfy_topic": "corolla", "telegram_bot_token": "", "telegram_chat_id": ""},
    "car": {"hostname": "mikethefreak-pi", "timezone": "Europe/Athens", "tailscale_authkey": "",
            "obd_pin": "1234", "obd_mode": "bluetooth", "obd_mac": "", "ssh_key": "", "wifi": []},
}
NAME_HINTS = ["OBDII", "V-LINK", "iCar2"]
HOST_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")
TOPIC_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
# the example's own placeholders: a card written with them would never get online
# the examples' passwords (the Greek ones: older copies of deploy.example.toml)
PLACEHOLDER_PSK = {"hotspot-password", "home-password", "ο-κωδικός-του-hotspot", "ο-κωδικός-του-σπιτιού"}


class Invalid(ValueError):
    pass


def deploy_path() -> Path:
    return Path(os.environ.get("MTF_DEPLOY_FILE") or ROOT / "deploy.toml")


# ---------------------------------------------------------------------------- load + validate

@dataclass
class Deploy:
    server: dict
    notify: dict
    car: dict

    def env(self) -> dict[str, str]:
        """The server/.env keys this file manages, as .env strings."""
        s, n = self.server, self.notify
        return {
            "SERVER_HOST": s["name"], "DATA_DIR": s["data_dir"],
            "UI_PORT": str(s["ui_port"]), "INGEST_PORT": str(s["ingest_port"]), "NTFY_PORT": str(s["ntfy_port"]),
            "GRAFANA_PORT": str(s["grafana_port"]), "COMPOSE_PROFILES": "grafana" if s["grafana"] else "",
            "MTF_HTTPS": "1" if s["https"] else "0", "HTTPS_PORT": str(s["https_port"]),
            "MTF_HTTPS_HOST": s["https_host"],
            "NTFY_TOPIC": n["ntfy_topic"], "TELEGRAM_BOT_TOKEN": n["telegram_bot_token"],
            "TELEGRAM_CHAT_ID": n["telegram_chat_id"],
        }

    def open_ports(self) -> dict[str, int]:
        s = self.server
        ports = {"ui_port": s["ui_port"], "ingest_port": s["ingest_port"], "ntfy_port": s["ntfy_port"]}
        if s["grafana"]:
            ports["grafana_port"] = s["grafana_port"]
        if s["https"]:
            ports["https_port"] = s["https_port"]
        return ports


def _check_type(where: str, value, default):
    want = type(default)
    if want is int:
        ok = isinstance(value, int) and not isinstance(value, bool)
    else:
        ok = isinstance(value, want)
    if not ok:
        names = {str: "text in quotes", int: "a number", bool: "true or false", list: "a list"}
        raise Invalid(f"{where} must be {names[want]}")


def parse(text: str) -> Deploy:
    """Every problem at once, one per line: a first-time user fixes them in one go."""
    try:
        d = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise Invalid(f"deploy.toml is not valid TOML ({e}); one setting per line") from e
    errors: list[str] = []
    out: dict[str, dict] = {}
    if unknown := set(d) - set(DEFAULTS):
        errors.append(f"unknown section(s): {', '.join(sorted(unknown))}")
    for section, defaults in DEFAULTS.items():
        given = d.get(section, {})
        if not isinstance(given, dict):
            errors.append(f"[{section}] must be a section")
            given = {}
        if unknown := set(given) - set(defaults):
            errors.append(f"unknown setting(s) in [{section}]: {', '.join(sorted(unknown))} "
                          "(a setting after a [section] line belongs to that section)")
        merged = dict(defaults)
        for k, v in given.items():
            if k not in defaults:
                continue
            try:
                _check_type(f"{section}.{k}", v, defaults[k])
                merged[k] = v
            except Invalid as e:
                errors.append(str(e))
        out[section] = merged
    s, n, c = out["server"], out["notify"], out["car"]

    if not HOST_RE.match(s["name"]):
        errors.append(f"server.name {s['name']!r} is not a host name (the server's MagicDNS name)")
    if not s["data_dir"].startswith("/") or "\n" in s["data_dir"] or " " in s["data_dir"]:
        errors.append("server.data_dir must be an absolute path without spaces")
    if s["https_host"] and not HOST_RE.match(s["https_host"]):
        errors.append(f"server.https_host {s['https_host']!r} is not a host name or address")
    dep = Deploy(s, n, c)
    for k in ("ui_port", "ingest_port", "ntfy_port", "grafana_port", "https_port"):
        if isinstance(s[k], int) and not 1 <= s[k] <= 65535:
            errors.append(f"server.{k} must be 1–65535")
    seen: dict[int, str] = {}
    for k, p in dep.open_ports().items():
        if p in seen:
            errors.append(f"server.{k} and server.{seen[p]} are both {p}: every port must be different")
        seen.setdefault(p, k)

    if not TOPIC_RE.match(n["ntfy_topic"]):
        errors.append("notify.ntfy_topic: letters, digits, '-' and '_' only")
    if bool(n["telegram_bot_token"]) != bool(n["telegram_chat_id"]):
        errors.append("notify: set both telegram_bot_token and telegram_chat_id, or neither")
    for k in ("telegram_bot_token", "telegram_chat_id"):
        if re.search(r"\s", n[k]):
            errors.append(f"notify.{k} must not contain spaces")

    if c["obd_mode"] not in ("bluetooth", "synthetic"):
        errors.append('car.obd_mode must be "bluetooth" or "synthetic"')
    for i, w in enumerate(c["wifi"]):
        if not isinstance(w, dict):
            errors.append(f"car.wifi[{i}] must be a [[car.wifi]] block")
        elif unknown := set(w) - {"ssid", "psk", "priority"}:
            errors.append(f"unknown setting(s) in car.wifi[{i}]: {', '.join(sorted(unknown))}")
    if errors:
        raise Invalid("\n".join(errors))
    return dep


def load(path: Path | None = None) -> Deploy:
    path = path or deploy_path()
    if not path.is_file():
        raise Invalid(f"no {path}: cp deploy.example.toml deploy.toml, then fill it in")
    return parse(path.read_text())


# ---------------------------------------------------------------------------- server/.env

ENV_LINE = re.compile(r"^(?P<key>[A-Z_][A-Z0-9_]*)=(?P<val>.*?)(?P<comment>\s+#.*)?$")


def env_values(text: str) -> dict[str, str]:
    """KEY → value, last occurrence wins, inline comment and surrounding quotes stripped (like lib.sh env_get)."""
    vals = {}
    for ln in text.splitlines():
        if m := ENV_LINE.match(ln):
            v = m["val"].strip()
            if len(v) >= 2 and v[0] == v[-1] == '"':
                v = v[1:-1]
            vals[m["key"]] = v
    return vals


def env_apply(text: str, values: dict[str, str]) -> str:
    """Set each KEY to its value in place (its inline comment kept); append the keys that are missing."""
    lines = text.splitlines()
    done = set()
    for i, ln in enumerate(lines):
        m = ENV_LINE.match(ln)
        if m and m["key"] in values:
            lines[i] = f"{m['key']}={values[m['key']]}{m['comment'] or ''}"
            done.add(m["key"])
    extra = [f"{k}={v}" for k, v in values.items() if k not in done and v != ""]  # absent = empty
    if extra:
        lines += ["", "# from deploy.toml (make init)", *extra]
    return "\n".join(lines) + "\n"


def env_changes(text: str, values: dict[str, str]) -> list[tuple[str, str | None, str]]:
    cur = env_values(text)
    return [(k, cur.get(k), v) for k, v in values.items() if cur.get(k, "") != v]  # absent = empty


def ask(question: str) -> bool:
    if not sys.stdin.isatty():
        return False
    try:
        return input(f"{question} [y/N] ").strip().lower() in ("y", "yes", "ν", "ναι")
    except EOFError:
        return False


def cmd_env(args) -> int:
    dep = load()
    env_file = Path(args.env_file)
    text = env_file.read_text()
    values = dep.env()
    changes = env_changes(text, values)
    if not changes:
        print(f"{env_file}: already matches deploy.toml")
        return 0
    secret = {"TELEGRAM_BOT_TOKEN"}
    shown = [f"  {k}: {'(set)' if k in secret and old else old!r} → {'(set)' if k in secret and new else new!r}"
             for k, old, new in changes]
    if not (args.fresh or args.yes):
        print(f"deploy.toml changes these values in {env_file}:", *shown, sep="\n", flush=True)
        if not ask("Apply them?"):
            print("not applied: edit deploy.toml, or run again and answer y (make init ARGS=--yes)", file=sys.stderr)
            return 1
    env_file.write_text(env_apply(text, values))
    os.chmod(env_file, 0o600)
    print(f"{env_file}: {len(changes)} value(s) from deploy.toml")
    return 0


# ---------------------------------------------------------------------------- the card

def firstboot():
    """The Pi's own validator (node/setup/firstboot.py): the card is checked by the code that reads it."""
    spec = importlib.util.spec_from_file_location("mtf_firstboot", ROOT / "node/setup/firstboot.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # dataclasses look their module up there
    spec.loader.exec_module(mod)
    return mod


def q(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)  # a JSON string is a valid TOML basic string


def render_card(dep: Deploy, token: str) -> str:
    c, s = dep.car, dep.server
    out = [
        "# mikethefreak — ρυθμίσεις πρώτης εκκίνησης του Pi. Γράφτηκε από το `make card` (deploy.toml).",
        "# Στην πρώτη εκκίνηση το Pi τις εφαρμόζει και αντικαθιστά τους κωδικούς με \"applied\".",
        "# Αλλαγές αργότερα (π.χ. νέο Wi-Fi): ξαναγράψε την τιμή εδώ και επανεκκίνησε το Pi.",
        "",
        f"hostname = {q(c['hostname'])}",
        f"timezone = {q(c['timezone'])}",
    ]
    for w in c["wifi"]:
        out += ["", "[[wifi]]", f"ssid = {q(w.get('ssid', ''))}", f"psk = {q(w.get('psk', ''))}",
                f"priority = {int(w.get('priority', 0))}"]
    out += ["", "[tailscale]", f"authkey = {q(c['tailscale_authkey'])}",
            "", "[server]", f"host = {q(s['name'])}", f"ingest_port = {s['ingest_port']}", f"token = {q(token)}",
            "", "[obd]", f"name_hints = [{', '.join(q(h) for h in NAME_HINTS)}]", f"pin = {q(c['obd_pin'])}"]
    if c["obd_mode"] != "bluetooth":
        out.append(f"mode = {q(c['obd_mode'])}")
    if c["obd_mac"]:
        out.append(f"mac = {q(c['obd_mac'])}")
    out += ["", "[ssh]", f"authorized_key = {q(c['ssh_key'])}"]
    return "\n".join(out) + "\n"


def check_card(dep: Deploy, fb=None) -> None:
    """Everything the Pi will check at first boot, plus what only this side can know."""
    c = dep.car
    if not c["wifi"]:
        raise Invalid("car: add at least one [[car.wifi]] network (the phone's hotspot, home)")
    for w in c["wifi"]:
        if isinstance(w, dict) and w.get("psk") in PLACEHOLDER_PSK:
            raise Invalid(f"car.wifi {w.get('ssid')!r}: psk is still the example's text: put the real password")
    if not c["tailscale_authkey"]:
        raise Invalid("car.tailscale_authkey is empty: make a new key (Tailscale admin → Settings → Keys: "
                      "Pre-approved, not Reusable, tag:car) and put it in deploy.toml")
    fb = fb or firstboot()
    zoneinfo = Path(os.environ.get("MTF_ZONEINFO", "/usr/share/zoneinfo"))
    try:
        fb.validate(render_card(dep, "x" * 64), zoneinfo)
    except fb.Invalid as e:
        raise Invalid(f"the Pi would refuse this card: {e} (fix it in deploy.toml, section [car])") from e


TOKEN_RE = re.compile(r"^token:\s+(\S+)$", re.M)


def new_token(name: str, yes: bool) -> str:
    """create-device.sh; for a device that exists already (a new card for the same Pi), rotate-token.sh."""
    scripts = Path(os.environ.get("MTF_SERVER_SCRIPTS") or ROOT / "server/scripts")
    p = subprocess.run([str(scripts / "create-device.sh"), name], capture_output=True, text=True)
    if p.returncode != 0 and "exists already" in p.stderr:
        print(f"device {name!r} exists already on the server. A new card gives it a new token: "
              "the card in the car now stops sending until it gets this one.")
        if not (yes or ask(f"Give {name!r} a new token?")):
            raise Invalid("stopped: nothing written (answer y, or make card ARGS=--yes)")
        p = subprocess.run([str(scripts / "rotate-token.sh"), name], capture_output=True, text=True)
    if p.returncode != 0:
        raise Invalid(f"could not create the device on the server (is it up? make up):\n{p.stderr.strip()}")
    m = TOKEN_RE.search(p.stdout)
    if not m:
        raise Invalid("the server script printed no token")
    return m.group(1)


AUTHKEY_LINE = re.compile(r'^(\s*tailscale_authkey\s*=\s*)("(?:[^"\\]|\\.)*"|\'[^\']*\')', re.M)


def forget_authkey(text: str) -> str:
    return AUTHKEY_LINE.sub(lambda m: m.group(1) + '""', text, count=1)


def cmd_card(args) -> int:
    path = deploy_path()
    dep = load(path)
    check_card(dep)
    if args.boot:
        boot = Path(args.boot)
        if not boot.is_dir():
            raise Invalid(f"{boot} is not a folder: give the card's bootfs partition, e.g. BOOT=/media/$USER/bootfs")
        if not (boot / "cmdline.txt").exists():
            raise Invalid(f"{boot} does not look like the card's bootfs partition (no cmdline.txt)")
        target = boot / "mikethefreak.toml"
    else:
        target = Path(args.out)
    name = dep.car["hostname"]
    token = new_token(name, args.yes)
    data = render_card(dep, token)
    with open(target, "w") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    if not args.boot:
        os.chmod(target, 0o600)
    path.write_text(forget_authkey(path.read_text()))
    print(f"wrote {target}  (device {name}, server {dep.server['name']}:{dep.server['ingest_port']})")
    print("removed tailscale_authkey from deploy.toml: it works once; the next card needs a new key")
    if dep.server["ingest_port"] != 8081:
        print(f"note: the Tailscale ACL must allow tag:car → tcp:{dep.server['ingest_port']} "
              "(server/tailscale/acl.example.hujson shows 8081)")
    print("next: eject the card safely and put it in the Pi")
    return 0


def cmd_check(args) -> int:
    dep = load()
    print(f"deploy.toml OK: server {dep.server['name']}, ports "
          + ", ".join(f"{k.removesuffix('_port')} {p}" for k, p in dep.open_ports().items())
          + f"; car {dep.car['hostname']}, {len(dep.car['wifi'])} Wi-Fi network(s)")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="deploy.py", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check")
    e = sub.add_parser("env")
    e.add_argument("--env-file", required=True)
    e.add_argument("--fresh", action="store_true")
    e.add_argument("--yes", "-y", action="store_true")
    c = sub.add_parser("card")
    g = c.add_mutually_exclusive_group(required=True)
    g.add_argument("--boot")
    g.add_argument("--out")
    c.add_argument("--yes", "-y", action="store_true")
    args = ap.parse_args(argv)
    try:
        return {"check": cmd_check, "env": cmd_env, "card": cmd_card}[args.cmd](args)
    except Invalid as e:
        print(f"error: {e}" if "\n" not in str(e) else "deploy.toml has problems:\n" +
              "\n".join(f"  - {ln}" for ln in str(e).splitlines()), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
