"""S7: firstboot.py against a fake root + boot partition, a real partition table (parted on a disk
image file), the real mtf-maint editing a real cmdline.txt, and fake nmcli / tailscale / systemd tools."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SETUP = ROOT / "node/setup"
EXAMPLE = (ROOT / "node/mikethefreak.toml.example").read_text()
AUTHKEY = "tskey-" + "auth-kSECRETSECRET-1234567890abcdef"  # split: no key-shaped literal in the source (make dist scans it)
TOKEN = "Zt0k3nZt0k3nZt0k3nZt0k3n"
PSK1, PSK2 = "hotspot-pass-1", "home-pass-2222"

FAKES = {
    # every fake appends "name args" to $FB_LOG; state lives in $FB_STATE
    "findmnt": """case "$*" in
  "-n -o FSTYPE /") cat "$FB_STATE/rootfs";;
  "-n /data") [ -e "$FB_STATE/data_mounted" ];;
  "-n -o SOURCE /") echo /dev/mmcblk0p2;;
  *) exit 1;;
esac""",
    "blkid": '[ -e "$FB_STATE/data_formatted" ]',
    # `mount /data` mounts the data partition; `mount -o remount,rw DIR` makes DIR writable again
    "mount": 'case "$*" in *remount,rw*) eval "d=\\${$#}"; chmod u+w "$d";; *) touch "$FB_STATE/data_mounted";; esac',
    "mkfs.ext4": 'touch "$FB_STATE/data_formatted"',
    "partprobe": "true", "udevadm": "true", "nmcli": "true", "hostnamectl": "true", "timedatectl": "true",
    "systemctl": "true",
    "tailscale": """case "$1" in
  up) [ -z "$FB_TS_FAIL" ] || { echo "backend error: invalid key" >&2; exit 1; };;
  ip) if [ -n "$3" ]; then echo 100.64.0.5; else echo 100.101.1.2; fi;;
esac""",
}


class Env:
    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.root, self.boot, self.state, self.bin = (tmp / d for d in ("root", "boot", "state", "bin"))
        for d in (self.root, self.boot, self.state, self.bin):
            d.mkdir()
        (self.root / "usr/share/zoneinfo/Europe").mkdir(parents=True)
        (self.root / "usr/share/zoneinfo/Europe/Athens").write_text("TZif")
        (self.root / "usr/share/zoneinfo/UTC").write_text("TZif")
        (self.root / "etc").mkdir()
        (self.root / "etc/hostname").write_text("raspberrypi\n")
        (self.root / "etc/hosts").write_text("127.0.0.1\tlocalhost\n127.0.1.1\traspberrypi\n")
        (self.root / "etc/localtime").symlink_to("/usr/share/zoneinfo/UTC")
        (self.state / "rootfs").write_text("ext4\n")
        self.cmdline_orig = ("console=serial0,115200 console=tty1 root=PARTUUID=4e639091-02 rootfstype=ext4 "
                             "fsck.repair=yes rootwait quiet")
        (self.boot / "cmdline.txt").write_text(self.cmdline_orig + "\n")
        self.fstab = ("proc /proc proc defaults 0 0\nPARTUUID=4e639091-01 /boot/firmware vfat defaults 0 2\n"
                      "PARTUUID=4e639091-02 / ext4 defaults,noatime 0 1\n"
                      "LABEL=mtfdata  /data  ext4  defaults,noatime,commit=5,nofail,x-systemd.device-timeout=10s  0  2\n")
        (self.root / "etc/fstab").write_text(self.fstab)
        for name, body in FAKES.items():
            f = self.bin / name
            f.write_text(f'#!/bin/sh\necho "{name} $*" >> "$FB_LOG"\n{body}\n')
            f.chmod(0o755)
        shutil.copy(SETUP / "mtf-maint", self.bin / "mtf-maint")
        # a 64 MiB "SD card" with the image's two partitions; the rest is free space
        self.disk = tmp / "sd.img"
        with open(self.disk, "wb") as f:
            f.truncate(64 * 1024 * 1024)
        subprocess.run(["parted", "-s", str(self.disk), "mklabel", "msdos", "unit", "MiB", "mkpart", "primary",
                        "fat32", "4", "12", "mkpart", "primary", "ext4", "12", "30"], check=True)
        self.toml = self.boot / "mikethefreak.toml"
        self.toml.write_text(EXAMPLE.replace("hotspot-password", PSK1).replace("home-password", PSK2)
                             .replace("tskey-auth-...", AUTHKEY).replace('token = "..."', f'token = "{TOKEN}"'))

    def run(self, *args, **env):
        e = {**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}", "FB_LOG": str(self.state / "log"),
             "FB_STATE": str(self.state), "MTF_DATA": str(self.root / "data"), "MTF_BOOT": str(self.boot),
             "MTF_USER": "mtf", **env}
        (self.state / "log").write_text("")
        return subprocess.run([sys.executable, str(SETUP / "firstboot.py"), "--root", str(self.root), "--boot",
                               str(self.boot), "--disk", str(self.disk), *args], env=e, capture_output=True,
                              text=True, timeout=120)

    def cmdline(self) -> list[str]:
        text = (self.boot / "cmdline.txt").read_text()
        assert text.count("\n") == 1 and text.endswith("\n"), "cmdline.txt must stay one line"
        return text.split()

    def overlay_configured(self) -> bool:
        args = self.cmdline()
        ov = [a for a in args if a.startswith("overlayroot=")]
        # exactly the recurse=0 form: plain overlayroot=tmpfs would put a tmpfs over /data too
        assert ov in ([], ["overlayroot=tmpfs:recurse=0"]), ov
        assert [a for a in args if not a.startswith("overlayroot=")] == self.cmdline_orig.split()
        return bool(ov)

    def calls(self):
        return (self.state / "log").read_text().splitlines()

    def needed(self, **env):
        return self.run("--needed", **env).returncode == 0


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


def partitions(disk):
    out = subprocess.run(["parted", "-s", "-m", str(disk), "unit", "MiB", "print"], capture_output=True,
                         text=True, check=True).stdout
    return [ln.split(":")[:3] for ln in out.splitlines() if ln[:1].isdigit()]


def test_first_boot_applies_everything_and_scrubs_secrets(env):
    assert env.needed()
    p = env.run()
    assert p.returncode == 0, p.stdout + p.stderr
    # data partition: number 3, after root, to the end of the card
    parts = partitions(env.disk)
    assert [x[0] for x in parts] == ["1", "2", "3"] and parts[2][1] in ("32MiB", "32.0MiB") and parts[2][2] == "64.0MiB"
    calls = env.calls()
    assert any(c.startswith("mkfs.ext4 -F -q -L mtfdata ") and c.endswith("sd.img3") for c in calls)
    # Wi-Fi keyfiles, 0600, priorities as given
    files = sorted((env.root / "etc/NetworkManager/system-connections").glob("mtf-wifi-*.nmconnection"))
    assert len(files) == 2 and all(oct(f.stat().st_mode & 0o777) == "0o600" for f in files)
    texts = [f.read_text() for f in files]
    hotspot = next(t for t in texts if "ssid=Mike's iPhone" in t)
    assert f"psk={PSK1}" in hotspot and "autoconnect-priority=10" in hotspot
    assert any(f"psk={PSK2}" in t and "autoconnect-priority=20" in t for t in texts)
    assert "nmcli connection reload" in calls
    # fresh card: NetworkManager failed its /data dependency at boot, so it is restarted once /data is
    # mounted, before the Wi-Fi profiles are loaded and before tailscale needs the network
    order = [next(i for i, c in enumerate(calls) if c.startswith(k)) for k in
             ("mount /data", "systemctl restart NetworkManager", "nmcli -t general status",
              "nmcli connection reload", "systemctl restart tailscaled", "tailscale up")]
    assert order == sorted(order), calls
    # hostname / timezone
    assert (env.root / "etc/hostname").read_text() == "mikethefreak-pi\n"
    assert "127.0.1.1\tmikethefreak-pi" in (env.root / "etc/hosts").read_text()
    assert os.readlink(env.root / "etc/localtime") == "/usr/share/zoneinfo/Europe/Athens"
    # tailscale up with the right flags
    up = next(c for c in calls if c.startswith("tailscale up"))
    for flag in (f"--authkey={AUTHKEY}", "--advertise-tags=tag:car", "--ssh", "--hostname=mikethefreak-pi"):
        assert flag in up.split()
    # node config, 0600
    cfgf = env.root / "etc/mtf-node/config.toml"
    assert oct(cfgf.stat().st_mode & 0o777) == "0o600"
    cfg = tomllib.loads(cfgf.read_text())
    assert cfg["server"] == {"endpoints": ["http://mike-server:8081/ingest", "http://100.64.0.5:8081/ingest"],
                             "token": TOKEN}
    assert cfg["node"]["device"] == "mikethefreak-pi" and cfg["obd"]["allow_clear_dtc"] is False
    assert cfg["obd"]["name_hints"] == ["OBDII", "V-LINK", "iCar2"] and cfg["obd"]["pin"] == "1234"
    # secrets scrubbed, comments kept, the file still parses
    new = env.toml.read_text()
    for secret in (AUTHKEY, TOKEN, PSK1, PSK2):
        assert secret not in new
    d = tomllib.loads(new)
    assert [w["psk"] for w in d["wifi"]] == ["applied", "applied"]
    assert d["tailscale"]["authkey"] == "applied" and d["server"]["token"] == "applied"
    assert "# mikethefreak: the Pi's first-boot settings" in new and d["wifi"][0]["ssid"] == "Mike's iPhone"
    # log on the boot partition, without secrets
    log = (env.boot / "mikethefreak-firstboot.log").read_text()
    assert "first-boot configuration done" in log
    for secret in (AUTHKEY, TOKEN, PSK1, PSK2):
        assert secret not in log and secret not in p.stdout
    # read-only overlay requested (recurse=0, so /data stays a real disk) and a reboot;
    # fstab untouched: /boot/firmware stays writable and /data is not overlaid
    assert env.overlay_configured()
    assert (env.root / "etc/fstab").read_text() == env.fstab
    assert "systemctl reboot" in calls
    # the node config generated is a valid mtf-node config
    sys.path.insert(0, str(ROOT / "node"))
    from mtf_node import config as nodecfg
    nodecfg.load(cfgf)


def overlay_on(env):
    (env.state / "rootfs").write_text("overlay\n")


def test_second_boot_is_a_no_op(env):
    assert env.run().returncode == 0
    overlay_on(env)
    assert not env.needed()  # ExecCondition: the unit is skipped
    before = {p: p.read_bytes() for p in env.root.rglob("*") if p.is_file()}
    p = env.run()
    assert p.returncode == 0
    calls = env.calls()
    assert not [c for c in calls if c.split()[0] in ("tailscale", "nmcli", "mkfs.ext4", "hostnamectl")
                and not c.startswith("tailscale ip")], calls
    assert "systemctl reboot" not in calls
    after = {p: p.read_bytes() for p in env.root.rglob("*") if p.is_file()}
    assert before == after


def test_later_wifi_change_applies_only_wifi_without_reboot(env):
    assert env.run().returncode == 0
    overlay_on(env)
    text = env.toml.read_text().replace('ssid = "home"', 'ssid = "cafe"', 1)
    text = text.replace('psk = "applied"\npriority = 20', 'psk = "cafe-password-9"\npriority = 20')
    env.toml.write_text(text)
    assert env.needed()
    p = env.run()
    assert p.returncode == 0, p.stdout
    calls = env.calls()
    assert "nmcli connection reload" in calls
    assert not any(c.startswith(("tailscale up", "mkfs", "hostnamectl", "mtf-maint", "systemctl reboot"))
                   for c in calls)
    files = [f.read_text() for f in (env.root / "etc/NetworkManager/system-connections").glob("mtf-wifi-*")]
    assert len(files) == 2 and any("ssid=cafe" in t for t in files) and not any("ssid=home" in t for t in files)
    assert any(f"psk={PSK1}" in t for t in files)  # unchanged network keeps its saved password
    assert "cafe-password-9" not in env.toml.read_text() and not env.needed()


def test_hostname_change_under_overlay_goes_through_maintenance(env):
    assert env.run().returncode == 0
    overlay_on(env)
    env.toml.write_text(env.toml.read_text().replace('hostname = "mikethefreak-pi"', 'hostname = "corolla"'))
    p = env.run()
    assert p.returncode == 0, p.stdout
    assert (env.root / "etc/hostname").read_text() == "mikethefreak-pi\n"  # not on the overlay
    assert not env.overlay_configured()                                     # overlay off after reboot
    assert (env.root / "data/mtf/maintenance").read_text().strip() == "firstboot"
    assert "systemctl reboot" in env.calls()
    # next boot: writable root, firstboot applies the hostname and turns the overlay back on
    (env.state / "rootfs").write_text("ext4\n")
    assert env.needed()
    p = env.run()
    assert p.returncode == 0, p.stdout
    assert (env.root / "etc/hostname").read_text() == "corolla\n"
    assert any(c.startswith("tailscale set --hostname=corolla") for c in env.calls())
    assert env.overlay_configured()
    assert not (env.root / "data/mtf/maintenance").exists()
    assert tomllib.loads((env.root / "etc/mtf-node/config.toml").read_text())["node"]["device"] == "corolla"


def test_manual_maintenance_mode_is_respected(env):
    assert env.run().returncode == 0
    # deploy-node / a human: mtf-maint rw, reboot -> writable root
    assert env.overlay_configured()
    r = subprocess.run([str(env.bin / "mtf-maint"), "rw"], capture_output=True, text=True,
                       env={**os.environ, "PATH": f"{env.bin}:{os.environ['PATH']}", "FB_LOG": str(env.state / "log"),
                            "FB_STATE": str(env.state), "MTF_DATA": str(env.root / "data"), "MTF_BOOT": str(env.boot)})
    assert r.returncode == 0 and not env.overlay_configured()  # rootfs is ext4 here: no reboot needed
    assert not env.needed()  # firstboot does not flip it back to read-only


def test_tailscale_failure_keeps_the_key_and_retries(env):
    p = env.run(FB_TS_FAIL="1")
    assert p.returncode == 2
    d = tomllib.loads(env.toml.read_text())
    assert d["tailscale"]["authkey"] == AUTHKEY                    # not scrubbed: retried next boot
    assert d["server"]["token"] == "applied" and d["wifi"][0]["psk"] == "applied"
    log = (env.boot / "mikethefreak-firstboot.log").read_text()
    assert "ERROR in step tailscale" in log and "invalid key" in log and AUTHKEY not in log
    assert not env.overlay_configured()  # stays writable until it works
    assert env.needed()
    p = env.run()
    assert p.returncode == 0 and tomllib.loads(env.toml.read_text())["tailscale"]["authkey"] == "applied"
    assert len(partitions(env.disk)) == 3  # data partition not created twice


@pytest.mark.parametrize("edit,msg", [
    (lambda t: t.replace('timezone = "Europe/Athens"', 'timezone = "Mars/Olympus"'), "unknown timezone"),
    (lambda t: t.replace('hostname = "mikethefreak-pi"', 'hostname = "Mike_Pi"'), "hostname"),
    (lambda t: t.replace(f'psk = "{PSK1}"', 'psk = "short"'), "8–63"),
    (lambda t: t.replace(f'authkey = "{AUTHKEY}"', 'authkey = "abc"'), "tskey-"),
    (lambda t: t.replace(f'token = "{TOKEN}"', 'token = "..."'), "create-device"),
    (lambda t: t.replace('priority = 10', 'priority = 10; psk2 = "x"'), "not valid TOML"),
    (lambda t: t + "\nwifi_country = 'GR'\n", "unknown setting"),
])
def test_invalid_toml_applies_nothing(env, edit, msg):
    env.toml.write_text(edit(env.toml.read_text()))
    original = env.toml.read_text()
    p = env.run()
    assert p.returncode == 1
    log = (env.boot / "mikethefreak-firstboot.log").read_text()
    assert "ERROR in mikethefreak.toml" in log and msg in log
    assert env.toml.read_text() == original and env.calls() == []
    assert env.needed()  # runs again next boot (so the error is logged again)


def test_check_mode_for_laptops(env, tmp_path):
    p = subprocess.run([sys.executable, str(SETUP / "firstboot.py"), "--root", str(env.root), "--check",
                        str(env.toml)], capture_output=True, text=True)
    assert p.returncode == 0 and "2 Wi-Fi" in p.stdout


def test_untouched_template_is_rejected_with_clear_messages(env):
    env.toml.write_text(EXAMPLE)  # what the image ships: placeholders not filled in
    p = env.run()
    assert p.returncode == 1 and "tskey-" in (env.boot / "mikethefreak-firstboot.log").read_text()
    env.toml.write_text(EXAMPLE.replace("tskey-auth-...", AUTHKEY))
    assert env.run().returncode == 1 and "create-device" in (env.boot / "mikethefreak-firstboot.log").read_text()
    assert env.calls() == []


def test_example_toml_matches_spec_shape():
    d = tomllib.loads(EXAMPLE)
    assert set(d) == {"hostname", "timezone", "wifi", "tailscale", "server", "obd", "ssh"}
    assert d["server"]["ingest_port"] == 8081 and d["obd"]["pin"] == "1234"


def test_ssh_key_installs_and_enables_openssh(env):
    key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExampleKeyOnlyForTests mike@laptop"
    env.toml.write_text(env.toml.read_text().replace('authorized_key = ""', f'authorized_key = "{key}"'))
    assert env.run().returncode == 0
    ak = env.root / "home/mtf/.ssh/authorized_keys"
    assert ak.read_text() == key + "\n" and oct(ak.stat().st_mode & 0o777) == "0o600"
    assert "systemctl enable ssh" in env.calls()


def test_mtf_maint_round_trip_keeps_cmdline_and_exit_codes(env):
    e = {**os.environ, "PATH": f"{env.bin}:{os.environ['PATH']}", "FB_LOG": str(env.state / "log"),
         "FB_STATE": str(env.state), "MTF_DATA": str(env.root / "data"), "MTF_BOOT": str(env.boot)}

    def maint(*a):
        return subprocess.run([str(env.bin / "mtf-maint"), *a], capture_output=True, text=True, env=e).returncode
    assert maint("ro") == 10 and env.overlay_configured()          # root is ext4: reboot needed
    assert maint("ro") == 10 and env.cmdline().count("overlayroot=tmpfs:recurse=0") == 1  # idempotent
    overlay_on(env)
    assert maint("ro") == 0
    assert maint("rw") == 10 and not env.overlay_configured()
    assert (env.root / "data/mtf/maintenance").read_text().strip() == "manual"
    # a foreign overlay argument (e.g. raspi-config's plain form) is replaced, never kept
    (env.boot / "cmdline.txt").write_text(env.cmdline_orig + " overlayroot=tmpfs\n")
    assert maint("ro") == 0 and env.overlay_configured()


def test_later_wifi_change_scrubs_even_if_boot_was_read_only(env):
    assert env.run().returncode == 0
    overlay_on(env)
    env.toml.write_text(env.toml.read_text().replace('psk = "applied"\npriority = 20',
                                                     'psk = "new-home-pass-1"\npriority = 20'))
    env.boot.chmod(0o555)  # /boot/firmware mounted read-only
    try:
        # precondition: the directory really is unwritable (not true for root; see DECISIONS D-018)
        with pytest.raises(PermissionError, match="ermission"):
            (env.boot / "probe").write_text("x")
        p = env.run()
    finally:
        env.boot.chmod(0o755)
    assert p.returncode == 0, p.stdout
    assert "new-home-pass-1" not in env.toml.read_text()
    assert any(c.startswith("mount -o remount,rw") for c in env.calls())
    assert "remounting it read-write" in (env.boot / "mikethefreak-firstboot.log").read_text()
