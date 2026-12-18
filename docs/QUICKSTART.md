# Quick setup

One page, in order. For details: [INSTALL_PI](INSTALL_PI.md), [INSTALL_CAR](INSTALL_CAR.md), [TESTING](TESTING.md).
If something gets stuck: [TROUBLESHOOTING](TROUBLESHOOTING.md).

## What you need

| | What | Notes |
|---|---|---|
| ✅ | **Raspberry Pi 5 or 4** | any memory size; it detects the model by itself |
| ✅ | **Case with cooling** | small fan or heatsink case: in summer the car goes above 60 °C |
| ✅ | **microSD card 16 GB+** | good quality (A1/A2) |
| ✅ | **Vgate iCar2 Bluetooth** | ELM327, Bluetooth Classic (not the BLE/Wi-Fi version), PIN `1234` |
| ✅ | **USB-C cigarette-lighter charger** | at least 3 A / 15 W, ideally with PD, and a good cable |
| ✅ | **Server at home** | Linux with Docker, Docker Compose and Tailscale |
| ✅ | **Tailscale account** | the free one is enough; the server, the Pi and the phone join the tailnet |
| ➕ | DS3231 clock | optional: correct time from the first moment ([INSTALL_PI §6](INSTALL_PI.md#6-ds3231-clock-optional)) |
| ➕ | RTC battery for Pi 5 | optional, on J5; same benefit as the DS3231 |

## Steps

All settings are written in **one** file, `deploy.toml`. From it, `make init` creates the
server settings and `make card` creates the file for the Pi's card.

**The order matters: first the server, then the card.** The Pi image is the same for everyone; the server's
name, the port and the Pi's token are put on the card by `make card`, and they exist only after the server is set up.

| Who | How it gets in | Port (default) | Token |
|---|---|---|---|
| The phone | with the Tailscale app | 8080 app, 8082 notifications | **no**: the app has no login, only tailnet devices can reach it |
| The Pi | with the card's auth key (`tag:car`) | 8081 only | yes, the device's own (written by `make card`) |

1. **Server**
   ```sh
   git clone https://github.com/YiannisRavasopoulos/Rolla.git mikethefreak-telemetry && cd mikethefreak-telemetry
   cp deploy.example.toml deploy.toml && chmod 600 deploy.toml
   ```
   Open `deploy.toml` and fill in: `[server] name` (the server's name on the tailnet) and the Wi-Fi
   networks in `[[car.wifi]]` (phone hotspot and home). The rest have sensible defaults.
   If you want ports other than 8080/8081/8082 (`ui_port`, `ingest_port`, `ntfy_port`), change them **now**:
   the Pi's port is written to the card, and if it changes later the card needs fixing (see below).
   Leave `tailscale_authkey` empty for now (step 2).
   ```sh
   make init        # finds the Tailscale IP, writes server/.env from deploy.toml, creates passwords
   make up          # builds and starts the containers, waits until they are healthy
   ```
   `make init` asks before installing two small things in systemd: the drop-in that makes Docker
   start after Tailscale, and the check every 5 minutes that the app shows under **Υγεία → Σύστημα** (Health → System).
   Answer "yes" to both. The ports open only on the server's Tailscale address, never on the LAN or the internet.

2. **Tailscale (admin console)**
   - *Access controls:* paste the contents of `server/tailscale/acl.example.hujson`. If the default
     "everyone to everyone" rule is there, narrow it, otherwise the ACL protects nothing.
     The Pi gets the tag `tag:car` and can reach only port 8081 on the server.
   - *Settings → Keys → Generate auth key:* **Pre-approved**, **not** Reusable, with tag `tag:car`.
     Put it in `deploy.toml` (`tailscale_authkey`). It expires, so create it shortly before step 3.

3. **The Pi's card**
   - Download `mikethefreak-pi-v<version>.img.xz` from the GitHub release and write it to the card with
     Raspberry Pi Imager (*Use custom*). When it asks about OS customisation settings,
     press **No**.
   - Take the card out and put it back into the computer. The `bootfs` drive appears:
     ```sh
     make card BOOT=/media/$USER/bootfs
     ```
     It checks every value the way the Pi will check it, creates the device on the server (token) and writes
     `mikethefreak.toml` to the card. Then it deletes the authkey from `deploy.toml`: it is used once.
   - If the card goes into a different computer than the server: `make card OUT=mikethefreak.toml` on the server,
     and copy the file to `bootfs`. By hand, without `make card`: [INSTALL_PI §3](INSTALL_PI.md#3-the-mikethefreaktoml-file).
   - Safely eject, and the card goes into the Pi. On the first boot the keys become `"applied"`.

4. **Car**
   - Follow [INSTALL_CAR](INSTALL_CAR.md). Plug the adapter into the OBD port and turn the key to ON.
   - Wait about 1 minute for the first boot and the Bluetooth pairing. Then, from
     a laptop with Tailscale (from the iPhone: [INSTALL_CAR §6](INSTALL_CAR.md#6-first-drive)):
     ```sh
     tailscale ssh mtf@mikethefreak-pi mtf-node status
     ```
     You want `OBD : connected` and `State : OK` (until the clock syncs it may show
     `ATTENTION` with "clock not synced": that is normal).
   - On the server, `make doctor` checks everything with ✅/❌: Tailscale, containers, ports, when the Pi last
     sent data, disk, backup. For each ❌ it tells you what to do.

5. **Phone**
   - Install the **Tailscale** app and join the same tailnet as the server.
   - With Tailscale on, open `http://<server>:8080` in Safari (`<server>` = the `[server] name`,
     or the server's Tailscale IP `100.x.y.z`). It does not ask for a password.
   - Under **Υγεία → Σύστημα** you see the server and the Pi with ✅/❌, no SSH needed.
   - Share → "Add to Home Screen". The app now opens like a normal app.
   - Optional: notifications with the ntfy app, subscribe to `http://<server>:8082/corolla`.
   - If you see "Δεν βρίσκω τον server. Είναι ανοιχτό το Tailscale;" (Can't find the server. Is Tailscale on?), open Tailscale and try again.
   - To see the app without a car: `http://<server>:8080/?demo=1`.

## If you change something on the server later

The Pi does not pick up changes from the server by itself. No new image is needed: you fix
`mikethefreak.toml` on the card (on the computer) and the Pi applies it on the next boot.
Nothing is lost in the meantime: the data stays on the Pi and uploads as soon as it is fixed.

| Change | What you do |
|---|---|
| the Pi's port (`ingest_port`) or the server's name | same change in the card's `[server] ingest_port` / `host`, and in the Tailscale ACL (`tag:car` → new port) |
| new token, or server set up from scratch | `make card BOOT=…` again (it asks, then writes a new token) |
| the app's port (`ui_port`) | nothing on the Pi; on the phone the new address, and "Add to Home Screen" again |

> ⚠️ Don't use the app while driving. The data is recorded anyway; look at it when you stop.
