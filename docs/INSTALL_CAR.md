# Fitting it in the car (Corolla 1.4 VVT-i, 2000)

## 1. The OBD port

- It is **on the driver's side, under the dashboard, above the pedals, left of the steering
  column**. It is white, with 16 pins.
- Check with a torch that there are pins in positions **4, 5, 7 and 16**. Pin 7 is the K-line (ISO 9141-2) that
  this car uses; without it there is no communication.

## 2. Testing the adapter on its own (before the Pi)

1. Plug the Vgate iCar2 into the OBD port, turn the key to **ON** (or start the engine).
2. On the phone install the **Car Scanner** app, pair with the adapter over Bluetooth (PIN **1234**)
   and connect.
3. If you see RPM and coolant temperature, the adapter and the car are fine.
4. **Disconnect** Car Scanner and forget the pairing on the phone: the adapter accepts one connection at a time.

## 3. Powering the Pi

- From a **good USB-C cigarette-lighter charger, at least 3 A / 15 W** (with PD, even better) and a good cable.
- Check that the lighter socket **turns off when you remove the key** and turns on at ACC. If it stays
  on all the time, the Pi will drain the battery.
- **Never from OBD pin 16**: it always has power and drains the battery.
- Cutting the power with the key is safe: the system is read-only and the data
  is written safely.

## 4. Where it goes

- **Glovebox or under a seat**, not under the dashboard near the pedals.
- A ventilated case; for a Pi 5 with active cooling or a heatsink case (in a Greek summer the cabin goes above 60 °C).
- Not in direct sun (e.g. on top of the dashboard).
- A Bluetooth distance of 1–2 m from the OBD port is fine.
- The cable runs along the plastic trim with cable ties, **never near the pedals or the steering column**.

## 5. Fuses (for information)

- The interior fuse box is behind the storage compartment on the driver's side.
- The lighter socket is on the **"CIG" 15 A** fuse, which **also feeds the airbag system (SRS)**.
  Don't replace the fuse with a bigger one.
- An "add-a-fuse" (separate supply) is optional and a job for a car electrician; see
  the diagram on the fuse box cover.

## 6. First drive

The first **~30 seconds** after the key are not recorded (the Pi is booting). The first time, the
adapter pairs by itself; wait about 1 minute.

From a laptop with Tailscale:

```sh
tailscale ssh mtf@mikethefreak-pi mtf-node status
```

Simpler from the iPhone: in the app, **Υγεία → Σύστημα** (Health → System) shows the same (adapter, clock, buffer,
problems), as long as the Pi has a network. Without a network, or for all the details, use SSH: with Tailscale
on, in an SSH app such as Termius, connect to `mtf@mikethefreak-pi` and run `mtf-node status`. The first time (and
periodically) Tailscale asks for confirmation in the browser.

| Check | Correct | If not |
|---|---|---|
| `OBD :` | `connected`, `adapter=ELM327 v…` (the adapter's reply) | `pairing`: adapter in the port, key ON; `no-ecu`: key at ON (not ACC); `sudo mtf-pair-obd` for a new pairing |
| `supported=` | PID codes, e.g. `01,04,05,0C,0D,…` | if empty, the ECU is not answering: try again with the engine running |
| `Sampling :` | the sample count goes up, `last` 0–2 s ago | `journalctl -u mtf-node -e` |
| `Upload :` | `last OK` a few seconds ago (with Wi-Fi/hotspot) | without a network the samples stay in the `Buffer` and upload later: normal |
| `Clock :` | `synced` | without a network it has not synced yet: normal, the samples are corrected later |
| `State :` | `OK` | the lines below say what is missing. Right after the key, without a network, `ATTENTION` with "clock not synced" is normal |

After the drive, at home, the app's **Διαδρομές** (Trips) tab shows the trip within 1–2 minutes of the moment
the Pi finds Wi-Fi.

If anything above does not match: [TROUBLESHOOTING](TROUBLESHOOTING.md#2-obd-adapter-and-car).

> ⚠️ Don't use the app or SSH while driving.
