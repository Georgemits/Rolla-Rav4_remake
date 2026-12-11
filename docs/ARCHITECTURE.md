# Πώς είναι φτιαγμένο

Μια ματιά στα κομμάτια του mikethefreak telemetry και στο πώς ταξιδεύει ένα δείγμα από το αυτοκίνητο μέχρι το
κινητό. Τα ονόματα αρχείων και συναρτήσεων μένουν στα αγγλικά, όπως στον κώδικα. Οι αποφάσεις και ο λόγος
τους είναι στο [DECISIONS.md](DECISIONS.md) (D-xxx).

## 1. Η εικόνα συνολικά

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
  subgraph server["Server στο σπίτι (server/, docker compose)"]
    caddy["web (Caddy)<br/>:8080 UI + /api · :8081 μόνο /ingest"]
    api["api (FastAPI)"]
    db[("db<br/>PostgreSQL + TimescaleDB")]
    worker["worker<br/>διαδρομές · κανόνες · βαθμονόμηση"]
    ntfy["ntfy :8082"]
    grafana["grafana :3000<br/>(προαιρετικό)"]
    caddy --> api --> db
    worker --> db
    worker --> ntfy
    grafana --> db
  end
  phone["iPhone<br/>PWA + ntfy app"]
  obd -- "RFCOMM" --> node
  node -- "POST /ingest (tailnet, tag:car → :8081)" --> caddy
  phone -- "tailnet → :8080 (SSE /api/live)" --> caddy
  ntfy -- "ειδοποιήσεις" --> phone
```

- **Δίκτυο:** όλα περνάνε από το Tailscale. Ο server ανοίγει θύρες **μόνο** στη διεύθυνση του
  tailnet (`TS_BIND_IP`). Το Pi (`tag:car`) βλέπει μόνο τη 8081. Οι συσκευές του Mike βλέπουν τις 8080,
  8082 και 3000. Ο κανόνας είναι στο `server/tailscale/acl.example.hujson`, και το S5 ελέγχει ότι ισχύει.
- **Ένα container, δύο sites:** η 8080 σερβίρει την εφαρμογή και το `/api`, ενώ το `/ingest` εκεί απαντά 404.
  Η 8081 σερβίρει μόνο `POST /ingest`, `POST /ingest/status` (η κατάσταση του Pi) και `GET /healthz`. Το προαιρετικό HTTPS προσθέτει ένα τρίτο site
  με τις ίδιες διαδρομές με την 8080 ([CUSTOMIZE](CUSTOMIZE.md#https)).
- **Όλη η κατάσταση σε έναν φάκελο** (`DATA_DIR`, π.χ. `/srv/mikethefreak`): `pgdata/`, `grafana/`,
  `ntfy/`, `caddy/`, `backups/`, `status/`. Δεν υπάρχουν named volumes.
- **Υγεία → Σύστημα, μόνο ανάγνωση (D-027):** το api δεν βλέπει τον host (δεν έχει docker socket). Ένας
  systemd timer στον host τρέχει το `make doctor` κάθε 5 λεπτά και γράφει το `status/doctor.json`, που
  το api διαβάζει από read-only mount. Το Pi στέλνει την κατάστασή του στο `/ingest/status`, και api και
  worker γράφουν τα πρόσφατα προβλήματα στον πίνακα `events`. Όλα σερβίρονται από το `GET /api/system`.

| Φάκελος | Τι είναι |
|---|---|
| `node/mtf_node/` | Η υπηρεσία στο Pi: `transports.py` (RFCOMM/TCP/PTY), `elm.py` (εντολές ELM327), `pairing.py`, `sampler.py`, `clock.py`, `buffer.py`, `uplink.py`, `report.py` (κατάσταση προς τον server), `cli.py` (`mtf-node status`) |
| `node/mtf_elm/` | Symlinks στο `sim/elm327/`: `protocol.py` (πίνακας PID, αποκωδικοποίηση, ποια PID διαβάζονται συχνά), και `driving_model.py` + `faults.py` για τη synthetic πηγή του node (D-016) |
| `node/setup/`, `node/image/` | `setup-pi.sh`, `firstboot.py`, το stage του pi-gen για το έτοιμο image |
| `server/api/mtf_api/` | `main.py` (ingest, live SSE, trips, healthz), `vehicle.py` (κανόνες, καύσιμα, υγεία, συσκευές), `system.py` (Σύστημα), `migrate.py` |
| `server/worker/mtf_worker/` | `trips.py` + `segmentation.py` (διαδρομές), `rules.py` + `evaluate.py` (κανόνες), `notify.py`, `calibration.py`, `fuel.py` |
| `server/db/migrations/` | SQL με οδηγίες στην κεφαλίδα (`-- mtf: requires timescaledb`), εφαρμόζονται από το api στην εκκίνηση |
| `server/web/` | SvelteKit PWA (`src/routes/`, `src/lib/`), `Caddyfile`, `https.caddy` |
| `sim/` | ELM327 emulator, driving model, βλάβες, fake node |
| `tests/` | contract, e2e (S1–S6 με αληθινά containers), image (S7), dist |

## 2. Ο βρόχος του node

Το `Node` (`service.py`) τρέχει τρία πράγματα παράλληλα: τον sampler, το uplink και την εγγραφή του
`status.json` που διαβάζει το `mtf-node status`.

```mermaid
stateDiagram-v2
  state "no-ecu" as no_ecu
  [*] --> starting
  starting --> connecting: config OK
  connecting --> connected: ATZ, ATE0, ATL0, ATS0, ATH0, ATSP‹protocol›, ATAT1 και η ECU απαντά στο 0100
  connecting --> reconnecting: δεν βρέθηκε αντάπτορας ή η σύζευξη απέτυχε
  connected --> no_ecu: NO DATA / UNABLE TO CONNECT (ανάφλεξη κλειστή)
  no_ecu --> connected: η ECU ξαναπαντά (νέα διαδρομή, νέα ανάγνωση DTC)
  connected --> reconnecting: η σύνδεση Bluetooth έπεσε
  reconnecting --> connecting: backoff
```

Τα ονόματα των καταστάσεων είναι αυτά που δείχνει το `mtf-node status` (`link=`).
Το `protocol` είναι από το config: `0` (αυτόματο, η προεπιλογή) ή `3` (ISO 9141-2).

Μέσα στο `connected`, κάθε κύκλος του `sampler.py`:
1. Διαβάζει τα **γρήγορα** PID (`[sampler] fast_pids`, προεπιλογή από το `FAST_PIDS`) (στροφές, ταχύτητα, πεταλούδα) σε κάθε κύκλο και τα **αργά** (θερμοκρασίες,
   trims, MAP, MAF, χρόνος λειτουργίας, τάση `ATRV`) κάθε N-οστό κύκλο. Το K-line δίνει μόνο 3–5
   απαντήσεις το δευτερόλεπτο.
2. Γράφει **ένα δείγμα** στο SQLite (`buffer.py`, WAL + `synchronous=FULL`): ένα κόψιμο ρεύματος δεν χάνει
   ό,τι έχει γραφτεί.
3. Διαβάζει τους κωδικούς βλάβης (Mode 03) στην αρχή κάθε διαδρομής και κάθε `dtc_interval_s`. Ποτέ δεν
   τους σβήνει (Mode 04): αυτό είναι κλειστό εξ ορισμού.

**Ρολόι (`clock.py`, D-017):** το Pi δεν έχει RTC. Μέχρι να συγχρονιστεί η ώρα (chrony), τα δείγματα
γράφονται με `synced = 0` και τη μονοτονική ώρα. Μόλις συγχρονιστεί, αποθηκεύεται η διαφορά
(τοίχος − μονοτονική) και οι γραμμές του ίδιου boot παίρνουν σωστή ώρα (rebase). Δείγματα χωρίς σωστή
ώρα δεν ανεβαίνουν ποτέ.

## 3. Η διαδρομή ενός batch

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
  loop κάθε 2–5 s
    U->>B: τα πιο πρόσφατα (live) + ένα κομμάτι παλιών (≤ 500)
    U->>C: POST /ingest, Bearer token
    C->>A: proxy
    A->>A: token → συσκευή, όρια μεγέθους, rate limit, έλεγχος ts
    A->>D: INSERT … ON CONFLICT DO NOTHING (PK device_id, ts)
    A->>D: DTC: αλλαγές κατάστασης (active / cleared)
    A-->>P: SSE event "sample" (μόνο τα καινούρια)
    A-->>U: 200 {accepted, duplicates}
    U->>B: delete τις γραμμές που επιβεβαιώθηκαν
  end
  loop κάθε MTF_WORKER_INTERVAL_S
    W->>D: νέα δείγματα → διαδρομές (5′ κενό ή νέο boot_id)
    W->>D: τελειωμένες διαδρομές → αξιολόγηση κανόνων
    W->>W: αλλαγή κατάστασης κανόνα; → ntfy / Telegram
  end
```

- **Τίποτα δεν χάνεται και τίποτα δεν διπλασιάζεται:** οι γραμμές σβήνονται από το Pi μόνο μετά από 200,
  και ο server αγνοεί ό,τι έχει ήδη (το PK είναι `(device_id, ts)`). Μια επανάληψη μετά από διακοπή
  δίνει `duplicates`, όχι διπλά δεδομένα (S3).
- **422 / 413:** ένα batch που δεν μπορεί ποτέ να περάσει μπαίνει σε καραντίνα στο Pi, για να μη μπλοκάρει
  την ουρά (D-017).
- **Endpoints:** δοκιμάζονται με τη σειρά (πρώτα το MagicDNS όνομα, μετά η IP του tailnet), και αν
  αποτύχουν όλα, ακολουθεί exponential backoff.

## 4. Ο worker

| Βήμα | Αρχείο | Τι κάνει |
|---|---|---|
| Διαδρομές | `trips.py`, `segmentation.py` | Ξαναχτίζει τις διαδρομές που άγγιξαν νέα δείγματα. Νέα διαδρομή ξεκινά μετά από 5′ χωρίς δείγματα ή με νέο `boot_id`. Υπολογίζει απόσταση (ολοκλήρωση ταχύτητας), διάρκεια, ρελαντί, μέση/μέγιστη ταχύτητα, εκτίμηση καυσίμου (`fuel_l_raw`). Μια διαδρομή αλλάζει (`updated_at`) μόνο όταν αλλάξει πραγματικά |
| Βαθμονόμηση | `calibration.py` | Από τα γεμίσματα (μέχρι επάνω) βγάζει συντελεστή πραγματικών/εκτιμώμενων λίτρων και ξαναϋπολογίζει τα l/100 km (D-021) |
| Κανόνες | `rules.py`, `evaluate.py` | Για κάθε τελειωμένη διαδρομή που άλλαξε: 7 κανόνες με παραμέτρους από το `rules.default.yaml` + τον πίνακα `rules`, και baseline από τις 20 προηγούμενες διαδρομές. Η κατάσταση της διαδρομής είναι η χειρότερη (D-020) |
| Ειδοποιήσεις | `evaluate.notify_changes`, `notify.py` | Για κάθε κανόνα συγκρίνει την πιο πρόσφατη γνωστή κατάσταση με την τελευταία που στάλθηκε, ανά κανάλι. Στέλνει μόνο όταν αλλάξει, και ξαναδοκιμάζει αν αποτύχει |

## 5. Μοντέλο δεδομένων

```mermaid
erDiagram
  devices ||--o{ samples : "στέλνει"
  devices ||--o{ trips : "έχει"
  devices ||--o{ dtc_events : "αναφέρει"
  trips ||--o{ evaluations : "αξιολογείται"
  trips ||--o{ notifications_sent : "προκάλεσε"
  devices {
    int id PK
    text name
    text token_sha256 "μόνο το hash"
    text sw
    timestamptz last_seen_at
    timestamptz dtc_checked_at
    jsonb status "η αναφορά του Pi"
    timestamptz status_at
  }
  samples {
    int device_id PK
    timestamptz ts PK "hypertable, συμπίεση μετά από 7 μέρες"
    real rpm_kph_coolant_etc "μία στήλη ανά μετρική (A4)"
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
    jsonb params "μόνο ό,τι αλλάζει από τα defaults"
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
    text source "api ή worker"
    text level
    text message
    int count
  }
```

- `samples_1m`: συνάθροιση ανά λεπτό (continuous aggregate στο TimescaleDB, απλό view σε σκέτο
  PostgreSQL). Τη χρησιμοποιούν το `/api/trips/{id}/samples` σε μεγάλες διαδρομές και το Grafana.
- `worker_state`: το σημείο μέχρι το οποίο έχει διαβάσει ο worker ανά συσκευή, και η τρέχουσα
  βαθμονόμηση καυσίμου.
- Το συμβόλαιο ingest (A4) είναι τα JSON Schemas στο `docs/contract/`. Τα Pydantic models του api πρέπει
  να συμφωνούν μαζί τους, και ένα test το ελέγχει.

## 6. Η εφαρμογή (PWA)

- **SvelteKit 3 + Svelte 5**, στατικό build που σερβίρει ο Caddy. Τα δεδομένα live έρχονται από ένα
  `EventSource('/api/live')` (`src/lib/live.svelte.ts`), που ξανασυνδέεται μόνο του και όταν η εφαρμογή
  ξαναγίνει ορατή.
- Οθόνες: `src/routes/+page.svelte` (Live), `trips/`, `trips/[id]/`, `health/`, `settings/`.
  Components: `Gauge` (ECharts), `TripChart` (uPlot), `MetricCard`, `Sparkline`, `CheckList`, `StatusPill`.
- **Χωρίς service worker στο απλό HTTP:** η IP του tailnet δεν είναι secure context. Η εφαρμογή δουλεύει
  πλήρως και χωρίς service worker, και τον καταχωρεί μόνο όταν το επιτρέπει ο browser (HTTPS mode). Ο
  service worker δεν κρατάει ποτέ το `/api` στην cache.
- **Demo mode** (`?demo=1`): όλα τα δεδομένα παράγονται στον browser (`src/lib/demo.ts`).

## 7. Πώς δοκιμάζεται

Η πλήρης περιγραφή είναι στο [TESTING.md](TESTING.md). Σε μία γραμμή: ο ELM327 emulator (με driving model
και βλάβες) παίζει τον ρόλο του αυτοκινήτου. Ο αληθινός κώδικας του node μιλάει μαζί του χωρίς αλλαγές
(πέρα από τη μεταφορά: TCP, PTY ή RFCOMM) και στέλνει σε αληθινό compose stack. Τα tests συγκρίνουν τη
βάση με την «αλήθεια» του emulator. Μόνο το Bluetooth ως ραδιοσύνδεση και το ίδιο το αυτοκίνητο μένουν για
τα χειροκίνητα H1–H3.
