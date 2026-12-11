"""S7 (image half): setup-pi.sh, the script the pi-gen stage runs inside the image, executed for real
in a pinned Debian Bookworm container (amd64 instead of arm64). Run twice: it must be idempotent."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
IMAGE = "debian:12.13-slim"

CHECK = r"""
set -e
mkdir -p /boot/firmware
echo "console=serial0,115200 console=tty1 root=PARTUUID=abcd-02 rootfstype=ext4 fsck.repair=yes rootwait quiet init=/usr/lib/raspberrypi-sys-mods/firstboot" > /boot/firmware/cmdline.txt
printf '[all]\ndtparam=audio=on\n' > /boot/firmware/config.txt
mkdir -p /etc/NetworkManager/system-connections
/src/node/setup/setup-pi.sh --src /src --chroot > /tmp/run1.log 2>&1 || { tail -40 /tmp/run1.log; exit 1; }
/src/node/setup/setup-pi.sh --src /src --chroot > /tmp/run2.log 2>&1 || { tail -40 /tmp/run2.log; exit 1; }
python3 - <<'PY'
import json, os, subprocess, glob
def sh(c): return subprocess.run(c, shell=True, capture_output=True, text=True)
wants = sorted(os.path.basename(p) for p in glob.glob("/etc/systemd/system/multi-user.target.wants/*"))
out = {
  "version": sh("/usr/local/bin/mtf-node version").stdout.strip(),
  "unit_exec": [l for l in open("/etc/systemd/system/mtf-node.service") if l.startswith("ExecStart")][0].strip(),
  "wants": wants,
  "fstab": [l.strip() for l in open("/etc/fstab") if "mtfdata" in l],
  "links": {p: os.readlink(p) for p in ("/var/lib/tailscale", "/etc/NetworkManager/system-connections", "/etc/mtf-node")},
  "cmdline": open("/boot/firmware/cmdline.txt").read().strip(),
  "config_txt_marks": open("/boot/firmware/config.txt").read().count("# mikethefreak"),
  "toml_check": sh("/usr/local/sbin/mtf-firstboot --check /boot/firmware/mikethefreak.toml").stdout.strip(),
  "tailscale": sh("tailscale version").returncode,
  "makestep": [l.strip() for l in open("/etc/chrony/chrony.conf") if l.startswith("makestep")],
  "python": sh("python3 -c 'import sys; print(sys.version_info[:2])'").stdout.strip(),
  "node_import": sh("/opt/mtf-node/venv/bin/python -I -c 'import mtf_node.service, mtf_elm.protocol; print(mtf_elm.protocol.__file__)'").stdout.strip(),
  "maint": sh("ls -l /usr/local/sbin/").stdout,
  "fstab_lines": sum(1 for l in open("/etc/fstab") if "mtfdata" in l),
  "overlayroot": sh("dpkg-query -W -f='${Status}' overlayroot").stdout,
  "overlayroot_recurse_supported": "recurse" in open("/usr/share/initramfs-tools/scripts/init-bottom/overlayroot").read(),
  "dropins": {svc: "RequiresMountsFor=/data" in open(f"/etc/systemd/system/{svc}.service.d/10-mtf-data.conf").read()
              for svc in ("tailscaled", "NetworkManager")},
}
print("RESULT" + json.dumps(out))
PY
"""


def test_setup_pi_installs_the_node_on_bookworm():
    p = subprocess.run(["docker", "run", "--rm", "-v", f"{ROOT}:/src:ro", IMAGE, "bash", "-c", CHECK],
                       capture_output=True, text=True, timeout=1500)
    assert p.returncode == 0, p.stdout[-4000:] + p.stderr[-2000:]
    r = json.loads(p.stdout.split("RESULT", 1)[1])
    assert r["python"] == "(3, 11)"                     # Bookworm's Python runs the node and firstboot
    assert r["version"] == (ROOT / "VERSION").read_text().strip()
    assert r["unit_exec"] == "ExecStart=/opt/mtf-node/venv/bin/mtf-node run --config /etc/mtf-node/config.toml"
    for unit in ("mtf-node.service", "mtf-firstboot.service", "tailscaled.service", "chrony.service",
                 "NetworkManager.service"):
        assert unit in r["wants"], r["wants"]
    assert r["fstab_lines"] == 1 and "/data  ext4" in r["fstab"][0] and "nofail" in r["fstab"][0]
    assert r["links"] == {"/var/lib/tailscale": "/data/tailscale",
                          "/etc/NetworkManager/system-connections": "/data/nm-connections",
                          "/etc/mtf-node": "/data/mtf-node-etc"}
    assert "init=" not in r["cmdline"] and "root=PARTUUID=abcd-02" in r["cmdline"]
    assert r["config_txt_marks"] == 1                   # idempotent: added once
    assert r["toml_check"].startswith("ERROR") and "tskey-" in r["toml_check"]  # template awaits the user
    assert r["tailscale"] == 0 and r["makestep"] == ["makestep 1 -1"]
    assert r["node_import"].startswith("/opt/mtf-node/venv/")
    for tool in ("mtf-firstboot", "mtf-maint", "mtf-enable-readonly", "mtf-pair-obd"):
        assert tool in r["maint"]
    # overlayroot (Debian ships it too) is installed and its init script knows the recurse option
    assert r["overlayroot"] == "install ok installed" and r["overlayroot_recurse_supported"]
    assert r["dropins"] == {"tailscaled": True, "NetworkManager": True}
