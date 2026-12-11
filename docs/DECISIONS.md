# Decisions

> Το αρχείο αυτό είναι στα αγγλικά: είναι σημειώσεις για όποιον αλλάζει τον κώδικα, με τους όρους που
> χρησιμοποιεί ο ίδιος ο κώδικας. Οι οδηγοί χρήσης είναι όλοι στα ελληνικά.

Format: date · decision · alternatives · why. Newest decisions win where they refine an older one; the
older entry then points to the newer.

| Area | Entries |
|---|---|
| Process, tests, CI | D-001, D-002, D-003, D-005, D-007, D-008, D-009 |
| Contract and ingest | D-002, D-004, D-011, D-014 |
| Node (Pi) | D-006, D-016, D-017 |
| Pi image and first boot | D-018 |
| Server: compose, database, api | D-010, D-012, D-015 |
| Worker: trips, fuel, rules, notifications | D-012, D-013, D-020, D-021 |
| App (PWA) | D-019, D-021, D-024 |
| Optional parts: Grafana, HTTPS, Bluetooth emulator | D-022 |
| Releases | D-023, D-025 |

## D-001 · 2026-12-10 · Python dev/test dependencies installed into the system interpreter
- **Decision:** `requirements-dev.txt` (pinned) is installed with `make deps` into the interpreter that runs `python3 -m pytest` (CI calls `python3` directly). Runtime images and the Pi venv pin their own requirements.
- **Alternatives:** a repo `.venv` (CI and `make` would not use it); tox/nox (extra dependency).
- **Why:** simplest setup that `make`, CI and a human all run the same way.

## D-002 · 2026-12-10 · Contract schemas are JSON Schema draft 2020-12, one file per message
- **Decision:** `docs/contract/{sample,ingest,ingest-response,status}.schema.json`. The api's Pydantic models and the node's payload are tested against these files.
- **Alternatives:** generate schemas from Pydantic (would make the api the source of truth instead of the contract).
- **Why:** the contract is the single source of truth; tests load the files directly so drift fails CI.

## D-003 · 2026-12-10 · Unimplemented Makefile targets exit 2 with the milestone that implements them
- **Decision:** a `todo` macro prints "not implemented yet (milestone Mx)" and fails.
- **Why:** stubs must fail clearly; nothing pretends to pass.

## D-004 · 2026-12-10 · `sw`, `boot_id`, `time_synced` are optional in the ingest schema
- **Decision:** only `device` and `samples` are required; `time_synced` defaults to true. The node always sends all of them (tested in M5).
- **Alternatives:** require all fields as in the original example payload.
- **Why:** lets curl/fake-node smoke posts stay simple; the api still stores `boot_id` when present for trip segmentation and rebasing.

## D-005 · 2026-12-10 · CI jobs appear as their milestones land
- **Decision:** each CI job runs only when the files it needs exist (`hashFiles` guards), so `main` is green at every milestone and turns red only on real regressions.
- **Why:** main must never be broken; stubs fail by design.

## D-006 · 2026-12-10 · Shared protocol shipped to the node as `mtf_elm.protocol` via a symlink
- **Decision:** `sim/elm327/protocol.py` is the only copy. `node/mtf_elm/protocol.py` is a git symlink to it, and `node/pyproject.toml` packages `mtf_elm` together with `mtf_node` (setuptools copies the symlink target into the wheel). Nothing else from `sim/` reaches the Pi (refined by D-016: the driving model and faults are linked too, for the node's synthetic source). Implemented in M5; a node test asserts the two resolve to the same file.
- **Alternatives:** a separate `mtf-elm` distribution (one more pyproject for one file); copying the file at build time (drift risk).
- **Why:** one source of truth for PID encode/decode with the least packaging.

## D-007 · 2026-12-10 · Emulator behaviour choices
- `drop` is one-shot: the next OBD request closes the connection, then the fault clears (so reconnect logic is tested without an endless loop).
- `slow` delays the whole reply 1.0–1.5 s (Bluetooth congestion), it does not turn into `NO DATA`; the node's read timeout handles it.
- `lean` also stores P0171, as a real ECU would; `dtc` stores P0171 without changing trims.
- Ground truth stores the value after encode→decode (what the node can at best decode), stamped with wall-clock ms.
- RFCOMM mode binds a native RFCOMM socket and registers SPP with `sdptool` when available; exercised only in H2.

## D-008 · 2026-12-10 · Fake node timestamps and emulator control
- **Fake node:** with `--speedup 1` samples are stamped in real time (live UI data). With any other speedup the whole run is back-dated so it ends at launch time; timestamps are never in the future and trips land as history.
- **Emulator control:** CLI flags (`--fault`) at start plus the HTTP control endpoint at runtime. No interactive REPL: tests and humans both use `curl`, which is simpler and scriptable.

## D-009 · 2026-12-10 · RFCOMM emulator test only where Bluetooth is absent
- `test_cli_rfcomm_without_bluetooth_fails_cleanly` checks the clear error message without BlueZ. On a host with a working adapter, the emulator would start and serve instead, so the test is skipped there (with a reason). The RFCOMM path itself is verified by hand in H2 (docs/TESTING.md).

## D-010 · 2026-12-10 · Plain SQL migrations with directives, applied by the api
- **Decision:** `server/db/migrations/NNN_name[.variant].sql`, applied at api startup under a pg advisory lock and recorded in `schema_migrations`. Header comments choose files: `-- mtf: requires timescaledb` / `requires !timescaledb` (plain-PG fallback, e.g. `samples_1m` as a normal view) and `-- mtf: no-transaction` (continuous aggregates cannot run in a transaction). The worker waits for the schema.
- **Alternatives:** Alembic (an extra dependency and Python migration files for what is plain DDL).
- **Why:** readable SQL Mike can edit; tested on both TimescaleDB and plain PostgreSQL 16.

## D-011 · 2026-12-10 · Ingest timestamp rules
- Rejected with 422: `ts` more than 1 day in the future, and `ts` before 2020-01-01 (an unsynced Pi clock that was never rebased). Everything else, including `time_synced=false`, is accepted and flagged in `samples.time_synced`.
- More than 1000 samples → 413 (checked before schema validation), body > 512 KB → 413 (Content-Length and streamed size).
- The token decides the device; a different `device` name in the body is only logged.

## D-012 · 2026-12-10 · Live, trips and worker details
- SSE publishes every accepted sample (backlog included, in ts order per request); `status.connected` = an ingest succeeded within the last 30 s; `last_ts` survives restarts (read from the DB).
- One api replica: the SSE fan-out is in-process.
- A trip's "worst evaluation status" is computed from `evaluations` at read time (`unknown` when none); `trips.status` is kept for Grafana.
- The worker rebuilds incrementally: oldest newly received sample → two trips back → re-segment → upsert by `(device_id, start_ts)`, so ids stay stable while a trip grows or late rows land inside it. If late rows land *before* a trip's start (or fill a gap and merge two trips), the start key changes: the trip gets a new id and the stale row is deleted. Gaps > 30 s inside a trip are not integrated into distance/fuel.
- Server tests start their own TimescaleDB and plain-PostgreSQL containers (pinned tags) and serve the api with uvicorn on a real socket.

## D-013 · 2026-12-10 · Fuel estimate tolerates missing slow PIDs; VE calibration from the fuel log (D-021)
- MAP/IAT/MAF are carried forward inside a trip; intervals still without an estimate are excluded and the total scaled up, but only with ≥ 80 % time coverage (else `null`).
- VE stays at the default 0.80 until two fill-ups calibrate it (D-021, `calibration.py`).

## D-014 · 2026-12-10 · Device tokens are looked up on every ingest
- No in-process token cache: rotation/deletion takes effect immediately; the lookup is one indexed query. Unknown tokens are rejected before rate limiting (low risk inside the tailnet).
- A failed `-- mtf: no-transaction` migration can leave a half-applied object: drop it by hand (`DROP MATERIALIZED VIEW IF EXISTS samples_1m CASCADE;`) and restart the api (docs/CUSTOMIZE.md §7).

## D-015 · 2026-12-10 · Compose and host scripts
- **Build context = repo root** for api/worker/web, so images read `VERSION` and the migrations from the one place they live (`.dockerignore` keeps secrets and build output out).
- **`.env.example` holds `change-me` placeholders** for secrets so `docker compose config` works anywhere (the exposure check); `make init` replaces every `change-me` and never touches real values. `TS_BIND_IP` is empty in the example: without it compose refuses to start (`:?`).
- **Data-dir owners are discovered, not hard-coded:** init-host runs `id` inside each pinned image (postgres → 70, grafana → 472, ntfy/caddy → root) and chowns with sudo when not root.
- **Scripts share one compose wrapper** (`server/scripts/lib.sh`), overridable with `MTF_ENV_FILE`, `MTF_COMPOSE_FILES`, `MTF_PROJECT`; the Makefile uses the same wrapper. That is how the e2e tests run the real `make up/down/update/backup` against a temp stack.
- **`make update`** pulls only when the branch tracks a remote, rebuilds api/worker/web only, and `up -d` leaves the unchanged db container alone (S5 asserts the container id).
- **Caddy:** `admin off`, `auto_https off`; `/api/live` is proxied with `flush_interval -1` so SSE is not buffered (S5 asserts an event passes through).
- **e2e cleanup** removes the temp data dir (owned by container users) from inside a throwaway container that mounts only that dir, instead of `sudo rm -rf`.
- **The drop-in waits ≤ 120 s** for a Tailscale IPv4 and then lets Docker start anyway, so a Tailscale problem never blocks the host.

## D-016 · 2026-12-10 · Node structure and shared code
- **One protocol file.** `node/mtf_elm/{protocol,driving_model,faults}.py` are symlinks to `sim/elm327/`. The node and the ELM327 emulator encode/decode with the same code; `make deploy-node` (rsync `-L`) and the image ship real files. The emulator, the control API and the fake node are never shipped (a test checks this). *Alternative:* a copy kept in sync by a test; rejected because a symlink cannot drift.
- **The synthetic source reuses the driving model** (that is why `driving_model.py` ships in `mtf_elm`). Values go through the PID encoders, so they are quantized like real ECU replies.
- **Standard library only, installed in a venv.** `/opt/mtf-node/venv` is created with `--system-site-packages`, and the package is installed offline: `pip install --no-index --no-build-isolation --no-deps /opt/mtf-node/src`, with setuptools and wheel coming from Bookworm's `python3-setuptools` (66.1.1) and `python3-wheel` (0.38.4); setup-pi (M6) must install both. CI runs `node/scripts/check-bookworm-build.sh`, which builds with exactly those versions. The version comes from `{file = "mtf_node/VERSION"}`, so nothing is imported at build time. The Pi never needs PyPI. `VERSION` is copied into the package as `mtf_node/VERSION` (gitignored in the repo). `/usr/local/bin/mtf-node` is a symlink to the venv entry point. A test runs the same offline install from the tree that deploy-node ships.

## D-017 · 2026-12-10 · Node sampling, buffer and uplink rules
- **One sample per completed fast cycle.** Fast PIDs are read every cycle; slow PIDs and ATRV every 5th cycle; DTCs at every (re)connection (trip start) and every 300 s. A cycle with no value at all writes nothing. A garbled value is skipped and counted, never fatal; a garbled reply during connect means a reconnect with backoff.
- **No pause between cycles** by default (`min_cycle_s = 0`), because the K-line latency is the pacing. The synthetic source uses 1 s.
- **Stamped at the end of the cycle.** S1–S4 use this to prove every value: it must be the last value the emulator served before the sample's ts.
- **SQLite WAL with `synchronous=FULL`.** A row is acknowledged only after COMMIT, and deleted only after HTTP 200. Resending after a lost 200 is harmless because the server PK `(device_id, ts)` makes it idempotent. When the cap (2 M rows) is reached, the oldest rows are dropped and counted.
- **Upload order:** the live tail (newest `live_interval` batch) first, then one backlog chunk, oldest first. Batches never mix `boot_id`/`time_synced` (the contract has these per batch).
- **422, or 413 on a single row → quarantine table** instead of blocking the queue forever. 413 on a batch halves the chunk. 401/403 keep the rows and keep retrying with backoff: a rotated token is fixed by editing the config, and the data waits.
- **Clock:** unsynced rows of the *current* boot are held until the clock syncs, then rebased (mono + offset captured at sync). Unsynced rows of an *older* boot cannot be rebased: they are uploaded with `time_synced=false`. After sync, timestamps are mono + offset, so a later wall-clock step never reorders samples. A wall clock before 2024-01-01 is never trusted, whatever the probe says.
- **Pairing:** `bluetoothctl` with a KeyboardOnly agent answering the PIN; the MAC is remembered in `state.json` on the data partition; `mtf-node pair` forgets it and pairs again.
- **S3 outage length:** `MTF_OUTAGE_S`, default 60 s in CI ("N min"). The assertions do not depend on the length; a longer run is `MTF_OUTAGE_S=600 make e2e-outage`.
- **S4 wrong clock:** a Part-B launcher (`tests/e2e/node_launcher.py`) skews `time.time()` from a file before the node is imported. The node itself has no test hook.
- **New one-shot link fault `stopped`** in the emulator (the next OBD request answers STOPPED). The sampler treats STOPPED like a timeout: it closes the link, backs off and reconnects.
- **`deploy-node`** calls `mtf-maint rw|ro` when present (the read-only root arrives in M6) and always tries to return to read-only, even when the deploy fails.

## D-018 · 2026-12-10 · Pi image, first boot, read-only root
- **The image is built by `.github/workflows/image.yml`, not locally.** The development environment has privileged Docker but no arm64 binfmt on the Docker host. Registering it would change the shared host kernel. There is also only about 12 GB free under `/var/lib/docker`, and pi-gen needs about 25 GB. The workflow uses `docker/setup-qemu-action` and runs the same `make image` (`node/image/build.sh`). It verifies the `.sha256` and `xz -t`, uploads the image as an artifact, and attaches it to the release on `v*` tags. Built here and tested in `make test-image`: firstboot, setup-pi (in a real Bookworm container), and the assembled pi-gen tree.
- **pi-gen is pinned** to tag `2026-12-10-raspios-bookworm-arm64` at commit `ed270be`; build.sh refuses to build if the tag has moved. Stages 0–2 (Lite) plus our `stage-mtf`, whose only work is to run `setup-pi.sh --chroot`, so there is one install script. The Lite image of stage2 is skipped.
- **Data partition instead of root resize.** setup-pi removes `init=/usr/lib/raspberrypi-sys-mods/firstboot` from cmdline.txt, so the root stays at image size. `mtf-firstboot` creates partition 3 (`LABEL=mtfdata`, ext4) from the free space and mounts it on `/data` (fstab has `nofail`). This also disables Raspberry Pi Imager's own customisation, which we do not want anyway. *Alternative:* patching pi-gen's export stage for a third partition; rejected because it is a fork to maintain.
- **Read-only root = overlayroot with `recurse=0`, switched by `mtf-maint ro|rw` itself.** It adds or removes the single kernel argument `overlayroot=tmpfs:recurse=0` in cmdline.txt; exit code 10 means a reboot is needed. setup-pi installs `overlayroot`, rebuilds the initramfs and sets `auto_initramfs=1`. We do **not** use `raspi-config do_overlayfs`, for two reasons. It writes plain `overlayroot=tmpfs`, whose default `recurse=1` would also put a tmpfs over `/data` and lose the buffer, Tailscale state and Wi-Fi profiles at every reboot. And it makes `/boot/firmware` read-only, which would stop firstboot from applying and scrubbing later edits of mikethefreak.toml. firstboot still remounts the boot partition read-write if it ever finds it read-only. What must survive lives on `/data` through symlinks: `/var/lib/tailscale`, `/etc/NetworkManager/system-connections`, `/etc/mtf-node`, plus the node's buffer and state. tailscaled, NetworkManager and mtf-node have `RequiresMountsFor=/data`, because the `nofail` fstab line drops the usual local-fs ordering. Wi-Fi, token and Tailscale changes therefore apply without leaving read-only mode. Hostname, timezone and the ssh key change the root, so firstboot goes `mtf-maint rw` → reboot → apply → `mtf-maint ro` → reboot. A maintenance flag on /data records who asked: firstboot does not undo a manual `mtf-maint rw` (deploy-node, debugging).
- **Fresh card ordering:** NetworkManager and tailscaled require /data, which does not exist on the first boot, so they fail their dependency. firstboot restarts both once it has mounted /data, before loading the Wi-Fi profiles and before `tailscale up`. The test asserts this order.
- **S7 runs as a non-root user** (CI runners do). The read-only-boot test simulates the read-only mount with directory permissions, and it checks that precondition and fails loudly as root instead of passing for the wrong reason.
- **Root headroom:** the root partition keeps pi-gen's export margin (20 % of the content + 200 MB). Maintenance-mode work (deploy-node reinstalling the venv, a few apt upgrades) fits in that; a full OS upgrade is done by flashing a new image.
- **Secrets are scrubbed only after they worked.** A failed `tailscale up` keeps the auth key on the boot partition for the next boot, and the root stays writable until everything succeeds. Logs mask secrets. An invalid toml applies nothing and logs the reason to `/boot/firmware/mikethefreak-firstboot.log`. The image ships `mikethefreak.toml` with placeholders that fail validation until they are filled in.
- **Wi-Fi priority** maps to NetworkManager `autoconnect-priority`, where higher is preferred. The keyfiles are written directly, then `nmcli connection reload`.
- **User `mtf` with a random, never-stored password (locked).** OpenSSH is off and access is Tailscale SSH (`--ssh`). OpenSSH is enabled only when `ssh.authorized_key` is set.
- **chrony `makestep 1 -1`:** without an RTC the first sync can be days off; stepping at any time is correct for a car node (the node's Clock handles it, D-017).

## D-019 · 2026-12-10 · PWA
- **SvelteKit 3 + @vite-pwa/sveltekit 2:** Kit 3 drops `svelte.config.js` and `$lib`. Its options (adapter-static with the `index.html` fallback, version) go to `withPwa()` in `vite.config.ts`, which runs `sveltekit()` itself. `$lib` is replaced by the Node subpath import `#lib/*` in package.json. Alternative: pin Kit 2 and plugin 1, rejected because the spec asks for current pinned versions and Kit 2 is in maintenance.
- **Service worker:** `generateSW` with `kit: {adapterFallback: 'index.html', spa: true}`. `magicast` is pinned because the plugin needs it for generateSW. `globStrict: false` is set because the plugin always adds a `prerendered/**` pattern, which is empty in a SPA (the build prints a warning). `/api` and `/healthz` are excluded from navigation fallback and never cached. Caddy serves `index.html`, `sw.js` and the manifest with `no-cache` and `/_app/immutable` as immutable. The SW is registered only when `window.isSecureContext`.
- **Live store:** one EventSource with its own backoff (2→30 s), reconnecting on `visibilitychange`/`online`. Nulls from the api are dropped so slow PIDs carry forward. Trip duration and km come only from samples (`TripMeter`): the SSE status `last_ts` is display-only. Live means the last sample is under 6 s old.
- **Number format follows the UI mockup** (`14.1 V`, decimal point), not the Greek decimal comma.
- **Demo mode** (`?demo=1`, kept in sessionStorage) generates everything in the browser: live drive, trips, trip samples, evaluation. Nothing is sent to the server.
- **Υγεία / Ρυθμίσεις** were placeholders in M7; the screens, their forms and the S6 "settings validation" check came in M10 (D-021).
- **S6 runs against a non-secure origin.** Chromium opens `http://mtf.test:<port>`, mapped to 127.0.0.1, like the tailnet IP on the phone, so the test proves the app works with no service worker API at all. A separate test on 127.0.0.1 (a secure context) proves the SW registers and precaches no `/api`. The screenshots use an iPhone-sized viewport (390×844 @2x, el-GR, Europe/Athens). `make test-ui` writes them to `build/screenshots/` (the CI artifact), because tests must not modify tracked files. `make screenshots` refreshes the committed `docs/screenshots/`.
- **Web image:** a multi-stage build, `node:22.24.0-bookworm-slim` (`npm ci` from the lockfile) followed by `caddy:2.11.9-alpine`. Glibc is chosen so the native build tools (rolldown, lightningcss) match the lockfile.

## D-020 · 2026-12-10 · Rules engine and notifications
- **Rules as pure functions** (`mtf_worker/rules.py`) over a trip's samples, with parameters from `server/worker/rules.default.yaml`, merged key by key with the `rules` table (`params` jsonb). Unknown keys in the table are ignored. Not enough data gives `unknown`, never `ok`. The 7 keys are used everywhere: worker, api, UI (`lib/rules.ts`).
- **Baseline** is the previous N=20 closed trips of the device (the first 20, then rolling, because it is always "the 20 before this one"): p5–p95 per metric over warm samples (SQL `percentile_cont`), plus warm-up minutes and idle means read back from those trips' evaluations. Baseline-dependent checks (idle mean, warm-up vs similar IAT) need `min_trips: 3`, otherwise fixed limits. The p5–p95 band is stored in the evaluation detail for the UI (shown next to the value); the alerting limits stay the table's fixed thresholds plus the warm-up/idle baselines, since a p5–p95 band would flag 10 % of normal trips by construction.
- **When a trip is evaluated:** when it is finished (closed by the gap, or a later trip of the device exists) and `evaluated_at` is null or older than `updated_at`. Late backlog therefore re-evaluates the trip. The trip writer now leaves an unchanged trip row untouched, so `updated_at` means a real change. Trips are evaluated oldest first.
- **Notifications are stateless per pass.** For each rule, the newest known (not `unknown`) status is compared with the last status in `notifications_sent` (default `ok`). A difference is sent once; recovery to `ok` is a message too. Each channel keeps its own last-sent state (`notifications_sent.channel`): a row is written per channel only after that channel delivered, so a failed send (e.g. Telegram down while ntfy works) is retried on the next pass with no duplicates elsewhere. With no channel configured the worker logs a warning at startup and sends nothing. Consequence: if a fault appears and disappears between two passes (backlog), nothing is sent, because only the current state matters to the driver.
- **Channels:** ntfy (JSON publish to the root URL, priority 5 critical / 4 warning / 3 recovery, tag `rule-<key>`) and Telegram behind the same interface, on only when `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` are set.
- **`MTF_TRIP_GAP_S`** (default 300) exists only so the S2 fault test can close a trip in 15 s. It runs in its own stack; every other suite keeps 5 min. Alternative: a 5 min wait per trip (4 trips = 20+ min per run), rejected.
- **Emulator:** `/engine/start` now applies the parked time as soak (scaled by `--speedup`), so a restart after a long stop is a cold start like in the car.

## D-021 · 2026-12-10 · Υγεία + Ρυθμίσεις, fuel log
- **Editable thresholds:** only the limits a driver would tune: coolant warning/critical, fuel trim warning/critical, and the charging band. The form shows the UI mockup's four fields; the api also accepts the two critical limits. Other parameters (warm-up °C, sample minimums, sensor ranges) stay in `rules.default.yaml`, or in the `rules` table via psql (CUSTOMIZE). `PUT /api/rules` merges into the stored override (`params || new`).
- **Validation lives in the api** (`vehicle.py`): ranges, numbers only (not booleans, NaN or inf), and cross checks against the stored values (warning < critical, min < max). Errors are 422 `{detail: [{field, message}]}` with Greek messages, and nothing is stored if any field is bad. The form (`lib/forms.ts`) uses the same limits (sent by `GET /api/rules`) and messages, accepts a decimal comma, and shows a server 422 inline the same way. The S6 test proves both paths: a range error caught by the form, and a stale form rejected by the api.
- **The api reads rule defaults from the worker's `rules.default.yaml`** (copied into the api image as well): one source for defaults. The alternative, a defaults table seeded by a migration, would drift from the YAML.
- **Fuel calibration, fill-to-full:** between two fill-ups, the second one's litres are the fuel used over the odometer distance. The ratio of actual to estimated litres (trips with an estimate must cover ≥ 80 % of the distance) gives one factor, clamped to 0.5–1.5. Trips store the raw estimate (`fuel_l_raw`, at VE 0.80), so a new factor rescales l/100 km for all trips with no re-read of samples. The factor also corrects a MAF-based estimate. The UI shows VE = 0.80 × factor. Fill-ups must have an increasing odometer (422 otherwise).
- **Health screen:** checks from the last *evaluated* trip (the open trip has no evaluation yet); active DTCs come from the latest state per code; "last check" is `devices.dtc_checked_at`, updated by every ingest that carries a `dtc` list; the weekly LTFT is the mean at warm idle (coolant ≥ 80 °C, standstill, engine running) over the last 8 weeks, and a week without data is an empty bar.
- **Devices card:** name, software version (from ingest `sw`), last contact. The token is never shown: only its hash is stored (D-014).

## D-022 · 2026-12-10 · Grafana, HTTPS mode, emulator Bluetooth
- **Grafana** (profile `grafana`, off by default): provisioned datasource (the stack's database) and one dashboard from files (`server/grafana/provisioning/dashboards/json`), not editable in the UI: change the JSON in git. Panels read `samples_1m` (continuous aggregate, or the plain view without TimescaleDB), `trips` and `notifications_sent`. It connects as the `mtf` user. Alternative: a read-only role, rejected for now because its password would need another secret in `.env` and another init step; Grafana is reachable only on the tailnet, by Mike's devices (ACL).
- **HTTPS mode is one switch:** `MTF_HTTPS=1` in `.env`. `server/scripts/lib.sh` then adds `compose.https.yaml`, which publishes `HTTPS_PORT` (8443) on `TS_BIND_IP` and mounts `web/https.caddy` into `/etc/caddy/extra/`. The main Caddyfile imports that folder; it is empty by default (a glob with no files is valid), and the UI routes are one snippet shared by both sites, so HTTP and HTTPS cannot drift. The certificate comes from Caddy's own CA (`tls internal`) for `MTF_HTTPS_HOST` (default `TS_BIND_IP`; the MagicDNS name also works). `default_sni` is set because clients opening an IP send no SNI. `make https-ca` copies the root CA (read through the container) for the iPhone. The certificate covers that one name only: the phone must open exactly `MTF_HTTPS_HOST`. Alternative: `tailscale cert` / Tailscale Serve (a Let's Encrypt certificate for the MagicDNS name, no CA to install), rejected by the network model (no public certificates): they publish the machine and tailnet names in Certificate Transparency logs.
- **Global `auto_https disable_redirects`** instead of `off`, so an explicit `tls internal` site gets its certificate; the plain `:8080`/`:8081` sites have no hostname, so nothing else is issued. `skip_install_trust`: the container never touches a trust store.
- **Emulator `--bt-name NAME`** (with `--rfcomm`) runs `bluetoothctl` with a fixed script: alias, pairable, discoverable without timeout, `NoInputNoOutput` agent. It keeps running for the agent's sake and ends with the emulator. The RFCOMM serving path is tested with a TCP socket in place of the Bluetooth one (`make_socket`); the radio link itself is H2.

## D-023 · 2026-12-10 · Release 0.2.0
- **Version 0.2.0** in `VERSION` (the only place it lives: api, worker, node status, image name and `make dist` read it). Annotated tag `v0.2.0` created locally on the release commit, with the CHANGELOG section as its message; pushing it (which also builds the Pi image on GitHub) is for a human (H0).
- **Upgrade path from 0.1.0:** `make update` on the server (migrations 004 and 005 run at api start and only add columns, so existing data stays), `make deploy-node` for the Pi. The node's only change in 0.2: the `[sampler]` PID defaults are now taken from `protocol.FAST_PIDS/SLOW_PIDS` (same values), so a 0.1.0 image keeps working unchanged.
- **Docs are tested** (`tests/dist/test_docs.py`, in `make test`): the four Mermaid diagrams, every repo path in backticks, every `make` target and every relative link and anchor in ARCHITECTURE/CUSTOMIZE/README must exist.
- **What stays manual:** H1–H3 (real Pi, Bluetooth link, the car) and the iPhone side of HTTPS mode. These are listed in TESTING.md.

## D-024 · 2026-12-11 · Accent colour chosen in the app, stored on the server
- **Decision:** Ρυθμίσεις → Εμφάνιση offers a fixed palette (`server/web/src/lib/theme.ts`: purple, the UI mockup's default, plus blue, teal, pink, silver). The choice is stored on the server (`GET/PUT /api/ui`, table `ui_settings` key → jsonb, migration 006), so every device shows the same colour. The server stores only the id and refuses unknown ids (422, Greek message). localStorage caches the last id the server returned, and an inline script in `app.html` sets `--accent` from it before the first paint. On start-up the app asks the server and applies its answer. In demo mode nothing is sent to the server. Gauges, sparklines and the trip chart take the colour from one reactive value, not hard-coded hex.
- **Alternatives:** localStorage only (the first version; each device would differ, rejected by the user, who asked for it to be server-based); a free colour picker (any colour could clash with the status colours or be unreadable under the dark button text); a light theme (not asked for).
- **Why:** one choice for all of Mike's devices. The cache avoids a purple flash on every start, and the server stays the authority. Tests keep the three copies of the palette (theme.ts, app.html, ui.py) in step, and check WCAG AA contrast for every colour. The CUSTOMIZE example migrations moved to 007/008 because 006 is now taken.

## D-025 · 2026-12-11 · Release 0.3.0, fresh repository
- **Version 0.3.0:** the accent colour (D-024) is a user-visible feature with a migration, so this is a minor bump. Annotated tag `v0.3.0` on the release commit, with the CHANGELOG section as its message. Pushing it builds the Pi image on GitHub (image.yml, `v*` tags) and attaches it to the release.
- **Fresh repository:** the project starts again from one initial commit. The build history and its tags v0.1.0/v0.2.0 are not part of it, so v0.3.0 is the first tag here and the first release with a Pi image.
- **Upgrade from 0.2.0:** `make update` on the server (migration 006 only adds the `ui_settings` table). The node code did not change.

## D-026 · 2026-12-11 · One deployment file, make card, make doctor
- **Decision:** `deploy.toml` (gitignored, mode 600; template `deploy.example.toml`) holds every value a user chooses. `scripts/deploy.py` turns it into the two files that already existed, which stay the interfaces: `server/.env` for compose (`make init`) and the Pi's `mikethefreak.toml` on the card (`make card`). The three values that had to match by hand (server name, ingest port, device token) are now written once or generated. Secrets that are generated (database and Grafana passwords) and `TS_BIND_IP` stay owned by `init-host.sh`. Tuning keys (`DB_MEMORY`, worker interval) stay in `.env` only.
- **`make init` and existing values:** the keys deploy.toml manages are written in place, with inline comments kept. A value that is already there and differs is listed and applied only after `y` (or `--yes`). Without deploy.toml, `make init` behaves as in 0.3.0, so existing installs and the tests' `.env` are untouched. Tests point `MTF_DEPLOY_FILE` at a temp path so a developer's own deploy.toml never leaks in.
- **`make card` validates with the Pi's code:** it imports `node/setup/firstboot.py` and runs its `validate()` on the rendered card before it creates the device, so a short Wi-Fi password fails on the server and not in the car. It also refuses the example's placeholder passwords and a folder that has no `cmdline.txt`. For a device that exists already, it rotates the token only after confirmation (the old card stops sending). After writing, it blanks `tailscale_authkey` in deploy.toml: the key is single-use and expires, so it should not sit in a second place, and the next card needs a fresh key.
- **`make doctor`** (`scripts/doctor.py`) is on the server side only, by the user's choice: no status page in the app. `gather()` reads facts (`tailscale ip`, `compose ps`, the three ports on `TS_BIND_IP`, `devices.last_seen_at`/`sw`, free disk in `DATA_DIR`, the newest backup) and the pure `evaluate()` turns them into ✅/⚠️/❌ lines with a fix and a TROUBLESHOOTING section. `evaluate()` is unit-tested; S5 runs it against the real stack, including a stopped worker. `PI=<host>` adds `mtf-node status --json` over Tailscale SSH. It is optional because the ACL allows SSH to the Pi from Mike's devices, not from a tagged server.
- **Alternatives:** generating `.env` from scratch every time (it would lose hand edits and secrets); one file on the card for everything (the server needs its values before any card exists); a status page in the PWA (rejected by the user as too much).

## D-027 · 2026-12-11 · Υγεία → Σύστημα: read-only, host state from a host timer
- **Decision:** the app shows the system's health read-only (`GET /api/system`; the router has no other method), and every fix it names is a command to run on the server. It has three sources. (1) **Host:** `scripts/doctor.py --report` writes `${DATA_DIR}/status/doctor.json` (atomic rename, mode 644), from a systemd timer every 5 minutes. `make init` installs the timer after confirmation, for the user who runs it, with the repo path and env file filled in. The api reads the file through a read-only bind mount (`/status:ro`). It shows the report's age, so a stopped timer shows. The Pi lines are left out of this report. (2) **Pi:** `POST /ingest/status` on the ingest port (Caddy matcher extended), same token and rate limit as `/ingest`; contract `node-status.schema.json`. The newest report is kept in `devices.status` / `status_at`. (3) **Events:** api (refused uploads 401/413/422, never the token) and worker (failed notification, failed pass) write `events`. The same message within 10 minutes bumps `count`, and the worker keeps the newest 200. The worker also writes `worker_state.last_pass` after each pass.
- **Why not the api reading the host:** it would need the Docker socket (root on the host) or host mounts of `/proc`, the Tailscale socket and so on. A file written by the host and mounted read-only gives the same view with no new privilege. The user chose "read-only in the app, debugging only from the server".
- **Pi, compatibility both ways:** a separate route rather than a field in `/ingest`. An older server answers 404 to the report and the Pi retries every 15 minutes, while its samples are never affected. A newer Pi may add fields: the schema allows extra properties and the api drops them. Reports go out every minute, and at once when the problem list changes, from their own task, so a slow server never delays the watchdog.
- **Texts:** the host checks keep `make doctor`'s English detail (technical values: addresses, container states) under Greek section labels. The Pi lines are composed in Greek in `src/lib/system.ts` (unit-tested). The Pi's own problem strings stay as `mtf-node status` prints them.
- **Migrations for users from 100:** CUSTOMIZE's example migrations moved to 100/101, so project migrations (007 here) never collide with a user's again.
