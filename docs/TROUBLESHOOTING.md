# When something doesn't work

Always start with `make doctor` on the server: it checks the whole system, and for each ❌ it says what to do
and which section here explains it. The app shows the same things under **Υγεία → Σύστημα** (Health → System, read-only):
the server every 5 minutes, the last status the Pi sent, and recent errors.

```sh
make doctor                       # server, ports, containers, when the Pi last reported, disk, backup
make doctor PI=mikethefreak-pi    # from a laptop on the tailnet: also asks the Pi itself (mtf-node status)
tailscale ssh mtf@mikethefreak-pi mtf-node status    # the Pi only, in detail
```

On the iPhone, the Tailscale app has no command line: use an SSH app (e.g. Termius)
to `mtf@mikethefreak-pi`, with Tailscale on.

## 1. First boot of the Pi

| If… | Then |
|---|---|
| the Pi doesn't show up in Tailscale | Put the card in your computer and read `mikethefreak-firstboot.log` on `bootfs`: it says which step failed. Usually it is a wrong Wi-Fi password, or an authkey that is not pre-approved, was already used, or has expired (Tailscale admin → Settings → Keys: make a new one and write it in the toml). |
| on a slow hotspot the first `tailscale up` failed | Normal: the key is kept and the next boot tries again. |
| the secrets in `mikethefreak.toml` did not become `"applied"` | A step failed, and the secrets are not erased until it succeeds. Fix the toml and put the card back. |
| I changed Wi-Fi and it doesn't see it | Add or change a `[[wifi]]` block in the toml (the other `"applied"` ones stay as they are). It applies on the next boot. |

Details: [INSTALL_PI](INSTALL_PI.md).

## 2. OBD adapter and car

| `mtf-node status` | What it means / what to do |
|---|---|
| `OBD : pairing` | The adapter was not found: is it plugged in, key at ON? Is Car Scanner on the phone maybe still connected? The adapter accepts one connection at a time. Its name must match the `name_hints` (`OBDII`, `V-LINK`, `iCar2`). |
| pairing fails | `sudo mtf-pair-obd` on the Pi to pair again (PIN `1234`). |
| `OBD : no-ecu` | The adapter answers, the car doesn't: key at **ON** (not ACC), or start the engine. |
| `supported=` empty | The ECU reported no measurements: try again with the engine running. |
| `Sampling` doesn't go up | `journalctl -u mtf-node -e` on the Pi. |
| it doesn't work with Car Scanner either | A problem with the OBD port or the adapter: pin 7 (K-line) must be there. See [INSTALL_CAR §1](INSTALL_CAR.md#1-the-obd-port). |
| the Pi stays on with the engine off | The lighter socket has power all the time: it will drain the battery. You need a socket that switches off with the key. Never take power from OBD pin 16. |

## 3. Data upload

| `mtf-node status` | What it means / what to do |
|---|---|
| `Upload` fails, no network | Normal: samples stay in the `Buffer` and upload as soon as it finds Wi-Fi or a hotspot. |
| `HTTP 401` | Wrong token. On the server: `server/scripts/rotate-token.sh mikethefreak-pi`, and put the new token in `[server] token` in the toml. |
| timeout | The Pi can't reach port 8081 on the server. Check the Tailscale ACL (`tag:car` → `tcp:8081`) and that the server is running (`make ps`). |
| `Clock : NOT synced` | No internet yet. Samples are kept and get the right time as soon as the clock syncs. |
| `State : ATTENTION` right after turning the key | Until it finds a network, "clock not synced" is normal. |
| the trip doesn't show in the app | A trip closes 5′ after the last sample. After each trip, let the Pi find Wi-Fi, and wait 1–2 minutes. |

## 4. Server

| If… | Then |
|---|---|
| a container is not `healthy` | `make logs` to see why, then `make up`. |
| `make init` or `make card` says "deploy.toml has problems" | Fix what it lists, at the place it names (e.g. `car.wifi`), and run it again. Nothing has been changed. |
| `make init` says "deploy.toml changes these values" | `server/.env` was edited by hand. If `deploy.toml` is right, answer `y` and run `make up`. |
| `make card` says "exists already" | The device already exists on the server. With `y` it gets a new token and the old card stops sending. |
| in Σύστημα (System): "Δεν υπάρχει ακόμα αναφορά" (No report yet) or "σταμάτησε;" (stopped?) | The `make doctor` timer isn't running. `make init` (answer "yes" to the timer), or `systemctl status mtf-doctor.timer`. |
| in Σύστημα: "Αυτό το Pi δεν στέλνει κατάσταση" (This Pi doesn't send status) | The Pi has a version older than 0.5.0: `make deploy-node HOST=mikethefreak-pi`. |
| `make init` can't find an IP | Tailscale isn't running on the server: `sudo tailscale up` and `make init` again. |
| after a server reboot the stack doesn't come up | Docker started before Tailscale. `make init` offers a drop-in that fixes it: run it again and answer "yes". |
| a migration failed halfway | [CUSTOMIZE §7](CUSTOMIZE.md#7-database-maintenance). |
| I want a backup | `make backup`. Restore with `server/scripts/restore.sh <file>`. |

## 5. Phone app

| If… | Then |
|---|---|
| "Δεν βρίσκω τον server. Είναι ανοιχτό το Tailscale;" (Can't find the server. Is Tailscale on?) | Open Tailscale on the phone and try again. |
| it opens but doesn't show **Live** | The car isn't sending right now: it is off or has no network. Trips show as usual. |
| I want to see it without the car | `http://<server>:8080/?demo=1` (exit with `?demo=0`). |
| notifications don't arrive | In the ntfy app: subscribe to `http://<server>:8082/corolla`, with Tailscale on. They only arrive when the state of a check **changes**. |
| I want it to work offline too | It needs HTTPS: [CUSTOMIZE §5](CUSTOMIZE.md#5-https-optional). |

## Useful logs

| Where | Command |
|---|---|
| Pi: service | `journalctl -u mtf-node -e` |
| Pi: first boot | `journalctl -u mtf-firstboot` or `mikethefreak-firstboot.log` on `bootfs` |
| Pi: full status | `mtf-node status --json` |
| Server | `make logs`, `make ps` |
