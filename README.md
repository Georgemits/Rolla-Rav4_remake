<p align="center">
  <img src="docs/assets/banner.svg" alt="mikethefreak's Corolla: OBD-II telemetry" width="100%">
</p>

<p align="center">
  <a href="https://github.com/YiannisRavasopoulos/Rolla/actions/workflows/ci.yml"><img src="https://github.com/YiannisRavasopoulos/Rolla/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/YiannisRavasopoulos/Rolla/releases/latest"><img src="https://img.shields.io/github/v/release/YiannisRavasopoulos/Rolla?color=b07cff&label=release" alt="Release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-8b98a7" alt="MIT"></a>
  <img src="https://img.shields.io/badge/Raspberry%20Pi-4%20%7C%205-c51a4a?logo=raspberrypi&logoColor=white" alt="Raspberry Pi 4 | 5">
  <img src="https://img.shields.io/badge/only-Tailscale-242424?logo=tailscale&logoColor=white" alt="only Tailscale">
</p>

OBD-II telemetry for mikethefreak's **Toyota Corolla 1.4 VVT-i (2000)**.

A Raspberry Pi in the car reads the engine computer through an ELM327 Bluetooth adapter (Vgate iCar2).
It keeps the data safe even if the power is cut suddenly, and sends it over Tailscale to a
server at home. There it is stored in PostgreSQL/TimescaleDB, split into trips and shown in
a web app (PWA) for the phone. Each trip is checked against rules (coolant, fuel trims, charging,
trouble codes, etc.) and, when something changes, a notification arrives on the phone.

Nothing is exposed to the internet or the LAN: everything goes only through the tailnet.

<p align="center">
  <img src="docs/screenshots/live.png" width="19%" alt="Live">
  <img src="docs/screenshots/trips.png" width="19%" alt="Trips">
  <img src="docs/screenshots/trip.png" width="19%" alt="Trip">
  <img src="docs/screenshots/health.png" width="19%" alt="Health">
  <img src="docs/screenshots/settings.png" width="19%" alt="Settings">
</p>
<p align="center"><sub>Live · Trips · One trip · Health · Settings</sub></p>

## What it does

- **Live:** RPM and speed on gauges, temperatures, voltage, load and fuel trims, with small charts.
- **Διαδρομές** (Trips): split automatically. For each one: distance, duration, estimated fuel use, speed/RPM chart.
- **Υγεία** (Health): 7 checks per trip, compared with the history of the same car, and active trouble codes.
- **Σύστημα** (System; inside Υγεία, read-only): server, Pi and recent errors, with the command that fixes each one on the server.
- **Notifications** on the phone (ntfy, optionally Telegram), only when something changes.
- **Ρυθμίσεις** (Settings): notification limits, fuel fill-ups that calibrate fuel use, app colour.
- **Built for the car:** read-only system on the Pi, buffer safe against power cuts, works without a clock or network too.
- **Optional:** Grafana, HTTPS inside the tailnet.

## How it fits together

```mermaid
flowchart LR
  ecu["Corolla ECU<br/>K-line"] --- obd["ELM327<br/>Bluetooth"]
  obd -- RFCOMM --> pi["Raspberry Pi<br/>mtf-node + SQLite"]
  pi -- "Tailscale · :8081" --> web["Caddy"]
  subgraph server["Server at home (docker compose)"]
    web --> api["api (FastAPI)"] --> db[("TimescaleDB")]
    worker["worker<br/>trips · rules"] --> db
    worker --> ntfy["ntfy"]
  end
  phone["Phone (PWA)"] -- "Tailscale · :8080" --> web
  ntfy -. notifications .-> phone
```

More in [ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Where to start

| I want to… | Read |
|---|---|
| see what I need to buy | [QUICKSTART: What you need](docs/QUICKSTART.md#what-you-need) |
| set up the whole system quickly | [docs/QUICKSTART.md](docs/QUICKSTART.md) |
| prepare the Pi's SD card | [docs/INSTALL_PI.md](docs/INSTALL_PI.md) |
| fit the Pi in the car | [docs/INSTALL_CAR.md](docs/INSTALL_CAR.md) |
| fix a problem | `make doctor`, then [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) |
| run the tests / the simulators | [docs/TESTING.md](docs/TESTING.md) |
| understand how it is built | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) |
| change it (new PID, rule, card, colour, HTTPS, Grafana) | [docs/CUSTOMIZE.md](docs/CUSTOMIZE.md) |
| see why the choices were made | [docs/DECISIONS.md](docs/DECISIONS.md) |

Want to see the app before setting anything up? After `make up`, open `http://<server>:8080/?demo=1`:
it runs on simulator data, no car needed.

## Layout

```
node/     service on the Pi (Python, asyncio) + image (pi-gen)
server/   docker compose: db, api, worker, web (Caddy + PWA), ntfy, grafana
sim/      simulators: ELM327 emulator, driving model, fake node (not shipped to the Pi)
tests/    end-to-end scenarios
docs/     guides, architecture, data contract (JSON Schema)
```

All commands go through the `Makefile` (`make help`). The version lives only in the `VERSION` file.
Changes per release are in [CHANGELOG.md](CHANGELOG.md).

## License

[MIT](LICENSE): change it, share it, make it your own.
