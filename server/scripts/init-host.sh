#!/usr/bin/env bash
# make init: prepare this host for the stack. Idempotent; safe to re-run.
#  1. TS_BIND_IP from `tailscale ip -4` (fails clearly if Tailscale is down)
#  2. server/.env from .env.example, secrets generated once, mode 600; the values in deploy.toml
#     ([server], [notify]) written into it by scripts/deploy.py (asks before changing existing values)
#  3. ${DATA_DIR}/{pgdata,grafana,ntfy,caddy,backups,status} owned by the user each container runs as
#     (found by running `id` inside each pinned image); status/ belongs to this user (make doctor writes it)
#  4. systemd drop-in so Docker starts after tailscaled has an IP: only after confirmation or --yes
#  5. systemd timer running `make doctor` every 5 min for the app's system view: confirmation or --yes
#
# Usage: server/scripts/init-host.sh [--yes] [--no-dropin] [--no-timer] [--data-dir DIR]
# Env: TS_BIND_IP (skip the tailscale lookup, e.g. 127.0.0.1 in tests), MTF_ENV_FILE,
#      MTF_DEPLOY_FILE (default <repo>/deploy.toml; none: .env is edited by hand as before),
#      MTF_DROPIN_DIR / MTF_UNIT_DIR / MTF_SYSTEMCTL (tests install the drop-in and timer into a temp dir)
set -euo pipefail
. "$(dirname "$0")/lib.sh"

YES=0; DROPIN=1; TIMER=1; DATA_DIR_ARG=""
while [ $# -gt 0 ]; do
  case "$1" in
    --yes|-y) YES=1 ;;
    --no-dropin) DROPIN=0 ;;
    --no-timer) TIMER=0 ;;
    --data-dir) DATA_DIR_ARG="$2"; shift ;;
    -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
    *) die "unknown option $1" ;;
  esac
  shift
done

SUDO=""
[ "$(id -u)" -eq 0 ] || SUDO="sudo"
command -v docker >/dev/null || die "docker is not installed"

# 1. Tailscale IPv4 ---------------------------------------------------------------
if [ -z "${TS_BIND_IP:-}" ]; then
  command -v tailscale >/dev/null || die "tailscale is not installed on this host (Tailscale runs on the host)"
  TS_BIND_IP="$(tailscale ip -4 2>/dev/null | head -n1 || true)"
  [ -n "$TS_BIND_IP" ] || die "tailscale has no IPv4 address: is it up? Run 'sudo tailscale up' and retry"
fi
case "$TS_BIND_IP" in 0.0.0.0|"") die "TS_BIND_IP must be a specific address, never 0.0.0.0" ;; esac
echo "TS_BIND_IP=$TS_BIND_IP"

# 2. .env ---------------------------------------------------------------------------
FRESH=0
if [ ! -f "$MTF_ENV_FILE" ]; then
  cp "$SERVER_DIR/.env.example" "$MTF_ENV_FILE"
  echo "created $MTF_ENV_FILE"
  FRESH=1
fi
chmod 600 "$MTF_ENV_FILE"

DEPLOY_FILE="${MTF_DEPLOY_FILE:-$SERVER_DIR/../deploy.toml}"
if [ -f "$DEPLOY_FILE" ]; then
  flags=()
  [ "$FRESH" -eq 1 ] && flags+=(--fresh)
  [ "$YES" -eq 1 ] && flags+=(--yes)
  MTF_DEPLOY_FILE="$DEPLOY_FILE" python3 "$SERVER_DIR/../scripts/deploy.py" env --env-file "$MTF_ENV_FILE" "${flags[@]}" \
    || die "deploy.toml was not applied (see above)"
else
  echo "no deploy.toml: using $MTF_ENV_FILE as it is (cp deploy.example.toml deploy.toml to set everything in one file)"
fi

set_env() {  # set_env KEY VALUE: replace or append, keeps everything else
  local key="$1" val="$2" tmp
  tmp="$(mktemp)"
  if grep -q "^$key=" "$MTF_ENV_FILE"; then
    awk -v k="$key" -v v="$val" 'BEGIN{FS=OFS="="} $1==k {print k "=" v; next} {print}' "$MTF_ENV_FILE" > "$tmp"
  else
    cat "$MTF_ENV_FILE" > "$tmp"; echo "$key=$val" >> "$tmp"
  fi
  cat "$tmp" > "$MTF_ENV_FILE"; rm -f "$tmp"
}
gen_secret() { openssl rand -hex 24 2>/dev/null || python3 -c 'import secrets;print(secrets.token_hex(24))'; }

set_env TS_BIND_IP "$TS_BIND_IP"
[ -n "$DATA_DIR_ARG" ] && set_env DATA_DIR "$DATA_DIR_ARG"
for key in POSTGRES_PASSWORD GRAFANA_ADMIN_PASSWORD; do
  cur="$(env_get "$key")"
  if [ -z "$cur" ] || [ "$cur" = "change-me" ]; then
    set_env "$key" "$(gen_secret)"
    echo "generated $key"
  fi
done
DATA_DIR="$(env_get DATA_DIR)"
[ -n "$DATA_DIR" ] || die "DATA_DIR is empty in $MTF_ENV_FILE"

# 3. data directory with the right owners ---------------------------------------------
# Read the whole list first: `compose ... | grep -m1` under pipefail fails at random when grep exits
# early and compose gets SIGPIPE.
IMAGES="$(compose --profile grafana config --images)" || die "docker compose config failed"
image_of() { grep -m1 -- "$1" <<<"$IMAGES" || die "image $1 not found in compose config"; }
uid_gid() {  # uid_gid IMAGE [USER] → "uid:gid" of USER (default: the image's user)
  local img="$1" user="${2:-}"
  docker image inspect "$img" >/dev/null 2>&1 || docker pull -q "$img" >/dev/null
  if [ -n "$user" ]; then
    echo "$(docker run --rm --entrypoint id "$img" -u "$user"):$(docker run --rm --entrypoint id "$img" -g "$user")"
  else
    echo "$(docker run --rm --entrypoint id "$img" -u):$(docker run --rm --entrypoint id "$img" -g)"
  fi
}
DB_IMG="$(image_of timescale/timescaledb)"
GRAFANA_IMG="$(image_of grafana/grafana)"
NTFY_IMG="$(image_of binwiederhier/ntfy)"
CADDY_IMG="$(sed -n 's/^FROM //p' "$SERVER_DIR/web/Dockerfile" | tail -n1)"

$SUDO mkdir -p "$DATA_DIR"/{pgdata,grafana,ntfy,caddy,backups,status}
own() { $SUDO chown "$2" "$DATA_DIR/$1"; echo "$DATA_DIR/$1 → $2"; }
own pgdata "$(uid_gid "$DB_IMG" postgres)"
own grafana "$(uid_gid "$GRAFANA_IMG")"
own ntfy "$(uid_gid "$NTFY_IMG")"
own caddy "$(uid_gid "$CADDY_IMG")"
own backups "$(id -u):$(id -g)"
own status "$(id -u):$(id -g)"
$SUDO chmod 755 "$DATA_DIR/status"
$SUDO chmod 700 "$DATA_DIR/pgdata"

# 4. docker-after-tailscale drop-in -------------------------------------------------
if [ "$DROPIN" -eq 1 ]; then
  target="${MTF_DROPIN_DIR:-/etc/systemd/system/docker.service.d}/10-after-tailscale.conf"
  SYSTEMCTL="${MTF_SYSTEMCTL:-systemctl}"
  if [ -f "$target" ] && cmp -s "$target" "$SERVER_DIR/tailscale/docker-after-tailscale.conf"; then
    echo "drop-in already installed: $target"
  else
    ans="n"
    if [ "$YES" -eq 1 ]; then ans="y"; else
      read -r -p "Install $target so Docker starts after Tailscale has an IP? [y/N] " ans || true
    fi
    if [ "$ans" = "y" ] || [ "$ans" = "Y" ]; then
      $SUDO install -D -m 644 "$SERVER_DIR/tailscale/docker-after-tailscale.conf" "$target"
      $SUDO "$SYSTEMCTL" daemon-reload
      echo "installed $target"
    else
      echo "skipped the drop-in (without it, after a reboot Docker may start before Tailscale and the ports cannot bind)"
    fi
  fi
fi
# 5. make doctor every 5 minutes (Υγεία → Σύστημα) -------------------------------------
if [ "$TIMER" -eq 1 ]; then
  unit_dir="${MTF_UNIT_DIR:-/etc/systemd/system}"
  SYSTEMCTL="${MTF_SYSTEMCTL:-systemctl}"
  REPO="$(cd "$SERVER_DIR/.." && pwd)"
  tmp="$(mktemp -d)"
  for u in mtf-doctor.service mtf-doctor.timer; do
    sed -e "s|@USER@|$(id -un)|g" -e "s|@REPO@|$REPO|g" -e "s|@ENV_FILE@|$MTF_ENV_FILE|g" \
      "$SERVER_DIR/systemd/$u" > "$tmp/$u"
  done
  if cmp -s "$tmp/mtf-doctor.service" "$unit_dir/mtf-doctor.service" && cmp -s "$tmp/mtf-doctor.timer" "$unit_dir/mtf-doctor.timer"; then
    echo "doctor timer already installed: $unit_dir/mtf-doctor.timer"
  else
    ans="n"
    if [ "$YES" -eq 1 ]; then ans="y"; else
      read -r -p "Install $unit_dir/mtf-doctor.timer so the app can show the server's health (make doctor every 5 min)? [y/N] " ans || true
    fi
    if [ "$ans" = "y" ] || [ "$ans" = "Y" ]; then
      $SUDO install -D -m 644 "$tmp/mtf-doctor.service" "$unit_dir/mtf-doctor.service"
      $SUDO install -D -m 644 "$tmp/mtf-doctor.timer" "$unit_dir/mtf-doctor.timer"
      $SUDO "$SYSTEMCTL" daemon-reload
      $SUDO "$SYSTEMCTL" enable --now mtf-doctor.timer
      echo "installed $unit_dir/mtf-doctor.timer"
    else
      echo "skipped the doctor timer (the app then shows no server checks; make doctor still works by hand)"
    fi
  fi
  rm -rf "$tmp"
fi
echo "init done. Next: make up"
