#!/usr/bin/env python3
"""mikethefreak first boot: applies /boot/firmware/mikethefreak.toml.

Runs as a oneshot unit (mtf-firstboot.service) whenever the toml has unapplied values
(`--needed` is its ExecCondition). Steps, each idempotent:
  1. /data: create partition 3 (LABEL=mtfdata) from the free space after the root partition, once
  2. Wi-Fi: NetworkManager keyfiles (on /data, so they survive the read-only root), reload
  3. hostname / timezone / ssh key (need a writable root: under the overlay this goes through
     `mtf-maint rw` + reboot, and the next boot finishes the job)
  4. Tailscale: tailscale up --authkey … --advertise-tags=tag:car --ssh --hostname …
  5. /etc/mtf-node/config.toml (0600) for mtf-node
  6. scrub applied secrets from the boot partition (values → "applied")
  7. read-only overlay on (mtf-maint ro) and reboot
Logs go to the console/journal and to /boot/firmware/mikethefreak-firstboot.log. Secrets are never
logged. Exit: 0 done, 1 invalid toml (nothing applied), 2 some step failed (rerun at next boot).

Standard library only. For tests every path hangs off --root/--boot and every system command is
looked up on PATH.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import time
import tomllib
import uuid
from dataclasses import dataclass, field
from pathlib import Path

SECRET_KEYS = ("psk", "authkey", "token")
APPLIED = "applied"
HOSTNAME_RE = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")
DATA_LABEL = "mtfdata"
NM_PREFIX = "mtf-wifi-"


class Invalid(ValueError):
    pass


# ---------------------------------------------------------------------------- validation

@dataclass
class Settings:
    hostname: str
    timezone: str
    wifi: list[dict]
    authkey: str
    server_host: str
    ingest_port: int
    token: str
    obd: dict
    ssh_key: str
    raw: dict = field(repr=False, default_factory=dict)

    def public(self) -> dict:
        """Everything except the secrets: its hash tells whether something changed."""
        return {"hostname": self.hostname, "timezone": self.timezone,
                "wifi": [{"ssid": w["ssid"], "priority": w["priority"]} for w in self.wifi],
                "server": [self.server_host, self.ingest_port], "obd": self.obd, "ssh_key": self.ssh_key}

    def pending_secrets(self) -> list[str]:
        out = [f"wifi[{w['ssid']}].psk" for w in self.wifi if w["psk"] not in (APPLIED,)]
        if self.authkey != APPLIED:
            out.append("tailscale.authkey")
        if self.token != APPLIED:
            out.append("server.token")
        return out


def _req(d: dict, key: str, typ, where: str):
    if key not in d:
        raise Invalid(f"missing {where}{key}")
    v = d[key]
    if typ is int and isinstance(v, bool) or not isinstance(v, typ):
        raise Invalid(f"{where}{key} must be {typ.__name__}, got {type(v).__name__}")
    return v


def validate(text: str, zoneinfo: Path) -> Settings:
    try:
        d = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise Invalid(f"not valid TOML ({e}); one setting per line, no ';'") from e
    known = {"hostname", "timezone", "wifi", "tailscale", "server", "obd", "ssh"}
    if unknown := set(d) - known:
        raise Invalid(f"unknown setting(s): {', '.join(sorted(unknown))}")
    allowed = {"tailscale": {"authkey"}, "server": {"host", "ingest_port", "token"},
               "obd": {"name_hints", "pin", "mode", "mac"}, "ssh": {"authorized_key"}}
    for table, keys in allowed.items():
        sub = d.get(table, {})
        if not isinstance(sub, dict):
            raise Invalid(f"[{table}] must be a table")
        if unknown := set(sub) - keys:
            raise Invalid(f"unknown setting(s) in [{table}]: {', '.join(sorted(unknown))} "
                          "(a setting after a [table] line belongs to that table)")
    for i, w in enumerate(d.get("wifi", []) if isinstance(d.get("wifi"), list) else []):
        if isinstance(w, dict) and (unknown := set(w) - {"ssid", "psk", "priority"}):
            raise Invalid(f"unknown setting(s) in wifi[{i}]: {', '.join(sorted(unknown))}")
    hostname = _req(d, "hostname", str, "")
    if not HOSTNAME_RE.match(hostname):
        raise Invalid(f"hostname {hostname!r}: lowercase letters, digits and '-' only")
    tz = _req(d, "timezone", str, "")
    if ".." in tz or not (zoneinfo / tz).is_file():
        raise Invalid(f"unknown timezone {tz!r} (e.g. Europe/Athens)")
    wifi = d.get("wifi", [])
    if not isinstance(wifi, list) or not wifi:
        raise Invalid("at least one [[wifi]] network is needed")
    seen = set()
    out_wifi = []
    for i, w in enumerate(wifi):
        where = f"wifi[{i}]."
        ssid = _req(w, "ssid", str, where)
        psk = _req(w, "psk", str, where)
        prio = w.get("priority", 0)
        if isinstance(prio, bool) or not isinstance(prio, int):
            raise Invalid(f"{where}priority must be a number")
        if not 1 <= len(ssid.encode()) <= 32:
            raise Invalid(f"{where}ssid must be 1–32 bytes")
        if ssid in seen:
            raise Invalid(f"wifi {ssid!r} is listed twice")
        seen.add(ssid)
        if psk not in ("", APPLIED) and not 8 <= len(psk) <= 63:
            raise Invalid(f"wifi {ssid!r}: password must be 8–63 characters (or \"\" for an open network)")
        out_wifi.append({"ssid": ssid, "psk": psk, "priority": prio})
    ts = d.get("tailscale", {})
    authkey = _req(ts, "authkey", str, "tailscale.")
    if authkey != APPLIED and (not authkey.startswith("tskey-") or "..." in authkey):
        raise Invalid("tailscale.authkey must start with tskey- (Tailscale admin → Settings → Keys)")
    srv = d.get("server", {})
    host = _req(srv, "host", str, "server.")
    if not re.match(r"^[A-Za-z0-9.-]+$", host):
        raise Invalid(f"server.host {host!r} is not a host name")
    port = srv.get("ingest_port", 8081)
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise Invalid("server.ingest_port must be a port number")
    token = _req(srv, "token", str, "server.")
    if token in ("", "...") or (token != APPLIED and len(token) < 16):
        raise Invalid("server.token: paste the token printed by create-device.sh")
    obd = d.get("obd", {})
    hints = obd.get("name_hints", ["OBDII", "V-LINK", "iCar2"])
    if not isinstance(hints, list) or not all(isinstance(h, str) for h in hints):
        raise Invalid("obd.name_hints must be a list of names")
    pin = str(obd.get("pin", "1234"))
    mode = obd.get("mode", "bluetooth")
    if mode not in ("bluetooth", "synthetic"):
        raise Invalid("obd.mode must be \"bluetooth\" or \"synthetic\"")
    mac = obd.get("mac", "")
    if mac and not re.match(r"^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$", mac):
        raise Invalid(f"obd.mac {mac!r} is not a Bluetooth address")
    ssh_key = d.get("ssh", {}).get("authorized_key", "")
    if ssh_key and not re.match(r"^(ssh-|ecdsa-|sk-)\S+ \S+", ssh_key):
        raise Invalid("ssh.authorized_key must be one public key line (ssh-ed25519 AAAA…)")
    return Settings(hostname, tz, out_wifi, authkey, host, port, token,
                    {"name_hints": hints, "pin": pin, "mode": mode, "mac": mac}, ssh_key, d)


def scrub(text: str, keys: set[str]) -> str:
    """Replace the values of the given secret keys with "applied", keeping comments and layout.
    `keys` holds "psk:<ssid>", "authkey", "token"."""
    lines = text.splitlines(keepends=True)
    current_ssid = None
    pat = re.compile(r'^(\s*)(psk|authkey|token)(\s*=\s*)("(?:[^"\\]|\\.)*"|\'[^\']*\')')
    ssid_pat = re.compile(r'^\s*ssid\s*=\s*("(?:[^"\\]|\\.)*"|\'[^\']*\')')
    # first pass: remember which ssid each [[wifi]] block has (psk may come before ssid)
    block_ssid: dict[int, str] = {}
    block = -1
    for ln in lines:
        if re.match(r"^\s*\[\[\s*wifi\s*\]\]", ln):
            block += 1
        elif re.match(r"^\s*\[", ln):
            block = -2 if block >= 0 else block
        if (m := ssid_pat.match(ln)) and block >= 0:
            block_ssid[block] = tomllib.loads(f"v = {m.group(1)}")["v"]
    out, block = [], -1
    for ln in lines:
        if re.match(r"^\s*\[\[\s*wifi\s*\]\]", ln):
            block += 1
            current_ssid = block_ssid.get(block)
        elif re.match(r"^\s*\[", ln):
            current_ssid = None
        m = pat.match(ln)
        if m:
            k = m.group(2)
            tag = f"psk:{current_ssid}" if k == "psk" else k
            if tag in keys:
                ln = ln[:m.start(4)] + f'"{APPLIED}"' + ln[m.end(4):]
        out.append(ln)
    return "".join(out)


# ---------------------------------------------------------------------------- the run

class FirstBoot:
    def __init__(self, root: Path, boot: Path, disk: str | None = None, root_part: int | None = None,
                 reboot: bool = True):
        self.root, self.boot = root, boot
        self.toml_path = boot / "mikethefreak.toml"
        self.log_path = boot / "mikethefreak-firstboot.log"
        self.disk, self.root_part, self.do_reboot = disk, root_part, reboot
        self.failed: list[str] = []
        self.reboot_needed = False
        self._secrets: list[str] = []

    def p(self, path: str) -> Path:
        return self.root / path.lstrip("/")

    # ------------------------------------------------------------ helpers

    def log(self, msg: str) -> None:
        for s in self._secrets:
            if s:
                msg = msg.replace(s, "***")
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
        print(line, flush=True)
        try:
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
                f.flush()
                os.fsync(f.fileno())
        except OSError:
            pass

    def run(self, *cmd: str, check: bool = True, timeout: float = 120) -> subprocess.CompletedProcess:
        shown = " ".join(cmd)
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as e:
            r = subprocess.CompletedProcess(cmd, 127, "", str(e))
        if check and r.returncode != 0:
            raise RuntimeError(f"`{shown}` failed ({r.returncode}): {(r.stderr or r.stdout).strip()[:300]}")
        return r

    @staticmethod
    def write_atomic(path: Path, text: str, mode: int = 0o644) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
        try:
            dfd = os.open(path.parent, os.O_RDONLY)
            os.fsync(dfd)
            os.close(dfd)
        except OSError:
            pass  # vfat: directory fsync unsupported

    def overlay_active(self) -> bool:
        r = self.run("findmnt", "-n", "-o", "FSTYPE", "/", check=False)
        return r.stdout.strip() == "overlay"

    def maint(self, mode: str) -> bool:
        """mtf-maint rw|ro: 0 = already so, 10 = done, takes effect after a reboot."""
        r = self.run("mtf-maint", mode, "--reason", "firstboot", check=False)
        if r.returncode not in (0, 10):
            raise RuntimeError(f"mtf-maint {mode} failed: {(r.stderr or r.stdout).strip()[:300]}")
        if r.returncode == 10:
            self.reboot_needed = True
        return True

    def maintenance_by_hand(self) -> bool:
        """Someone ran `mtf-maint rw` (deploy-node, debugging): leave the root writable."""
        f = self.p("/data/mtf/maintenance")
        return f.exists() and f.read_text().strip() != "firstboot"

    def state_path(self) -> Path:
        return self.p("/data/mtf/firstboot.json")

    def load_state(self) -> dict:
        try:
            return json.loads(self.state_path().read_text())
        except (OSError, ValueError):
            return {}

    # ------------------------------------------------------------ steps

    def ensure_data(self) -> bool:
        """True if /data was mounted just now (services that need it must be (re)started)."""
        if self.run("findmnt", "-n", "/data", check=False).returncode == 0:
            return False
        if self.run("blkid", "-L", DATA_LABEL, check=False).returncode == 0:
            self.run("mount", "/data")
            self.log("/data mounted")
            return True
        disk, n = self.disk, self.root_part
        if disk is None:
            src = self.run("findmnt", "-n", "-o", "SOURCE", "/").stdout.strip()
            m = re.match(r"^(/dev/(?:mmcblk\d+|nvme\d+n\d+|loop\d+))p(\d+)$", src) or \
                re.match(r"^(/dev/[a-z]+)(\d+)$", src)
            if not m:
                raise RuntimeError(f"cannot tell the SD card from the root device {src!r}")
            disk, n = m.group(1), int(m.group(2))
        part_sep = "p" if re.search(r"\d$", disk) else ""
        out = self.run("parted", "-s", "-m", disk, "unit", "B", "print").stdout
        ends = {int(f[0]): int(f[2].rstrip("B")) for f in (ln.split(":") for ln in out.splitlines())
                if f and f[0].isdigit()}
        if n not in ends or n + 1 in ends:
            raise RuntimeError(f"unexpected partition table on {disk}: {sorted(ends)}")
        mib = 1024 * 1024
        start = math.ceil((ends[n] + 1) / (4 * mib)) * 4  # MiB, 4 MiB aligned
        self.log(f"creating the data partition {disk}{part_sep}{n + 1} from {start} MiB to the end of the card")
        self.run("parted", "-s", disk, "unit", "MiB", "mkpart", "primary", "ext4", str(start), "100%")
        self.run("partprobe", disk, check=False)
        self.run("udevadm", "settle", check=False)
        self.run("mkfs.ext4", "-F", "-q", "-L", DATA_LABEL, f"{disk}{part_sep}{n + 1}", timeout=600)
        self.run("mount", "/data")
        self.log("/data created and mounted")
        return True

    def start_after_data(self) -> None:
        """NetworkManager and tailscaled need /data (RequiresMountsFor). On a fresh card /data did not
        exist when they were started, so they failed their dependency: (re)start them now."""
        self.run("systemctl", "restart", "NetworkManager", check=False)
        for _ in range(30):
            if self.run("nmcli", "-t", "general", "status", check=False).returncode == 0:
                return
            time.sleep(1)
        raise RuntimeError("NetworkManager did not start")

    def prepare_data_dirs(self) -> None:
        for d, mode in (("/data/mtf", 0o755), ("/data/tailscale", 0o700), ("/data/nm-connections", 0o700),
                        ("/data/mtf-node-etc", 0o700)):
            path = self.p(d)
            path.mkdir(parents=True, exist_ok=True)
            os.chmod(path, mode)

    def nm_dir(self) -> Path:
        # /etc/NetworkManager/system-connections is a symlink to /data/nm-connections on the Pi
        return self.p("/etc/NetworkManager/system-connections")

    @staticmethod
    def nm_file_name(ssid: str) -> str:
        return NM_PREFIX + hashlib.sha1(ssid.encode()).hexdigest()[:10] + ".nmconnection"

    @staticmethod
    def keyfile(ssid: str, psk: str, prio: int) -> str:
        cid = NM_PREFIX + re.sub(r"[^A-Za-z0-9]+", "-", ssid).strip("-")[:24]
        text = (f"[connection]\nid={cid}\nuuid={uuid.uuid5(uuid.NAMESPACE_URL, 'mtf-wifi:' + ssid)}\n"
                f"type=wifi\nautoconnect=true\nautoconnect-priority={prio}\n\n"
                f"[wifi]\nmode=infrastructure\nssid={ssid}\n\n")
        if psk:
            text += f"[wifi-security]\nkey-mgmt=wpa-psk\npsk={psk}\n\n"
        return text + "[ipv4]\nmethod=auto\n\n[ipv6]\nmethod=auto\naddr-gen-mode=default\n"

    def apply_wifi(self, s: Settings) -> set[str]:
        d = self.nm_dir()
        d.mkdir(parents=True, exist_ok=True)
        wanted, applied, changed = set(), set(), False
        for w in s.wifi:
            f = d / self.nm_file_name(w["ssid"])
            wanted.add(f.name)
            psk = w["psk"]
            if psk == APPLIED:
                if not f.exists():
                    raise RuntimeError(f"wifi {w['ssid']!r}: password says \"applied\" but there is no saved "
                                       "connection; write the password again")
                m = re.search(r"^psk=(.*)$", f.read_text(), re.M)
                psk = m.group(1) if m else ""
            text = self.keyfile(w["ssid"], psk, w["priority"])
            if not f.exists() or f.read_text() != text:
                self.write_atomic(f, text, 0o600)
                changed = True
                self.log(f"wifi {w['ssid']!r} saved (priority {w['priority']})")
            if w["psk"] != APPLIED:
                applied.add(f"psk:{w['ssid']}")
        for f in d.glob(NM_PREFIX + "*.nmconnection"):
            if f.name not in wanted:
                f.unlink()
                changed = True
                self.log(f"removed a Wi-Fi network no longer listed ({f.name})")
        if changed:
            self.run("nmcli", "connection", "reload", check=False)
        return applied

    def system_changes(self, s: Settings) -> list[str]:
        """Changes that need the root filesystem itself (not /data)."""
        out = []
        cur_host = self.p("/etc/hostname").read_text().strip() if self.p("/etc/hostname").exists() else ""
        if cur_host != s.hostname:
            out.append("hostname")
        lt = self.p("/etc/localtime")
        cur_tz = os.readlink(lt).split("zoneinfo/", 1)[-1] if lt.is_symlink() else ""
        if cur_tz != s.timezone:
            out.append("timezone")
        if s.ssh_key:
            ak = self.p(f"/home/{self.user()}/.ssh/authorized_keys")
            if not ak.exists() or s.ssh_key not in ak.read_text():
                out.append("ssh")
        return out

    def user(self) -> str:
        return os.environ.get("MTF_USER", "mtf")

    def apply_system(self, s: Settings, what: list[str]) -> None:
        if "hostname" in what:
            self.run("hostnamectl", "set-hostname", s.hostname)
            self.write_atomic(self.p("/etc/hostname"), s.hostname + "\n")
            hosts = self.p("/etc/hosts")
            text = hosts.read_text() if hosts.exists() else "127.0.0.1\tlocalhost\n"
            text = re.sub(r"^127\.0\.1\.1\s.*$\n?", "", text, flags=re.M).rstrip("\n") + f"\n127.0.1.1\t{s.hostname}\n"
            self.write_atomic(hosts, text)
            self.log(f"hostname set to {s.hostname}")
        if "timezone" in what:
            self.run("timedatectl", "set-timezone", s.timezone)
            lt = self.p("/etc/localtime")
            if lt.is_symlink() or lt.exists():
                lt.unlink()
            lt.symlink_to(f"/usr/share/zoneinfo/{s.timezone}")
            self.log(f"timezone set to {s.timezone}")
        if "ssh" in what:
            ak = self.p(f"/home/{self.user()}/.ssh/authorized_keys")
            ak.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            old = ak.read_text() if ak.exists() else ""
            self.write_atomic(ak, old + ("" if not old or old.endswith("\n") else "\n") + s.ssh_key + "\n", 0o600)
            self.run("systemctl", "enable", "ssh", check=False)  # the image ships with OpenSSH off
            self.log("ssh key added, OpenSSH enabled (Tailscale SSH works without it)")

    def apply_tailscale(self, s: Settings, host_changed: bool) -> bool:
        """True if the auth key was used successfully (it may then be scrubbed)."""
        if s.authkey == APPLIED:
            if host_changed:
                self.run("tailscale", "set", f"--hostname={s.hostname}", check=False)
            return False
        self.run("systemctl", "restart", "tailscaled", check=False)  # state lives on /data now
        for _ in range(30):
            if self.run("tailscale", "version", check=False).returncode == 0:
                break
            time.sleep(1)
        self.log("joining the tailnet …")
        self.run("tailscale", "up", f"--authkey={s.authkey}", "--advertise-tags=tag:car", "--ssh",
                 f"--hostname={s.hostname}", "--reset", "--timeout=120s", timeout=180)
        ip = self.run("tailscale", "ip", "-4", check=False).stdout.strip().splitlines()
        self.log(f"on the tailnet as {s.hostname} ({ip[0] if ip else '?'})")
        return True

    def node_config(self, s: Settings) -> bool:
        """Write /etc/mtf-node/config.toml. True if the token was taken from the toml."""
        path = self.p("/etc/mtf-node/config.toml")
        token = s.token
        if token == APPLIED:
            try:
                token = tomllib.loads(path.read_text())["server"]["token"]
            except (OSError, KeyError, tomllib.TOMLDecodeError) as e:
                raise RuntimeError("server.token says \"applied\" but no saved token: paste the token again") from e
        endpoints = [f"http://{s.server_host}:{s.ingest_port}/ingest"]
        r = self.run("tailscale", "ip", "-4", s.server_host, check=False)
        ip = r.stdout.strip().splitlines()[0] if r.returncode == 0 and r.stdout.strip() else ""
        if re.match(r"^\d+\.\d+\.\d+\.\d+$", ip):
            endpoints.append(f"http://{ip}:{s.ingest_port}/ingest")  # fallback if MagicDNS fails
        o = s.obd
        text = (
            "# written by mtf-firstboot from /boot/firmware/mikethefreak.toml — edit that file instead\n"
            f'[node]\ndevice = "{s.hostname}"\ndata_dir = "/data/mtf"\n\n'
            f'[obd]\nmode = "{o["mode"]}"\nmac = "{o["mac"]}"\n'
            f"name_hints = {json.dumps(o['name_hints'], ensure_ascii=False)}\npin = {json.dumps(o['pin'])}\n"
            "protocol = \"0\"\nallow_clear_dtc = false\n\n"
            f"[server]\nendpoints = {json.dumps(endpoints)}\ntoken = {json.dumps(token)}\n"
        )
        if not path.exists() or path.read_text() != text:
            self.write_atomic(path, text, 0o600)
            self.log(f"mtf-node config written (server {', '.join(endpoints)})")
            self.run("systemctl", "--no-block", "try-restart", "mtf-node", check=False)
        return s.token != APPLIED

    def scrub_boot(self, text: str, applied: set[str]) -> None:
        """Replace applied secrets on the boot partition. If it is mounted read-only, remount it."""
        new = scrub(text, applied)
        try:
            self.write_atomic(self.toml_path, new)
        except OSError as e:
            self.log(f"boot partition not writable ({e.strerror}): remounting it read-write")
            self.run("mount", "-o", "remount,rw", str(self.boot))
            self.write_atomic(self.toml_path, new)
        if self.toml_path.read_text(encoding="utf-8") != new:
            raise RuntimeError("the scrubbed mikethefreak.toml did not read back the same")
        self.log(f"secrets replaced with \"applied\" on the boot partition ({len(applied)})")

    # ------------------------------------------------------------ main

    def needed(self) -> bool:
        try:
            s = validate(self.toml_path.read_text(encoding="utf-8"), self.p("/usr/share/zoneinfo"))
        except FileNotFoundError:
            return False
        except Invalid:
            return True  # run, so the error lands in the log on the boot partition
        st = self.load_state()
        return bool(s.pending_secrets()) or st.get("settings") != _hash(s.public()) or \
            bool(self.system_changes(s)) or (not self.overlay_active() and not self.maintenance_by_hand())

    def main(self) -> int:
        if not self.toml_path.exists():
            self.log("no mikethefreak.toml on the boot partition: nothing to do")
            return 0
        text = self.toml_path.read_text(encoding="utf-8")
        try:
            s = validate(text, self.p("/usr/share/zoneinfo"))
        except Invalid as e:
            self.log(f"ERROR in mikethefreak.toml: {e}. Nothing was applied; fix the file and reboot.")
            return 1
        self._secrets = [w["psk"] for w in s.wifi if w["psk"] != APPLIED] + \
            [x for x in (s.authkey, s.token) if x != APPLIED]
        self.log("first-boot configuration started")
        applied: set[str] = set()

        def step(name, fn, *a):
            try:
                return fn(*a)
            except Exception as e:  # noqa: BLE001 — every step reports and the others still run
                self.failed.append(name)
                self.log(f"ERROR in step {name}: {e}")
                return None

        mounted_now = step("data", self.ensure_data)
        if "data" in self.failed:
            self.log("cannot continue without /data")
            return 2
        if step("data-dirs", self.prepare_data_dirs) is None and "data-dirs" in self.failed:
            return 2
        if mounted_now:
            step("network", self.start_after_data)
        applied |= step("wifi", self.apply_wifi, s) or set()
        sys_changes = step("system-check", self.system_changes, s) or []
        overlay = self.overlay_active()
        if sys_changes and overlay:
            self.log(f"{', '.join(sys_changes)} changed: switching to maintenance mode, the next boot finishes")
            step("maint", self.maint, "rw")
        elif sys_changes:
            step("system", self.apply_system, s, sys_changes)
        if step("tailscale", self.apply_tailscale, s, "hostname" in sys_changes and not overlay):
            applied.add("authkey")
        if step("config", self.node_config, s):
            applied.add("token")
        if applied:
            step("scrub", self.scrub_boot, text, applied)
        if not self.failed and not (sys_changes and overlay):
            if self.load_state().get("settings") != _hash(s.public()):  # a no-op run writes nothing
                step("state", self.write_atomic, self.state_path(),
                     json.dumps({"settings": _hash(s.public()), "applied_at": int(time.time())}))
            if not overlay and not self.maintenance_by_hand():
                self.log("turning on the read-only root (overlay)")
                step("readonly", self.maint, "ro")
            self.run("systemctl", "enable", "mtf-node", check=False)
        if self.failed:
            self.log(f"finished with errors in: {', '.join(self.failed)} — fix and reboot to retry")
        else:
            self.log("first-boot configuration done")
        if self.reboot_needed and self.do_reboot:
            self.log("rebooting")
            self.run("systemctl", "reboot", check=False)
        return 2 if self.failed else 0


def _hash(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default="/")
    ap.add_argument("--boot", default="/boot/firmware")
    ap.add_argument("--needed", action="store_true", help="exit 0 if there is something to apply, else 1")
    ap.add_argument("--check", metavar="TOML", help="only validate a toml file (on a laptop)")
    ap.add_argument("--no-reboot", action="store_true")
    ap.add_argument("--disk", help="SD card device (default: from the root mount)")
    ap.add_argument("--root-part", type=int, default=2)
    a = ap.parse_args(argv)
    if a.check:
        try:
            s = validate(Path(a.check).read_text(encoding="utf-8"), Path(a.root) / "usr/share/zoneinfo")
        except Invalid as e:
            print(f"ERROR: {e}")
            return 1
        print(f"OK: {s.hostname}, {len(s.wifi)} Wi-Fi network(s), server {s.server_host}:{s.ingest_port}")
        return 0
    fb = FirstBoot(Path(a.root), Path(a.boot), a.disk, a.root_part if a.disk else None, not a.no_reboot)
    if a.needed:
        return 0 if fb.needed() else 1
    return fb.main()


if __name__ == "__main__":
    sys.exit(main())
