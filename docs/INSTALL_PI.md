# Installing the Raspberry Pi

The Pi works on its own: it gets power when the key is turned, connects to the OBD adapter over Bluetooth,
writes the data to the card and sends it to the server when it finds Wi-Fi (home or phone hotspot).

## 1. What you need

- Raspberry Pi 5 (or 4) in a case with cooling (small fan or heatsink: in summer the car gets very hot).
- microSD card, 16 GB or larger, good quality (A1/A2).
- Optional: DS3231 real-time clock (see §6).

## 2. Writing the card

1. Download `mikethefreak-pi-v<version>.img.xz` and the `.sha256` from the GitHub release.
   Check (optional): `sha256sum -c mikethefreak-pi-v<version>.img.xz.sha256`.
2. Raspberry Pi Imager → *Choose OS* → *Use custom* → the `.img.xz` file → the card → *Next*.
3. At the question "Would you like to apply OS customisation settings?" answer **No**.
   The Imager settings are not used; everything is done from `mikethefreak.toml`.

## 3. The `mikethefreak.toml` file

Take the card out and put it back into the computer. The `bootfs` drive appears.

**The easy way:** `make card BOOT=/media/$USER/bootfs` on the server, with the values from `deploy.toml`
([QUICKSTART step 3](QUICKSTART.md#steps)). It checks them, creates the token and writes the file by itself.

**By hand:** open `mikethefreak.toml` with a plain text editor (not Word):

| Field | What you put |
|---|---|
| `hostname` | name on the tailnet, e.g. `mikethefreak-pi` |
| `timezone` | `Europe/Athens` |
| `[[wifi]]` | one block per network: `ssid`, `psk` (password, 8–63 characters, or `""` for an open network), `priority` (higher = preferred) |
| `[tailscale] authkey` | the `tskey-auth-…` key (pre-approved, not reusable, tag `tag:car`); create it **shortly before the first boot**: it expires (90 days at most). It is needed only once; after that the Pi stays on the tailnet with no expiry |
| `[server] host` | the server's name on the tailnet (MagicDNS), e.g. `mike-server` |
| `[server] token` | the token from `server/scripts/create-device.sh` |
| `[obd] name_hints`, `pin` | leave them as they are for the Vgate iCar2 (PIN `1234`) |
| `[obd] mode` | leave it commented out; `"synthetic"` only for a test at the desk (see TESTING, H1) |
| `[ssh] authorized_key` | optional: a public SSH key, if you also want normal SSH besides Tailscale SSH |

Save, safely eject and put the card in the Pi.

## 4. The first boot

On the first boot the Pi:
1. creates the data partition (`/data`) in the rest of the card's space;
2. sets up the Wi-Fi networks and joins Tailscale with the authkey;
3. writes the `mtf-node` settings;
4. replaces the secrets (Wi-Fi passwords, authkey, token) in `mikethefreak.toml` with `"applied"`;
5. makes the system **read-only** and reboots (once, or twice if the hostname/timezone changed).

This takes 1–3 minutes. The log file is on `bootfs`: **`mikethefreak-firstboot.log`**
(no secrets). If something failed, it says which step and why; the secrets are not deleted until they
succeed, so you only need to fix the toml and put the card back.

> On a slow hotspot the first `tailscale up` may take long and fail once. That is normal:
> the key is kept and the next boot tries again.

## 5. Changes later

- **New Wi-Fi or new password:** put the card in the computer, add or change a `[[wifi]]` in
  `mikethefreak.toml` (the other `"applied"` values stay as they are), put the card back. It is applied at boot.
- **New token:** on the server `server/scripts/rotate-token.sh mikethefreak-pi`, and the new token goes in `[server] token`.
  Or, for a whole new card: a new authkey in `deploy.toml` and `make card BOOT=…` (it asks before changing the token).
- **Read-only system:** the root is protected so that a power cut does not damage the card;
  the data, Tailscale and the Wi-Fi networks live in `/data`, which stays a normal disk. For maintenance:
  `sudo mtf-maint rw --reboot` (writable after the reboot), and then `sudo mtf-maint ro --reboot`.
  `make deploy-node HOST=mikethefreak-pi` (new code version from the server) does this by itself.
- **New image:** for big upgrades you write the card again (§2–3). Data not yet
  uploaded is lost, so first let the Pi sync (`mtf-node status`: `Buffer : 0 rows waiting`).

## 6. DS3231 clock (optional)

Without a clock, the Pi does not know the time until it finds a network. Samples are kept as normal and
corrected automatically once the clock syncs, so it is **not required**. If you want the correct time from
the first moment:
1. Connect the DS3231 to pins 1 (3.3V), 3 (SDA), 5 (SCL), 9 (GND).
2. Put the Pi in maintenance (`sudo mtf-maint rw --reboot`) and in `/boot/firmware/config.txt`, in the
   `# mikethefreak` block, remove the `#` from the lines `dtparam=i2c_arm=on` and `dtoverlay=i2c-rtc,ds3231`.
3. `sudo mtf-maint ro --reboot`. Check: `sudo hwclock -r` shows the time.

## 7. Check

```sh
tailscale ssh mtf@mikethefreak-pi mtf-node status
```
From the server, `make doctor` shows when the Pi last sent data and with which version.
Without SSH: in the app, **Υγεία → Σύστημα** (Health → System) shows the last status the Pi sent (the same as
`mtf-node status`, within a minute).
Example of correct output in [TESTING.md](TESTING.md#h1-the-pi-at-the-desk-no-car). For problems see [TROUBLESHOOTING](TROUBLESHOOTING.md), and:
`journalctl -u mtf-node -e`, `journalctl -u mtf-firstboot`, and `mtf-node status --json`.
