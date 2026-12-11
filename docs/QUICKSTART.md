# Γρήγορο στήσιμο

Μία σελίδα, με τη σειρά. Για λεπτομέρειες: [INSTALL_PI](INSTALL_PI.md), [INSTALL_CAR](INSTALL_CAR.md), [TESTING](TESTING.md).
Αν κάτι κολλήσει: [TROUBLESHOOTING](TROUBLESHOOTING.md).

## Τι χρειάζεσαι

| | Τι | Σημειώσεις |
|---|---|---|
| ✅ | **Raspberry Pi 5 ή 4** | οποιαδήποτε μνήμη· βρίσκει μόνο του ποιο μοντέλο είναι |
| ✅ | **Θήκη με ψύξη** | ανεμιστηράκι ή θήκη-ψήκτρα: το καλοκαίρι το αυτοκίνητο ξεπερνά τους 60 °C |
| ✅ | **Κάρτα microSD 16 GB+** | καλής ποιότητας (A1/A2) |
| ✅ | **Vgate iCar2 Bluetooth** | ELM327, Bluetooth Classic (όχι η έκδοση BLE/Wi-Fi), PIN `1234` |
| ✅ | **Φορτιστής USB-C αναπτήρα** | τουλάχιστον 3 A / 15 W, ιδανικά με PD, και καλό καλώδιο |
| ✅ | **Server στο σπίτι** | Linux με Docker, Docker Compose και Tailscale |
| ✅ | **Λογαριασμός Tailscale** | ο δωρεάν αρκεί· στο tailnet μπαίνουν ο server, το Pi και το κινητό |
| ➕ | Ρολόι DS3231 | προαιρετικό: σωστή ώρα από την πρώτη στιγμή ([INSTALL_PI §6](INSTALL_PI.md#6-ρολόι-ds3231-προαιρετικό)) |
| ➕ | Μπαταρία RTC για Pi 5 | προαιρετικό, στο J5· το ίδιο όφελος με το DS3231 |

## Βήματα

1. **Server**
   ```sh
   git clone https://github.com/YiannisRavasopoulos/Rolla.git mikethefreak-telemetry && cd mikethefreak-telemetry
   make init        # βρίσκει το TS_BIND_IP (IP του Tailscale), φτιάχνει server/.env με κωδικούς και τον φάκελο δεδομένων
   make up          # χτίζει και ξεκινάει τα containers, περιμένει μέχρι να είναι υγιή
   server/scripts/create-device.sh   # τυπώνει το token της συσκευής ΜΙΑ φορά: κράτα το για το βήμα 3
   ```
   Το `make init` ρωτάει πριν εγκαταστήσει το drop-in που κάνει το Docker να ξεκινάει μετά το Tailscale·
   απάντησε «ναι». Οι θύρες ανοίγουν μόνο στη διεύθυνση Tailscale του server, ποτέ στο LAN ή στο internet.

2. **Tailscale (admin console)**
   - *Access controls:* βάλε το περιεχόμενο του `server/tailscale/acl.example.hujson`. Αν υπάρχει ο
     προεπιλεγμένος κανόνας «όλοι προς όλους», στένεψέ τον, αλλιώς το ACL δεν προστατεύει τίποτα.
     Το Pi παίρνει το tag `tag:car` και φτάνει μόνο στη θύρα 8081 του server.
   - *Settings → Keys → Generate auth key:* **Pre-approved**, **όχι** Reusable, με tag `tag:car`.

3. **Pi**
   - Κατέβασε το `mikethefreak-pi-v<έκδοση>.img.xz` από το GitHub release και γράψ' το στην κάρτα με το
     Raspberry Pi Imager (*Use custom*). Όταν ρωτήσει για ρυθμίσεις του λειτουργικού (OS customisation),
     πάτα **Όχι**: όλες οι ρυθμίσεις γίνονται στο επόμενο βήμα.
   - Βγάλε και ξαναβάλε την κάρτα στον υπολογιστή. Στο διαμέρισμα `bootfs` άνοιξε το `mikethefreak.toml`
     και συμπλήρωσε: Wi-Fi (σπίτι και hotspot του κινητού), `[tailscale] authkey` (βήμα 2),
     `[server] host` (το όνομα του server στο tailnet) και `token` (βήμα 1).
   - Βάλε την κάρτα στο Pi. Στην πρώτη εκκίνηση τα κλειδιά αντικαθίστανται με `"applied"`.

4. **Αυτοκίνητο**
   - Ακολούθησε το [INSTALL_CAR](INSTALL_CAR.md). Βάλε τον αντάπτορα στην πρίζα OBD και γύρνα το κλειδί στο ON.
   - Περίμενε περίπου 1 λεπτό για την πρώτη εκκίνηση και τη σύζευξη Bluetooth. Μετά, από
     laptop με Tailscale (από το iPhone: [INSTALL_CAR §6](INSTALL_CAR.md#6-πρώτη-διαδρομή)):
     ```sh
     tailscale ssh mtf@mikethefreak-pi mtf-node status
     ```
     Θέλεις `OBD : connected` και `State : OK` (μέχρι να συγχρονιστεί το ρολόι μπορεί να γράφει
     `ATTENTION` με «clock not synced»: είναι φυσιολογικό).

5. **Κινητό**
   - Με το Tailscale ανοιχτό, άνοιξε στο Safari `http://<server>:8080`.
   - Κοινοποίηση → «Προσθήκη στην οθόνη Αφετηρίας». Η εφαρμογή ανοίγει πλέον σαν κανονική εφαρμογή.
   - Προαιρετικά: ειδοποιήσεις με την εφαρμογή ntfy, συνδρομή στο `http://<server>:8082/corolla`.
   - Αν δεις «Δεν βρίσκω τον server. Είναι ανοιχτό το Tailscale;», άνοιξε το Tailscale και ξαναδοκίμασε.
   - Για να δεις την εφαρμογή χωρίς αυτοκίνητο: `http://<server>:8080/?demo=1`.

> ⚠️ Μη χρησιμοποιείς την εφαρμογή ενώ οδηγείς. Τα δεδομένα γράφονται έτσι κι αλλιώς· κοίτα τα όταν σταματήσεις.
