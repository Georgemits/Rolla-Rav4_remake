# Changes

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versions follow
[SemVer](https://semver.org/): `0.1.x` = first complete version, `0.2.x` and later = additions via `make update` / `make deploy-node`.

## [Unreleased]

### Docs
- All guides, the README and the CHANGELOG are in English. The app itself stays in Greek; the guides give
  its screen labels in Greek with the English next to them.
- The comments in `deploy.example.toml` and `node/mikethefreak.toml.example` are in English, and so are their
  example Wi-Fi values (`Mike's iPhone`, `hotspot-password`). `make card` still refuses the old Greek example passwords.
- QUICKSTART: the order (server first, then the card), who needs a token, and what to do on the Pi's card when
  something changes on the server later.

### App
- Ρυθμίσεις (Settings), with no device yet: points to `make card` (QUICKSTART, step 3) instead of `create-device.sh`.

## [0.5.0] - 2026-12-11

### App
- **Υγεία → Σύστημα** (Health → System), read-only: the server (Tailscale, containers, ports, disk, backup),
  trip processing, the latest status of each Pi (adapter, clock, buffer, problems, version) and
  recent errors (rejected uploads, failed notifications). For each problem it shows the command
  that fixes it on the server. Nothing can be changed from the app.

### Server
- `make init` installs (after asking) a systemd timer that runs `make doctor` every 5 minutes. The api
  reads its report from a read-only mount. It has no access to Docker or the host.
- New `POST /ingest/status` on the Pi's port, and a new `events` table (migration 007).

### Pi
- Sends its status (what `mtf-node status` shows) once a minute and right away when a problem
  changes. If the server is older, it asks again every 15 minutes, and the data is not affected.

### Documentation
- The example migrations in CUSTOMIZE now start at 100, so they do not clash with the project's next ones.

Upgrade from 0.4.0, in this order: `make init` (creates `status/` and asks about the timer), `make update`
(migration 007), and then `make deploy-node HOST=mikethefreak-pi`. A Pi that has not been upgraded keeps
sending data normally; it just does not send its status.

## [0.4.0] - 2026-12-11

### Setup
- **One settings file, `deploy.toml`** (template: `deploy.example.toml`): server name, ports, ntfy,
  Telegram, HTTPS, Grafana, and for the Pi Wi-Fi, authkey, PIN. `make init` writes `server/.env` from it
  and asks before changing values that already exist. Without `deploy.toml` everything works as before.
- **`make card BOOT=…/bootfs`**: writes `mikethefreak.toml` to the card with values from `deploy.toml`.
  It first checks them with the same code the Pi uses to check them, and then creates the device token.
  At the end it removes the authkey from `deploy.toml`. You no longer need to copy tokens by hand.
- **`make doctor`**: checks the whole system (Tailscale, containers, ports, when the Pi last sent and with which
  version, disk, backup) and shows the fix for each problem. With `PI=<name>` it also asks the Pi itself.

### Documentation
- QUICKSTART follows the new order. In TROUBLESHOOTING the first step is `make doctor`.
- Tailscale auth keys expire: a note in INSTALL_PI and TROUBLESHOOTING. Disclaimer in the README.

Upgrade from 0.3.0: `make update`. There is no migration and the Pi code did not change.

## [0.3.0] - 2026-12-11

### App
- **Ρυθμίσεις → Εμφάνιση** (Settings → Appearance): you choose the app's colour (purple, blue, teal, pink, silver). It is stored
  on the server, so it is the same on all devices. The gauges and charts use it too.
  Upgrade: `make update` (new migration 006, adds only one table). The Pi does not change: a Pi on 0.2.0
  keeps working without `make deploy-node`.

### Fixes
- The Pi image is now built on GitHub and attached to the release (first version with a ready-made image).
- `make init` no longer fails at random with "image … not found in compose config".

### Documentation
- New README with pictures of all screens and a diagram of the system.
- Shopping list in QUICKSTART, and a [TROUBLESHOOTING](docs/TROUBLESHOOTING.md) with all the fixes in one place.
- MIT licence.

## [0.2.0] - 2026-12-10

### Rules and notifications
- Each finished trip is evaluated with 7 rules: warm-up, coolant temperature, fuel trims,
  idle, charging, stuck sensors, trouble codes. The limits are also compared with the history of
  the same car.
- A notification on the phone (ntfy) only when a rule's state changes, and one when it recovers.
  Telegram is optional.

### App
- **Υγεία** (Health): the checks of the last trip, the active trouble codes, LTFT per week.
- **Ρυθμίσεις**: notification limits with value checks, logging fuel fill-ups (they calibrate the
  consumption estimate), the devices.

### Optional
- **Grafana** (`COMPOSE_PROFILES=grafana`): a ready-made dashboard with rpm, temperatures, battery, trims,
  trips and notifications.
- **HTTPS** inside the tailnet (`MTF_HTTPS=1`, `make https-ca`): the app also works offline on the
  iPhone. No public certificates.
- The ELM327 emulator can act as the adapter over Bluetooth (`--rfcomm --bt-name OBDII`) for
  test H2 with the Pi.

### Documentation
- `docs/ARCHITECTURE.md` (diagrams: architecture, node loop, batch flow, data model) and
  `docs/CUSTOMIZE.md` (new PID, rule, card, notification channel, HTTPS, Grafana, database maintenance, ESP32).

### Upgrade from 0.1.0
- Server: `git pull`, `make update` (migrations run on their own, the data stays).
- Pi: `make deploy-node HOST=mikethefreak-pi`.

## [0.1.0] - 2026-12-10

First version (MVP): from the Corolla's OBD adapter to the app on the phone.

### Raspberry Pi (`node/`)
- `mtf-node` service: connects to the Vgate iCar2 over Bluetooth with automatic pairing (PIN 1234), reads
  about 4 times per second over K-line (ISO 9141-2): rpm, speed, coolant, intake air,
  throttle, load, MAP, fuel trims, voltage, trouble codes.
- Samples are written to the card first (SQLite, survives a sudden power cut) and are uploaded to the
  server when there is a network; no losses and no duplicates.
- Correct times without a clock: samples from before the sync are fixed automatically.
- `mtf-node status`: one look at the OBD link, samples, buffer, upload, clock.
- Image for Raspberry Pi 4/5 (Raspberry Pi OS Bookworm): settings from `mikethefreak.toml` on the boot
  partition (Wi-Fi, Tailscale, server), secrets are removed as soon as they are applied, read-only
  system with the data on a separate `/data` partition.

### Server (`server/`)
- `docker compose`: PostgreSQL/TimescaleDB, api, worker, Caddy (app + API on 8080, data upload only
  on 8081), ntfy (8082), optional Grafana. All ports only on the Tailscale address.
- `make init`, `make up`, `make update` (keeps the database), backups (`backup.sh`/`restore.sh`),
  device tokens (`create-device.sh`, `rotate-token.sh`), example ACL for Tailscale.
- Splitting into trips, distance, duration, idle and consumption estimate.

### App (PWA)
- **Live**: rpm gauge (red from 6,200) and speed gauge, cards with small charts, trip duration and
  distance.
- **Διαδρομές** (Trips): list and details with a speed and rpm chart.
- A message when the server is not available ("Δεν βρίσκω τον server. Είναι ανοιχτό το Tailscale;" (I can't find the server. Is Tailscale on?)),
  demo mode with `?demo=1`, install to the iPhone Home Screen.
- The **Υγεία** and **Ρυθμίσεις** screens come in 0.2.

### Tests and documentation
- Simulators (ELM327 emulator, driving model, fake node) and automated tests S0–S7 in GitHub CI.
- Guides in Greek: QUICKSTART, INSTALL_PI, INSTALL_CAR, TESTING (with the hardware tests H1–H3 with the Pi and the car).

### Known limitations
- The Pi image is built in GitHub Actions (`image.yml`) and has not yet been tested on a real Pi (H1).
- Trip evaluation and ntfy notifications come in 0.2.
