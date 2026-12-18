# Testing

Two kinds: the **automated tests** (S0–S7), which run on any computer and in GitHub CI,
and the **hardware tests** (H1–H3), which a person does with the Pi and the car.

## Terms

| Term | What it is |
|---|---|
| **ELM327 emulator** (`sim/elm327/emulator.py`) | a fake iCar2 adapter plus a fake Corolla ECU, at protocol level (TCP, PTY or Bluetooth). The Pi code talks to it as it does to the real one. |
| **driving model** | a driving model (idle, acceleration, steady speed, braking, warm-up). With a fixed seed it always gives the same data. |
| **synthetic source** | a data source inside the Pi with no adapter (`obd.mode = "synthetic"`), for the desk test. |
| **fake node** (`sim/uplink/fake_node.py`) | sends realistic samples straight to the server, without a Pi. |
| **UI demo mode** | the app with `?demo=1`: all data is made in the browser, without a server. |
| **UI mockup** | the design `reference/corolla-ui-mockup.html` that the app follows. |

## Automated tests

One-time setup: `make deps` (Python 3.12, Docker, Node 22 for the UI).

| ID | What it checks | What is real / what is simulated | Command | Time |
|---|---|---|---|---|
| S0 | code units: protocol, sampler, clock, buffer, uplink, api, worker, firstboot | each module on its own | `make test` | ~2′ |
| S1 | the Pi code reads, keeps and sends correctly | real node code; ECU/adapter = emulator (TCP/PTY) | `make e2e-node` | ~1′ |
| S2 | the whole chain: the values in the database = what the emulator sent | node + docker compose + database | `make e2e` | ~3′ |
| S3 | network outage: no loss, no duplicates | as S2, the network is cut (`MTF_OUTAGE_S`, default 60 s) | `make e2e-outage` | ~3′ |
| S4 | wrong clock, then sync: correct times in the database | as S2 | `make e2e-clock` | ~2′ |
| S5 | the server: data survives `down/up`, `make update`, ports only on `TS_BIND_IP` | compose + fake node | `make e2e-server` | ~5′ |
| S6 | the app in Chromium: pages, gauges, demo, offline, no console errors | compose + fake node + Playwright | `make test-ui` | ~3′ |
| S7 | Pi first boot and image build | `firstboot.py` with a fake boot partition and fake `nmcli`/`tailscale`; `setup-pi.sh` in a Debian Bookworm container | `make test-image` | ~1′ |

- The docker tests build their own temporary stack (`127.0.0.1`, random ports) and remove it at the end; they do not touch the running server.
- S6 screenshots are written to `build/screenshots/`. `make screenshots` refreshes `docs/screenshots/`.
- The Pi image (`make image`) is built on GitHub (`.github/workflows/image.yml`) when a `v*` tag is pushed.

### The simulators by hand

```sh
python3 -m sim.elm327.emulator --tcp 35000 --seed 1 --control-port 35080     # fake adapter
curl -X POST 127.0.0.1:35080/fault/overheat                                   # fault: overheating
python3 -m sim.uplink.fake_node --endpoint http://<server>:8081/ingest --token <T> --trips 3 --speedup 20
```
Faults: `overheat`, `lean`, `weak-alternator`, `dtc`, `drop`, `slow`, `garbled`, `stopped`, `no-ecu` (`--help` for all).

## Hardware tests (H1–H3)

Do them in order. For each step: what you do, what you should see in `mtf-node status`, and what to do if it differs.
The command, from a computer or phone on the tailnet:

```sh
tailscale ssh mtf@mikethefreak-pi mtf-node status
```

### H0. The image

1. The ready-made image is in the latest release on GitHub. For a new one: push a version tag (e.g. `v0.5.0`),
   or *Actions → image → Run workflow* for a test build without a release.
2. After ~30–60′, download `mikethefreak-pi-v<version>.img.xz` (+ `.sha256`) from the release (or from the
   run's artifacts, for a test build).

### H1. The Pi at the desk (no car)

1. Write the card and fill in `mikethefreak.toml` as in [INSTALL_PI](INSTALL_PI.md), but set
   `mode = "synthetic"` in `[obd]`. Power it on.
2. After 2–3 minutes, check:
   - in `bootfs`, `mikethefreak-firstboot.log` ends with success and no errors;
   - in `mikethefreak.toml`, the passwords, the authkey and the token became `"applied"`;
   - in the Tailscale admin, `mikethefreak-pi` shows up with tag `tag:car`.
3. `mtf-node status`:
   ```
   mtf-node 0.5.0  (up 3 min)
   OBD       : connected  mode=synthetic  adapter=synthetic driving model  mac=-
               supported=01,04,05,06,07,0B,0C,0D,0F,10,11,1F,20  disabled=-
   Sampling  : 640 samples, last 0 s ago  rpm=812 kph=0 coolant=54°C
   DTC       : none
   Buffer    : 0 rows waiting, 0 waiting for the clock, 0 dropped
   Upload    : last OK 2 s ago via http://mike-server:8081/ingest; accepted 640, duplicates 0, quarantined 0
   Clock     : synced  boot=3f9c2a1e
   State     : OK
   ```
4. The app on the phone shows **Live** and moving gauges. In **Υγεία → Σύστημα** (Health → System) the Pi shows up
   as "Συνδεδεμένος" (Connected) (synthetic) with the same version as the server, and the server has no ❌.
5. Read-only system: `findmnt /` shows `overlay` and `findmnt /data` shows `ext4` (not overlay).
6. Change a Wi-Fi in `mikethefreak.toml`, put the card back: the new Wi-Fi works and the new password becomes `"applied"`.
7. Pull the power abruptly five times in a row, 1 minute apart: each time it starts normally, `dropped` stays 0.

| If… | Then |
|---|---|
| it does not show up in Tailscale | check the log: wrong Wi-Fi or authkey (must be pre-approved, not used). On a slow hotspot, one failure and a retry on the next boot are normal. |
| `Upload : last OK never …`, `State : ATTENTION` and below it `- upload failing: …: HTTP 401` | wrong token: `server/scripts/rotate-token.sh mikethefreak-pi`, new token in the toml |
| `Upload` fails with a timeout | the server cannot be reached on 8081: ACL (`tag:car` → `tcp:8081`) and `make ps` on the server |
| `Clock : NOT synced` for more than 5′ | there is no internet; the data is kept, check again with a network |

### H2. Pi ↔ laptop with real Bluetooth

The laptop (Linux with BlueZ) plays the iCar2 adapter.
1. On the laptop, from the project folder:
   `sudo python3 -m sim.elm327.emulator --rfcomm 1 --bt-name OBDII --seed 1 --control-port 35080`.
   `--bt-name` gives the laptop the name `OBDII`, makes it visible and ready to pair, and starts
   an agent that accepts pairing without asking (needs `bluetoothctl`, package `bluez`). The message
   "could not register the SPP SDP record" means `sdptool` is missing: that is fine, the Pi tries
   channel 1.
2. Leave it running. Ctrl-C stops both the emulator and the agent. Check in another terminal:
   `bluetoothctl show` shows `Alias: OBDII`, `Discoverable: yes`, `Pairable: yes`.
3. Put the Pi's card in the computer and in `mikethefreak.toml` (bootfs) put `#` in front of
   `mode = "synthetic"`. Put the card back and start the Pi: first boot sees the change and rewrites
   the `mtf-node` settings. (Don't edit `/etc/mtf-node/config.toml` by hand: it is rewritten
   from the toml on every change.)
4. In ~1′ `mtf-node status` shows `OBD : connected  mode=bluetooth  adapter=ELM327 v2.1  mac=<the laptop's>`
   (`adapter` is the adapter's answer to `ATZ`, not the Bluetooth name)
   and the samples upload. `curl -X POST 127.0.0.1:35080/fault/drop` on the laptop: the link drops,
   status says `reconnecting` and within a few seconds `connected` again.

| If… | Then |
|---|---|
| it stays at `pairing` | the laptop is not discoverable or the name does not match the `name_hints` (`OBDII`, `V-LINK`, `iCar2`) |
| pairing fails | the laptop's agent did not accept the PIN; `sudo mtf-pair-obd` on the Pi for another try |

### H3. In the car

Follow [INSTALL_CAR](INSTALL_CAR.md), section "First drive". In addition:
1. Idle 5′ with a warm engine: coolant 85–95 °C, voltage 13.8–14.5 V, LTFT within ±10 %.
2. A 10′ drive on a phone hotspot: in the app, the trip shows up with correct kilometres (compare with the odometer, ±5 %).
3. Turn the engine off, key out: the Pi shuts down; on the next start it carries on normally.
