# How it is built

A look at the parts of mikethefreak telemetry and at how a sample travels from the car to the
phone. File and function names are in English, as in the code. The decisions and the reasons
for them are in [DECISIONS.md](DECISIONS.md) (D-xxx).

## 1. The big picture

```mermaid
flowchart LR
  subgraph car["Corolla"]
    ecu["ECU<br/>K-line ISO 9141-2"]
    obd["Vgate iCar2<br/>ELM327, Bluetooth SPP"]
    ecu --- obd
  end
  subgraph pi["Raspberry Pi (node/)"]
    node["mtf-node<br/>sampler · clock · buffer · uplink"]
    sqlite[("SQLite buffer<br/>/data, crash-safe")]
    node --- sqlite
  end
  subgraph server["Server at home (server/, docker compose)"]
    caddy["web (Caddy)<br/>:8080 UI + /api · :8081 /ingest only"]
    api["api (FastAPI)"]
    db[("db<br/>PostgreSQL + TimescaleDB")]
    worker["worker<br/>trips · rules · calibration"]
    ntfy["ntfy :8082"]
    grafana["grafana :3000<br/>(optional)"]
    caddy --> api --> db
    worker --> db
    worker --> ntfy
    grafana --> db
  end
  phone["iPhone<br/>PWA + ntfy app"]
  obd -- "RFCOMM" --> node
  node -- "POST /ingest (tailnet, tag:car → :8081)" --> caddy
  phone -- "tailnet → :8080 (SSE /api/live)" --> caddy
  ntfy -- "notifications" --> phone
```

- **Network:** everything goes over Tailscale. The server opens ports **only** on its tailnet
  address (`TS_BIND_IP`). The Pi (`tag:car`) sees only 8081. Mike's devices see 8080,
  8082 and 3000. The rule is in `server/tailscale/acl.example.hujson`, and S5 checks that it holds.
- **One container, two sites:** 8080 serves the app and `/api`, while `/ingest` there answers 404.
  8081 serves only `POST /ingest`, `POST /ingest/status` (the Pi's status) and `GET /healthz`. The optional HTTPS adds a third site
  with the same routes as 8080 ([CUSTOMIZE](CUSTOMIZE.md#https)).
- **All state in one folder** (`DATA_DIR`, e.g. `/srv/mikethefreak`): `pgdata/`, `grafana/`,
  `ntfy/`, `caddy/`, `backups/`, `status/`. There are no named volumes.
- **Υγεία → Σύστημα (Health → System), read-only (D-027):** the api does not see the host (it has no docker socket). A
  systemd timer on the host runs `make doctor` every 5 minutes and writes `status/doctor.json`, which
  the api reads from a read-only mount. The Pi sends its status to `/ingest/status`, and the api and
  worker write recent problems to the `events` table. Everything is served by `GET /api/system`.

| Folder | What it is |
|---|---|
| `node/mtf_node/` | The service on the Pi: `transports.py` (RFCOMM/TCP/PTY), `elm.py` (ELM327 commands), `pairing.py`, `sampler.py`, `clock.py`, `buffer.py`, `uplink.py`, `report.py` (status to the server), `cli.py` (`mtf-node status`) |
| `node/mtf_elm/` | Symlinks to `sim/elm327/`: `protocol.py` (PID table, decoding, which PIDs are read often), and `driving_model.py` + `faults.py` for the node's synthetic source (D-016) |
| `node/setup/`, `node/image/` | `setup-pi.sh`, `firstboot.py`, the pi-gen stage for the ready-made image |
| `server/api/mtf_api/` | `main.py` (ingest, live SSE, trips, healthz), `vehicle.py` (rules, fuel, health, devices), `system.py` (Σύστημα), `migrate.py` |
| `server/worker/mtf_worker/` | `trips.py` + `segmentation.py` (trips), `rules.py` + `evaluate.py` (rules), `notify.py`, `calibration.py`, `fuel.py` |
| `server/db/migrations/` | SQL with directives in the header (`-- mtf: requires timescaledb`), applied by the api at start-up |
| `server/web/` | SvelteKit PWA (`src/routes/`, `src/lib/`), `Caddyfile`, `https.caddy` |
| `sim/` | ELM327 emulator, driving model, faults, fake node |
| `tests/` | contract, e2e (S1–S6 with real containers), image (S7), dist |

## 2. The node loop

`Node` (`service.py`) runs three things in parallel: the sampler, the uplink, and writing
`status.json`, which `mtf-node status` reads.

```mermaid
stateDiagram-v2
  state "no-ecu" as no_ecu
  [*] --> starting
  starting --> connecting: config OK
  connecting --> connected: ATZ, ATE0, ATL0, ATS0, ATH0, ATSP‹protocol›, ATAT1 and the ECU answers 0100
  connecting --> reconnecting: no adapter found or pairing failed
  connected --> no_ecu: NO DATA / UNABLE TO CONNECT (ignition off)
  no_ecu --> connected: the ECU answers again (new trip, new DTC read)
  connected --> reconnecting: the Bluetooth link dropped
  reconnecting --> connecting: backoff
```

The state names are the ones `mtf-node status` shows (`link=`).
`protocol` comes from the config: `0` (automatic, the default) or `3` (ISO 9141-2).

Inside `connected`, each cycle of `sampler.py`:
1. Reads the **fast** PIDs (`[sampler] fast_pids`, default from `FAST_PIDS`) (rpm, speed, throttle) every cycle and the **slow** ones (temperatures,
   trims, MAP, MAF, run time, `ATRV` voltage) every Nth cycle. K-line gives only 3–5
   answers per second.
2. Writes **one sample** to SQLite (`buffer.py`, WAL + `synchronous=FULL`): a power cut does not lose
   what has been written.
3. Reads the trouble codes (Mode 03) at the start of each trip and every `dtc_interval_s`. It never
   clears them (Mode 04): that is off by default.

**Clock (`clock.py`, D-017):** the Pi has no RTC. Until the time is synced (chrony), samples
are written with `synced = 0` and the monotonic time. Once synced, the offset
(wall − monotonic) is stored and the rows of the same boot get the correct time (rebase). Samples without a correct
time are never uploaded.

## 3. The path of a batch

```mermaid
sequenceDiagram
  autonumber
  participant S as sampler
  participant B as buffer (SQLite)
  participant U as uplink
  participant C as Caddy :8081
  participant A as api
  participant D as db
  participant W as worker
  participant P as PWA (SSE)
  S->>B: insert sample (ts, boot_id, synced)
  loop every 2–5 s
    U->>B: the newest (live) + a chunk of older ones (≤ 500)
    U->>C: POST /ingest, Bearer token
    C->>A: proxy
    A->>A: token → device, size limits, rate limit, ts check
    A->>D: INSERT … ON CONFLICT DO NOTHING (PK device_id, ts)
    A->>D: DTC: state changes (active / cleared)
    A-->>P: SSE event "sample" (new ones only)
    A-->>U: 200 {accepted, duplicates}
    U->>B: delete the confirmed rows
  end
  loop every MTF_WORKER_INTERVAL_S
    W->>D: new samples → trips (5′ gap or new boot_id)
    W->>D: finished trips → rule evaluation
    W->>W: rule state changed? → ntfy / Telegram
  end
```

- **Nothing is lost and nothing is doubled:** the Pi deletes rows only after a 200,
  and the server ignores what it already has (the PK is `(device_id, ts)`). A retry after an outage
  gives `duplicates`, not double data (S3).
- **422 / 413:** a batch that can never pass is quarantined on the Pi, so it does not block
  the queue (D-017).
- **Endpoints:** tried in order (first the MagicDNS name, then the tailnet IP), and if
  all fail, exponential backoff follows.

## 4. The worker

| Step | File | What it does |
|---|---|---|
| Trips | `trips.py`, `segmentation.py` | Rebuilds the trips that new samples touched. A new trip starts after 5′ without samples or with a new `boot_id`. Computes distance (speed integration), duration, idle, average/max speed, fuel estimate (`fuel_l_raw`). A trip changes (`updated_at`) only when it really changes |
| Calibration | `calibration.py` | From the fill-ups (to the top) derives a factor of real/estimated litres and recomputes l/100 km (D-021) |
| Rules | `rules.py`, `evaluate.py` | For each finished trip that changed: 7 rules with parameters from `rules.default.yaml` + the `rules` table, and a baseline from the 20 previous trips. The trip's status is the worst one (D-020) |
| Notifications | `evaluate.notify_changes`, `notify.py` | For each rule, compares the most recent known state with the last one sent, per channel. Sends only when it changes, and retries if it fails |

## 5. Data model

```mermaid
erDiagram
  devices ||--o{ samples : "sends"
  devices ||--o{ trips : "has"
  devices ||--o{ dtc_events : "reports"
  trips ||--o{ evaluations : "is evaluated"
  trips ||--o{ notifications_sent : "caused"
  devices {
    int id PK
    text name
    text token_sha256 "hash only"
    text sw
    timestamptz last_seen_at
    timestamptz dtc_checked_at
    jsonb status "the Pi's report"
    timestamptz status_at
  }
  samples {
    int device_id PK
    timestamptz ts PK "hypertable, compressed after 7 days"
    real rpm_kph_coolant_etc "one column per metric (A4)"
    text boot_id
    bool time_synced
    timestamptz received_at
  }
  trips {
    bigint id PK
    int device_id
    timestamptz start_ts
    timestamptz end_ts
    real km
    real l_per_100km_est
    real fuel_l_raw
    text status "ok, warning, critical, unknown"
    bool open
    timestamptz updated_at
    timestamptz evaluated_at
  }
  evaluations {
    bigint trip_id PK
    text rule PK
    real value
    text status
    jsonb detail
  }
  dtc_events {
    int device_id
    timestamptz ts
    text code
    text state "active, cleared"
  }
  rules {
    text key PK
    jsonb params "only what differs from the defaults"
  }
  fuel_log {
    bigint id PK
    timestamptz ts
    real litres
    real odometer_km
  }
  notifications_sent {
    bigint id PK
    text rule
    text status
    bigint trip_id
    text channel
  }
  events {
    bigint id PK
    timestamptz last_at
    text source "api or worker"
    text level
    text message
    int count
  }
```

- `samples_1m`: per-minute aggregate (continuous aggregate in TimescaleDB, a plain view in bare
  PostgreSQL). Used by `/api/trips/{id}/samples` for long trips and by Grafana.
- `worker_state`: the point up to which the worker has read, per device, and the current
  fuel calibration.
- The ingest contract (A4) is the JSON Schemas in `docs/contract/`. The api's Pydantic models must
  agree with them, and a test checks this.

## 6. The app (PWA)

- **SvelteKit 3 + Svelte 5**, a static build served by Caddy. Live data comes from an
  `EventSource('/api/live')` (`src/lib/live.svelte.ts`), which reconnects on its own and also when the app
  becomes visible again.
- Screens: `src/routes/+page.svelte` (Live), `trips/`, `trips/[id]/`, `health/`, `settings/`.
  Components: `Gauge` (ECharts), `TripChart` (uPlot), `MetricCard`, `Sparkline`, `CheckList`, `StatusPill`.
- **No service worker on plain HTTP:** the tailnet IP is not a secure context. The app works
  fully without a service worker, and registers it only when the browser allows it (HTTPS mode). The
  service worker never caches `/api`.
- **Demo mode** (`?demo=1`): all data is generated in the browser (`src/lib/demo.ts`).

## 7. How it is tested

The full description is in [TESTING.md](TESTING.md). In one line: the ELM327 emulator (with a driving model
and faults) plays the car. The real node code talks to it unchanged
(apart from the transport: TCP, PTY or RFCOMM) and sends to a real compose stack. The tests compare the
database with the emulator's "truth". Only Bluetooth as a radio link and the car itself are left for
the manual H1–H3.
