# Changes and additions

A guide for anyone who wants to change the system: new PID, new rule, new card, new notification channel,
HTTPS, Grafana, database maintenance. How the pieces fit together is explained in
[ARCHITECTURE.md](ARCHITECTURE.md).

Settings that need no code (ports, server name, ntfy topic, Telegram, HTTPS, Grafana, the Pi's Wi-Fi) are changed
in `deploy.toml`: then `make init` and `make up` for the server, `make card` for a new card.
`make doctor` tells you if `deploy.toml` and `server/.env` differ.

After every change:
```
make test          # unit tests (sim, node, contract, server)
make e2e           # emulator → node → stack, with faults and notifications
make test-ui       # the app in Chromium
make update        # on the server: new images, the database stays as it is
make deploy-node HOST=mikethefreak-pi   # to the Pi, over Tailscale SSH
```

## 1. New PID (a new measurement from the car)

Example: catalyst temperature or fuel pressure. First check that the Corolla's ECU supports it:
`mtf-node status` shows the supported PIDs (`supported=`, from the `0100/0120/0140` bitmaps).

1. **Definition:** `sim/elm327/protocol.py`, table `PIDS`. Write the number, field name (`snake_case` with the unit,
   e.g. `fuel_kpa`), number of bytes, `decode`, `encode` (used by the emulator), value range.
2. **How often:** put the number in `SLOW_PIDS` in the same file, or in `FAST_PIDS` if it changes quickly
   (K-line gives only 3–5 answers per second). The node takes its defaults from there
   (`[sampler] fast_pids/slow_pids` in `node/mtf_node/config.py`). A `config.toml` that sets these
   keys overrides them; the `/etc/mtf-node/config.toml` written by firstboot does not set them.
   `node/mtf_elm/` is symlinks to `sim/elm327/`, so node and emulator share the table.
   It goes to the Pi with `make deploy-node` (it copies real files).
3. **Contract:** add the field to `docs/contract/sample.schema.json` and to `Sample` in
   `server/api/mtf_api/models.py`, with the same limits. `server/tests/test_api.py`
   (`test_pydantic_models_match_contract`) checks that the two agree.
4. **Database:** a new migration, e.g. `server/db/migrations/100_fuel_kpa.sql` with one line:
   `ALTER TABLE samples ADD COLUMN fuel_kpa real;`. If you also want the measurement in `samples_1m`, you need two
   more files with the next number, like 003 (name: three digits, `_`, lowercase/digits/`_`). Your own
   migrations start from 100: future versions of the project take the low numbers, so they don't collide:
   - `101_samples_1m_fuel.sql` with the header `-- mtf: requires timescaledb` and `-- mtf: no-transaction`:
     `DROP MATERIALIZED VIEW samples_1m;`, then the `CREATE MATERIALIZED VIEW` from 003 again with the new column, and
     `add_continuous_aggregate_policy` again.
   - `101_samples_1m_fuel.plain.sql` with the header `-- mtf: requires !timescaledb`: `DROP VIEW samples_1m;` and
     the view from `003_samples_1m.plain.sql` again with the new column.
5. **Emulator:** add the number to `SUPPORTED_MODE01` in `sim/elm327/emulator.py` (otherwise it answers
   `NO DATA` and doesn't report it in `0100`), and the field to `snapshot()` in `sim/elm327/driving_model.py`,
   so the tests have values.
6. **App:** add the field to `Sample` in `server/web/src/lib/types.ts` and, if you want a card,
   see section 3.

## 2. Rules

### Changing thresholds
- **From the app:** Ρυθμίσεις → Όρια ειδοποιήσεων (Settings → Alert thresholds: coolant, fuel trim, charging). The server checks every
  value and replies with a message if it is out of range.
- **All parameters:** the defaults are in `server/worker/rules.default.yaml`. To change one
  without touching the file, put only that one in the `rules` table:
  ```
  make psql
  INSERT INTO rules (key, params) VALUES ('warmup_time', '{"warn_factor": 1.3}')
    ON CONFLICT (key) DO UPDATE SET params = rules.params || EXCLUDED.params, updated_at = now();
  ```
  The worker reads it on its next cycle. It applies to trips evaluated from then on.

### New rule
1. Parameters in `server/worker/rules.default.yaml`, under `rules:` with a new key.
2. A function in `server/worker/mtf_worker/rules.py`. It takes the trip's samples (a list of dicts, oldest
   first) and the parameters, and returns `Result(rule, status, value, detail)`. When there is not enough
   data, it returns `unknown`, not `ok`. Add it to the list in `evaluate()`.
3. Notification title in `RULE_TITLES` in `server/worker/mtf_worker/notify.py`.
4. Name and unit for the app in `RULES` in `server/web/src/lib/rules.ts`.
5. Tests in `server/tests/test_rules.py`: values at the threshold, and a trip from the driving model with and without
   the related fault (`sim/elm327/faults.py`).

How rules work:
- **Baseline:** the 20 previous closed trips (at the start, however many there are). Rules that compare
  with history (warm-up, average idle) need at least 3. Until then the fixed thresholds apply.
- **Υγεία (Health):** the screen shows the evaluations of the **last evaluated** trip. The current
  (open) trip is evaluated when it closes, i.e. 5′ after the last sample or when a new one starts.
  If a rule had no data in that trip (e.g. a short trip without warm-up), it shows
  "Χωρίς αρκετά δεδομένα" (Not enough data), even if an older trip had a result.
- **Notifications:** only when a rule's state changes, per channel. They don't repeat while the
  fault stays the same, and one arrives when everything is back to normal. `unknown` doesn't change the state.

## 3. New card on the Live screen

In `server/web/src/routes/+page.svelte`, the `METRICS` table:
```ts
{ key: 'fuel_kpa', label: 'Πίεση καυσίμου', unit: 'kPa', d: 0, level: (v) => (v < 250 ? 'warn' : 'ok') },
```
`level` is optional: it colors the card and adds it to the warnings banner.
The card also gets the small chart (sparkline) by itself. For limits on the gauges (RPM, speed),
see `max` and `redFrom` in the `<Gauge>` elements of the same file.

### App color
Ρυθμίσεις → **Εμφάνιση** (Settings → Appearance): you pick a color and it is saved on the server (`/api/ui`, table `ui_settings`),
so the phone and the laptop show the same. For a new color:
1. Add it to `ACCENTS` in `server/web/src/lib/theme.ts` (id, Greek name, color). The unit test
   checks that it is readable (4.5:1 contrast with the background and with the button text). Don't pick green, yellow or red,
   because those mean OK / warning / critical.
2. The same id and color in `ACCENTS` in the `<script>` in `server/web/src/app.html` (it paints before the app loads).
3. The id in `ACCENT_IDS` in `server/api/mtf_api/ui.py` (the server accepts only these).

The tests (`make test`) fail if the three places disagree. Then `make update`.

## 4. New notification channel

In `server/worker/mtf_worker/notify.py`:
```python
class Pushover(Notifier):
    channel = "pushover"

    def __init__(self, token: str, user: str):
        self.token, self.user = token, user

    def send(self, m: Message) -> None:          # raise an exception if it fails: it will be retried
        r = httpx.post("https://api.pushover.net/1/messages.json", timeout=TIMEOUT,
                       data={"token": self.token, "user": self.user, "title": m.title, "message": m.body})
        r.raise_for_status()
```
Enable it in `configured()` when its variables are set. Add them to the `environment` of
`worker` in `server/compose.yaml` and to `server/.env.example`. Each channel keeps its own state:
if one fails, only that one is retried.

**Telegram:** it is already built in. Make a bot with @BotFather, find your chat id and put
`telegram_bot_token` and `telegram_chat_id` in `deploy.toml` (or in `.env`: `TELEGRAM_BOT_TOKEN=…`, `TELEGRAM_CHAT_ID=…`), then `make init` and `make up`. With empty values it is off. The bot
needs internet, so the server must be able to reach `api.telegram.org`. ntfy stays inside the tailnet.

<a id="https"></a>

## 5. HTTPS (optional)

Over plain HTTP inside the tailnet everything works, because WireGuard already encrypts. What you gain with
HTTPS is the service worker: the app opens even without a connection, and updates itself.

1. In `deploy.toml`: `https = true` and `make init` (or in `server/.env`: `MTF_HTTPS=1`). If you want, also set `https_host` (`MTF_HTTPS_HOST`) to the server's MagicDNS
   name (e.g. `server.tailnet-name.ts.net`). If you leave it empty, the tailnet IP is used.
   The port is `HTTPS_PORT` (8443).
2. `make up`. Caddy creates its own certificate authority (CA) in `${DATA_DIR}/caddy`.
3. In the Tailscale ACL, in the grant for `autogroup:member`, add `"tcp:8443"`.
4. `make https-ca`: it writes `server/mikethefreak-ca.crt`. Send it to the iPhone (AirDrop or email) and
   install the profile. Then: Settings → General → About → Certificate Trust Settings (on a Greek iPhone: Ρυθμίσεις → Γενικά → Πληροφορίες → Ρυθμίσεις εμπιστοσύνης πιστοποιητικών)
   → turn on full trust for "Caddy Local Authority". You do this once.
5. Open `https://<MTF_HTTPS_HOST>:8443` in Safari and add it to the Home Screen again.

Plain `:8080` keeps working. The service worker never caches `/api`: the data
is always fresh or missing.

The certificate is valid **only for the name** in `MTF_HTTPS_HOST`. If you set the IP, always open it with the
IP; if you set the MagicDNS name, always with the name. With the other one, Safari shows a certificate error.

We don't use `tailscale cert` / Tailscale Serve (a public Let's Encrypt certificate): public
certificates are written to the Certificate Transparency logs together with the machine and
tailnet names.

## 6. Grafana (optional)

1. In `deploy.toml`: `grafana = true` and `make init` (or in `server/.env`: `COMPOSE_PROFILES=grafana`), and `make up`.
2. Open `http://<server's tailnet IP>:3000`. User `admin`, password is `GRAFANA_ADMIN_PASSWORD`
   from `.env`.
3. The "mikethefreak's Corolla" dashboard is ready: RPM/speed, temperatures, battery, trims,
   trips, notifications. In the UI it is read-only. For changes, make a copy (Save as), or
   edit `server/grafana/provisioning/dashboards/json/overview.json`: Grafana re-reads it by itself
   within a minute. The data source is the stack's database, and for fast charts there is
   `samples_1m`.

## 7. Database maintenance

- **Backup / restore:** `make backup` (pg_dump to `${DATA_DIR}/backups`, with a restic example inside the
  script) and `server/scripts/restore.sh <file>`.
- **Migration that failed halfway:** migrations with `-- mtf: no-transaction` (`samples_1m`) can
  leave a half-made object. Drop it and restart the api:
  `make psql` → `DROP MATERIALIZED VIEW IF EXISTS samples_1m CASCADE;`, then `make restart-app`.
- **Upgrading PostgreSQL to a new major version** (e.g. 16 → 17): the database files are not compatible,
  so it is done with dump and restore.
  1. `make backup` and check that the file in `${DATA_DIR}/backups` is not empty.
  2. `make down`, then move (don't delete) `${DATA_DIR}/pgdata` to `pgdata.pg16`.
  3. Change the tag of the `db` image in `server/compose.yaml` to the **same** TimescaleDB version for the new
     PostgreSQL (e.g. `2.32.3-pg16` → `2.32.3-pg17`). Restore needs the same extension version
     on both sides. Then `make init` (it recreates `pgdata` with the right owner) and `make up`.
  4. `server/scripts/restore.sh <backup>`. Check the app. Delete `pgdata.pg16` when you are
     sure.
  5. A newer TimescaleDB, if you want it, only after that: new tag, `make up`, and
     `make psql` → `ALTER EXTENSION timescaledb UPDATE;`.
- **Without TimescaleDB:** the migrations also run on plain PostgreSQL. You won't have compression, and
  `samples_1m` will be a plain view (slower over long periods).

## 8. Another adapter or another Bluetooth name

In `mikethefreak.toml` (bootfs) or in `/etc/mtf-node/config.toml`, in the `[obd]` section: `mac` (fixed
address, no scanning), `name_hints` (names the automatic pairing looks for) and `pin`. For a
Wi-Fi ELM327 adapter: `mode = "tcp"`, `tcp_host`, `tcp_port`. `allow_clear_dtc` (clearing codes, Mode 04)
stays `false`: the system only reads from the car.

## 9. ESP32 instead of a Raspberry Pi?

It can be done, but it is not supported:
- Only the **classic ESP32** has Bluetooth Classic (SPP). The S2, S3 and C3 don't, so they can't talk to the
  iCar2. For ELM327 there is the **ELMduino** library.
- The ESP32 **does not join the tailnet**. To send data, the ingest port would have to be opened outside the
  tailnet, and we don't recommend that.
- You would also lose the buffer that survives power loss, clock sync, and updates
  via `make deploy-node`.

The Pi stays the supported option. An ESP32 would have to send the same JSON (`docs/contract/`) to
`POST /ingest` with its own token (`server/scripts/create-device.sh`).
