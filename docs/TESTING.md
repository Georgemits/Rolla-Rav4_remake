# Δοκιμές

Δύο κατηγορίες: τα **αυτόματα τεστ** (S0–S7), που τρέχουν σε οποιονδήποτε υπολογιστή και στο GitHub CI,
και οι **δοκιμές με υλικό** (H1–H3), που κάνει άνθρωπος με το Pi και το αυτοκίνητο.

## Ορολογία

| Όρος | Τι είναι |
|---|---|
| **ELM327 emulator** (`sim/elm327/emulator.py`) | ψεύτικος αντάπτορας iCar2 μαζί με ψεύτικο ECU του Corolla, σε επίπεδο πρωτοκόλλου (TCP, PTY ή Bluetooth). Ο κώδικας του Pi μιλάει μαζί του όπως με τον πραγματικό. |
| **driving model** | μοντέλο οδήγησης (ρελαντί, επιτάχυνση, σταθερή ταχύτητα, φρενάρισμα, ζέσταμα). Με σταθερό seed δίνει πάντα τα ίδια δεδομένα. |
| **synthetic source** | πηγή δεδομένων μέσα στο Pi χωρίς αντάπτορα (`obd.mode = "synthetic"`), για τη δοκιμή στο γραφείο. |
| **fake node** (`sim/uplink/fake_node.py`) | στέλνει ρεαλιστικά δείγματα κατευθείαν στον server, χωρίς Pi. |
| **UI demo mode** | η εφαρμογή με `?demo=1`: όλα τα δεδομένα φτιάχνονται στον browser, χωρίς server. |
| **UI mockup** | το σχέδιο `reference/corolla-ui-mockup.html` που ακολουθεί η εφαρμογή. |

## Αυτόματα τεστ

Προετοιμασία μία φορά: `make deps` (Python 3.12, Docker, Node 22 για το UI).

| ID | Τι ελέγχει | Τι είναι αληθινό / τι προσομοιώνεται | Εντολή | Χρόνος |
|---|---|---|---|---|
| S0 | μονάδες κώδικα: πρωτόκολλο, sampler, ρολόι, buffer, uplink, api, worker, firstboot | κάθε module μόνο του | `make test` | ~2′ |
| S1 | ο κώδικας του Pi διαβάζει, κρατάει και στέλνει σωστά | αληθινός κώδικας κόμβου· ECU/αντάπτορας = emulator (TCP/PTY) | `make e2e-node` | ~1′ |
| S2 | όλη η αλυσίδα: οι τιμές στη βάση = ό,τι έστειλε ο emulator | κόμβος + docker compose + βάση | `make e2e` | ~3′ |
| S3 | διακοπή δικτύου: καμία απώλεια, κανένα διπλό | όπως S2, το δίκτυο κόβεται (`MTF_OUTAGE_S`, προεπιλογή 60 s) | `make e2e-outage` | ~3′ |
| S4 | λάθος ρολόι, μετά συγχρονισμός: σωστές ώρες στη βάση | όπως S2 | `make e2e-clock` | ~2′ |
| S5 | ο server: δεδομένα μένουν μετά από `down/up`, `make update`, θύρες μόνο στο `TS_BIND_IP` | compose + fake node | `make e2e-server` | ~5′ |
| S6 | η εφαρμογή σε Chromium: σελίδες, δείκτες, demo, offline, χωρίς σφάλματα κονσόλας | compose + fake node + Playwright | `make test-ui` | ~3′ |
| S7 | πρώτη εκκίνηση του Pi και κατασκευή image | `firstboot.py` με ψεύτικο boot partition και ψεύτικα `nmcli`/`tailscale`· `setup-pi.sh` σε Debian Bookworm container | `make test-image` | ~1′ |

- Τα τεστ με docker φτιάχνουν δικό τους, προσωρινό stack (`127.0.0.1`, τυχαίες θύρες) και το σβήνουν στο τέλος· δεν αγγίζουν τον server που τρέχει.
- Τα screenshots του S6 γράφονται στο `build/screenshots/`. Το `make screenshots` ανανεώνει τα `docs/screenshots/`.
- Το image του Pi (`make image`) χτίζεται στο GitHub (`.github/workflows/image.yml`) όταν ανεβαίνει tag `v*`.

### Οι προσομοιωτές με το χέρι

```sh
python3 -m sim.elm327.emulator --tcp 35000 --seed 1 --control-port 35080     # ψεύτικος αντάπτορας
curl -X POST 127.0.0.1:35080/fault/overheat                                   # βλάβη: υπερθέρμανση
python3 -m sim.uplink.fake_node --endpoint http://<server>:8081/ingest --token <T> --trips 3 --speedup 20
```
Βλάβες: `overheat`, `lean`, `weak-alternator`, `dtc`, `drop`, `slow`, `garbled`, `stopped`, `no-ecu` (`--help` για όλες).

## Δοκιμές με υλικό (H1–H3)

Γίνονται με τη σειρά. Σε κάθε βήμα: τι κάνεις, τι πρέπει να δεις στο `mtf-node status`, και τι κάνεις αν διαφέρει.
Η εντολή, από υπολογιστή ή κινητό στο tailnet:

```sh
tailscale ssh mtf@mikethefreak-pi mtf-node status
```

### H0. Το image

1. Το έτοιμο image είναι στο τελευταίο release στο GitHub. Για νέο: ανέβασε ένα tag έκδοσης (π.χ. `v0.5.0`),
   ή *Actions → image → Run workflow* για δοκιμαστικό build χωρίς release.
2. Μετά από ~30–60′, κατέβασε το `mikethefreak-pi-v<έκδοση>.img.xz` (+ `.sha256`) από το release (ή από τα
   artifacts του run, για δοκιμαστικό build).

### H1. Το Pi στο γραφείο (χωρίς αυτοκίνητο)

1. Γράψε την κάρτα και συμπλήρωσε το `mikethefreak.toml` όπως στο [INSTALL_PI](INSTALL_PI.md), αλλά βάλε
   `mode = "synthetic"` στο `[obd]`. Βάλε ρεύμα.
2. Μετά από 2–3 λεπτά, έλεγξε:
   - στο `bootfs`, το `mikethefreak-firstboot.log` τελειώνει με επιτυχία και χωρίς σφάλματα·
   - στο `mikethefreak.toml`, οι κωδικοί, το authkey και το token έγιναν `"applied"`·
   - στο Tailscale admin, το `mikethefreak-pi` εμφανίζεται με tag `tag:car`.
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
4. Η εφαρμογή στο κινητό δείχνει **Live** και κινούμενους δείκτες. Στο **Υγεία → Σύστημα** το Pi εμφανίζεται
   με «Συνδεδεμένος» (synthetic) και την ίδια έκδοση με τον server, και ο server χωρίς ❌.
5. Σύστημα μόνο για ανάγνωση: `findmnt /` δείχνει `overlay` και `findmnt /data` δείχνει `ext4` (όχι overlay).
6. Άλλαξε ένα Wi-Fi στο `mikethefreak.toml`, ξαναβάλε την κάρτα: το νέο Wi-Fi δουλεύει και ο νέος κωδικός γίνεται `"applied"`.
7. Βγάλε το ρεύμα απότομα πέντε φορές στη σειρά, με 1 λεπτό ανάμεσα: κάθε φορά ξεκινάει κανονικά, `dropped` μένει 0.

| Αν… | Τότε |
|---|---|
| δεν εμφανίζεται στο Tailscale | δες το log: λάθος Wi-Fi ή authkey (πρέπει pre-approved, όχι χρησιμοποιημένο). Σε αργό hotspot μία αποτυχία και ξαναδοκιμή στην επόμενη εκκίνηση είναι φυσιολογικές. |
| `Upload : last OK never …`, `State : ATTENTION` και από κάτω `- upload failing: …: HTTP 401` | λάθος token: `server/scripts/rotate-token.sh mikethefreak-pi`, νέο token στο toml |
| `Upload` αποτυγχάνει με timeout | ο server δεν φτάνεται στη 8081: ACL (`tag:car` → `tcp:8081`) και `make ps` στον server |
| `Clock : NOT synced` για πάνω από 5′ | δεν υπάρχει internet· τα δεδομένα κρατιούνται, ξανακοίτα με δίκτυο |

### H2. Pi ↔ laptop με αληθινό Bluetooth

Ο laptop (Linux με BlueZ) κάνει τον αντάπτορα iCar2.
1. Στον laptop, από τον φάκελο του project:
   `sudo python3 -m sim.elm327.emulator --rfcomm 1 --bt-name OBDII --seed 1 --control-port 35080`.
   Το `--bt-name` δίνει στον laptop το όνομα `OBDII`, τον κάνει ορατό και έτοιμο για σύζευξη, και ανοίγει
   ένα agent που δέχεται τη σύζευξη χωρίς ερώτηση (θέλει το `bluetoothctl`, πακέτο `bluez`). Το μήνυμα
   «could not register the SPP SDP record» σημαίνει ότι λείπει το `sdptool`: δεν πειράζει, το Pi δοκιμάζει
   το κανάλι 1.
2. Άφησέ το ανοιχτό. Με Ctrl-C σταματούν μαζί ο emulator και το agent. Έλεγχος σε άλλο τερματικό:
   `bluetoothctl show` δείχνει `Alias: OBDII`, `Discoverable: yes`, `Pairable: yes`.
3. Βάλε την κάρτα του Pi στον υπολογιστή και στο `mikethefreak.toml` (bootfs) βάλε `#` μπροστά από το
   `mode = "synthetic"`. Ξαναβάλε την κάρτα και ξεκίνα το Pi: η πρώτη εκκίνηση βλέπει την αλλαγή και γράφει
   ξανά τις ρυθμίσεις του `mtf-node`. (Μην αλλάζεις με το χέρι το `/etc/mtf-node/config.toml`: ξαναγράφεται
   από το toml σε κάθε αλλαγή.)
4. Σε ~1′ το `mtf-node status` δείχνει `OBD : connected  mode=bluetooth  adapter=ELM327 v2.1  mac=<του laptop>`
   (το `adapter` είναι η απάντηση του αντάπτορα στο `ATZ`, όχι το όνομα Bluetooth)
   και τα δείγματα ανεβαίνουν. `curl -X POST 127.0.0.1:35080/fault/drop` στον laptop: η σύνδεση πέφτει,
   το status λέει `reconnecting` και μέσα σε λίγα δευτερόλεπτα ξανά `connected`.

| Αν… | Τότε |
|---|---|
| μένει `pairing` | ο laptop δεν είναι discoverable ή το όνομα δεν ταιριάζει με τα `name_hints` (`OBDII`, `V-LINK`, `iCar2`) |
| η σύζευξη αποτυγχάνει | το agent του laptop δεν δέχτηκε το PIN· `sudo mtf-pair-obd` στο Pi για νέα προσπάθεια |

### H3. Στο αυτοκίνητο

Ακολούθησε το [INSTALL_CAR](INSTALL_CAR.md), ενότητα «Πρώτη διαδρομή». Επιπλέον:
1. Ρελαντί 5′ με ζεστή μηχανή: ψυκτικό 85–95 °C, τάση 13.8–14.5 V, LTFT μέσα στο ±10 %.
2. Μια διαδρομή 10′ με hotspot κινητού: στην εφαρμογή, η διαδρομή εμφανίζεται με σωστά χιλιόμετρα (σύγκρινε με το οδόμετρο, ±5 %).
3. Κλείσε τη μηχανή, κλειδί έξω: το Pi σβήνει· στην επόμενη εκκίνηση συνεχίζει κανονικά.
