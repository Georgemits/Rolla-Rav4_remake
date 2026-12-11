#!/bin/bash
# Installs the mikethefreak node on Raspberry Pi OS Lite (Bookworm, arm64), as root.
# Used by the image build (pi-gen stage, inside the image chroot) and for a manual install on
# an already running Pi OS. It is the ONLY place that knows how the node is installed.
#
#   sudo node/setup/setup-pi.sh [--src REPO_DIR] [--chroot]
#
# --src     repo checkout (default: the one this script lives in); its node/ and VERSION are used
# --chroot  building an image: enable units but do not start or reload anything
#
# What it does: apt packages (Python venv tools, BlueZ, chrony, NetworkManager, parted), the
# Tailscale apt repo + tailscale, the node in /opt/mtf-node/venv, systemd units, /data in fstab
# with persistent dirs symlinked into it, read-only-root tooling, boot config (no root resize,
# optional DS3231 RTC), and the mikethefreak.toml template on the boot partition.
set -euo pipefail
SRC="$(cd "$(dirname "$0")/../.." && pwd)"
CHROOT=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --src) SRC="$(cd "$2" && pwd)"; shift 2;;
    --chroot) CHROOT=1; shift;;
    *) echo "unknown option $1" >&2; exit 2;;
  esac
done
[[ $EUID -eq 0 ]] || { echo "run as root (sudo)" >&2; exit 1; }
[[ -f "$SRC/VERSION" && -d "$SRC/node/mtf_node" ]] || { echo "$SRC is not a mikethefreak checkout" >&2; exit 1; }
BOOT=/boot/firmware
OPT=/opt/mtf-node
export DEBIAN_FRONTEND=noninteractive
say() { echo "==> $*"; }

say "packages"
apt-get update -q
apt-get install -y -q --no-install-recommends \
  python3 python3-venv python3-setuptools python3-wheel \
  bluez chrony network-manager parted e2fsprogs rsync ca-certificates curl gnupg i2c-tools initramfs-tools
# The read-only root: overlayroot in the initramfs (from the Raspberry Pi repo; absent from plain
# Debian). mtf-maint switches it with the kernel argument overlayroot=tmpfs:recurse=0.
if apt-cache show overlayroot >/dev/null 2>&1; then
  apt-get install -y -q --no-install-recommends overlayroot
  # the initramfs must contain the overlayroot hook (Pi OS boots it via auto_initramfs=1)
  if [[ -n "$(ls /lib/modules/ 2>/dev/null)" ]]; then update-initramfs -u -k all; fi
  if [[ -f "$BOOT/config.txt" ]] && ! grep -q '^auto_initramfs=1' "$BOOT/config.txt"; then
    sed -i '1i auto_initramfs=1' "$BOOT/config.txt"
  fi
else
  echo "    (overlayroot not available here: not Raspberry Pi OS)"
fi

say "tailscale (official apt repo)"
. /etc/os-release
curl -fsSL "https://pkgs.tailscale.com/stable/debian/${VERSION_CODENAME}.noarmor.gpg" \
  -o /usr/share/keyrings/tailscale-archive-keyring.gpg
echo "deb [signed-by=/usr/share/keyrings/tailscale-archive-keyring.gpg] https://pkgs.tailscale.com/stable/debian ${VERSION_CODENAME} main" \
  > /etc/apt/sources.list.d/tailscale.list
apt-get update -q
apt-get install -y -q tailscale

say "node code in $OPT/venv"
mkdir -p "$OPT/src"
# -L: mtf_elm/*.py are symlinks to sim/elm327 in the repo; install real files.
rsync -rlptL --delete --exclude __pycache__ --exclude tests --exclude '*.pyc' \
  "$SRC/node/mtf_node" "$SRC/node/mtf_elm" "$SRC/node/pyproject.toml" "$SRC/node/systemd" "$OPT/src/"
cp "$SRC/VERSION" "$OPT/src/mtf_node/VERSION"
[[ -x "$OPT/venv/bin/python" ]] || python3 -m venv --system-site-packages "$OPT/venv"
"$OPT/venv/bin/pip" install --quiet --no-index --no-build-isolation --no-deps --force-reinstall "$OPT/src"
ln -sf "$OPT/venv/bin/mtf-node" /usr/local/bin/mtf-node

say "first boot, maintenance and helper commands"
install -m 0755 "$SRC/node/setup/firstboot.py" /usr/local/sbin/mtf-firstboot
install -m 0755 "$SRC/node/setup/mtf-maint" /usr/local/sbin/mtf-maint
install -m 0755 "$SRC/node/setup/enable-readonly.sh" /usr/local/sbin/mtf-enable-readonly
install -m 0755 "$SRC/node/setup/pair-obd.sh" /usr/local/sbin/mtf-pair-obd
install -m 0644 "$OPT/src/systemd/mtf-node.service" /etc/systemd/system/mtf-node.service
install -m 0644 "$SRC/node/setup/mtf-firstboot.service" /etc/systemd/system/mtf-firstboot.service

say "/data partition (created by mtf-firstboot) and persistent state on it"
mkdir -p /data
grep -q "LABEL=mtfdata" /etc/fstab || \
  echo "LABEL=mtfdata  /data  ext4  defaults,noatime,commit=5,nofail,x-systemd.device-timeout=10s  0  2" >> /etc/fstab
# Under the read-only root everything outside /data is lost at reboot: keep what must survive there.
persist() {  # persist PATH DATA_DIR MODE
  local path="$1" target="$2" mode="$3"
  if [[ -L "$path" ]]; then return; fi
  if [[ -d "$path" ]]; then rm -rf "$path"; fi   # image build: nothing worth keeping yet
  mkdir -p "$(dirname "$path")"
  ln -s "$target" "$path"
  echo "    $path -> $target ($mode)"
}
persist /var/lib/tailscale /data/tailscale 0700
persist /etc/NetworkManager/system-connections /data/nm-connections 0700
persist /etc/mtf-node /data/mtf-node-etc 0700
# Services whose state lives on /data wait for it (the fstab line has nofail, which drops the
# usual local-fs ordering).
for svc in tailscaled NetworkManager; do
  mkdir -p "/etc/systemd/system/$svc.service.d"
  cat > "/etc/systemd/system/$svc.service.d/10-mtf-data.conf" <<'EOF'
# keeps its state on /data (the root filesystem is read-only)
[Unit]
RequiresMountsFor=/data
EOF
done

say "clock: step at any offset (no RTC: the first sync can be days off)"
if [[ -f /etc/chrony/chrony.conf ]]; then
  sed -i 's/^makestep .*/makestep 1 -1/' /etc/chrony/chrony.conf
  grep -q '^makestep' /etc/chrony/chrony.conf || echo "makestep 1 -1" >> /etc/chrony/chrony.conf
fi

say "services"
systemctl enable mtf-firstboot.service mtf-node.service bluetooth.service chrony.service \
  NetworkManager.service tailscaled.service
for unit in dphys-swapfile.service resize2fs_once.service; do  # no swap on SD; keep the image size
  systemctl disable "$unit" 2>/dev/null || true
done
systemctl mask systemd-networkd-wait-online.service 2>/dev/null || true

if [[ -d "$BOOT" ]]; then
  say "boot partition"
  if [[ -f "$BOOT/cmdline.txt" ]]; then
    # No automatic root resize: the free space becomes /data (mtf-firstboot).
    sed -i 's# init=/usr/lib/raspberrypi-sys-mods/firstboot##' "$BOOT/cmdline.txt"
  fi
  if [[ -f "$BOOT/config.txt" ]] && ! grep -q "mikethefreak" "$BOOT/config.txt"; then
    cat >> "$BOOT/config.txt" <<'EOF'

[all]
# mikethefreak
# Pi 5: the on-board RTC works by itself (battery on J5 optional).
# Pi 4 with a DS3231 RTC module: remove the # from the next two lines.
#dtparam=i2c_arm=on
#dtoverlay=i2c-rtc,ds3231
EOF
  fi
  # the template the user fills in on a laptop (placeholders are rejected until replaced)
  [[ -f "$BOOT/mikethefreak.toml" ]] || cp "$SRC/node/mikethefreak.toml.example" "$BOOT/mikethefreak.toml"
fi

if [[ $CHROOT -eq 0 ]]; then
  systemctl daemon-reload
  echo "Installed. Fill in $BOOT/mikethefreak.toml and reboot (or run: sudo mtf-firstboot)."
fi
say "mikethefreak node $(cat "$SRC/VERSION") installed"
