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

Όλες οι ρυθμίσεις γράφονται σε **ένα** αρχείο, το `deploy.toml`. Από αυτό το `make init` φτιάχνει τις
ρυθμίσεις του server και το `make card` το αρχείο της κάρτας του Pi.

1. **Server**
   ```sh
   git clone https://github.com/YiannisRavasopoulos/Rolla.git mikethefreak-telemetry && cd mikethefreak-telemetry
   cp deploy.example.toml deploy.toml && chmod 600 deploy.toml
   ```
   Άνοιξε το `deploy.toml` και συμπλήρωσε: `[server] name` (το όνομα του server στο tailnet) και τα δίκτυα
   Wi-Fi στο `[[car.wifi]]` (hotspot του κινητού και σπίτι). Τα υπόλοιπα έχουν λογικές προεπιλογές.
   Το `tailscale_authkey` το αφήνεις κενό για τώρα (βήμα 2).
   ```sh
   make init        # βρίσκει την IP του Tailscale, γράφει server/.env από το deploy.toml, φτιάχνει κωδικούς
   make up          # χτίζει και ξεκινάει τα containers, περιμένει μέχρι να είναι υγιή
   ```
   Το `make init` ρωτάει πριν εγκαταστήσει δύο μικρά πράγματα στο systemd: το drop-in που κάνει το Docker να
   ξεκινάει μετά το Tailscale, και τον έλεγχο κάθε 5 λεπτά που δείχνει η εφαρμογή στο Υγεία → Σύστημα.
   Απάντησε «ναι» και στα δύο. Οι θύρες ανοίγουν μόνο στη διεύθυνση Tailscale του server, ποτέ στο LAN ή στο internet.

2. **Tailscale (admin console)**
   - *Access controls:* βάλε το περιεχόμενο του `server/tailscale/acl.example.hujson`. Αν υπάρχει ο
     προεπιλεγμένος κανόνας «όλοι προς όλους», στένεψέ τον, αλλιώς το ACL δεν προστατεύει τίποτα.
     Το Pi παίρνει το tag `tag:car` και φτάνει μόνο στη θύρα 8081 του server.
   - *Settings → Keys → Generate auth key:* **Pre-approved**, **όχι** Reusable, με tag `tag:car`.
     Βάλ' το στο `deploy.toml` (`tailscale_authkey`). Λήγει, οπότε φτιάξ' το λίγο πριν το βήμα 3.

3. **Κάρτα του Pi**
   - Κατέβασε το `mikethefreak-pi-v<έκδοση>.img.xz` από το GitHub release και γράψ' το στην κάρτα με το
     Raspberry Pi Imager (*Use custom*). Όταν ρωτήσει για ρυθμίσεις του λειτουργικού (OS customisation),
     πάτα **Όχι**.
   - Βγάλε και ξαναβάλε την κάρτα στον υπολογιστή. Εμφανίζεται ο δίσκος `bootfs`:
     ```sh
     make card BOOT=/media/$USER/bootfs
     ```
     Ελέγχει όλες τις τιμές όπως θα τις ελέγξει το Pi, δημιουργεί τη συσκευή στον server (token) και γράφει
     το `mikethefreak.toml` στην κάρτα. Μετά σβήνει το authkey από το `deploy.toml`: χρησιμοποιείται μία φορά.
   - Αν η κάρτα μπαίνει σε άλλον υπολογιστή από τον server: `make card OUT=mikethefreak.toml` στον server,
     και αντέγραψε το αρχείο στο `bootfs`. Με το χέρι, χωρίς `make card`: [INSTALL_PI §3](INSTALL_PI.md#3-το-αρχείο-mikethefreaktoml).
   - Ασφαλής αφαίρεση, και η κάρτα μπαίνει στο Pi. Στην πρώτη εκκίνηση τα κλειδιά γίνονται `"applied"`.

4. **Αυτοκίνητο**
   - Ακολούθησε το [INSTALL_CAR](INSTALL_CAR.md). Βάλε τον αντάπτορα στην πρίζα OBD και γύρνα το κλειδί στο ON.
   - Περίμενε περίπου 1 λεπτό για την πρώτη εκκίνηση και τη σύζευξη Bluetooth. Μετά, από
     laptop με Tailscale (από το iPhone: [INSTALL_CAR §6](INSTALL_CAR.md#6-πρώτη-διαδρομή)):
     ```sh
     tailscale ssh mtf@mikethefreak-pi mtf-node status
     ```
     Θέλεις `OBD : connected` και `State : OK` (μέχρι να συγχρονιστεί το ρολόι μπορεί να γράφει
     `ATTENTION` με «clock not synced»: είναι φυσιολογικό).
   - Στον server, `make doctor` ελέγχει τα πάντα με ✅/❌: Tailscale, containers, θύρες, πότε έστειλε τελευταία
     φορά το Pi, δίσκο, backup. Για κάθε ❌ γράφει τι να κάνεις.

5. **Κινητό**
   - Με το Tailscale ανοιχτό, άνοιξε στο Safari `http://<server>:8080`.
   - Κοινοποίηση → «Προσθήκη στην οθόνη Αφετηρίας». Η εφαρμογή ανοίγει πλέον σαν κανονική εφαρμογή.
   - Προαιρετικά: ειδοποιήσεις με την εφαρμογή ntfy, συνδρομή στο `http://<server>:8082/corolla`.
   - Αν δεις «Δεν βρίσκω τον server. Είναι ανοιχτό το Tailscale;», άνοιξε το Tailscale και ξαναδοκίμασε.
   - Για να δεις την εφαρμογή χωρίς αυτοκίνητο: `http://<server>:8080/?demo=1`.

> ⚠️ Μη χρησιμοποιείς την εφαρμογή ενώ οδηγείς. Τα δεδομένα γράφονται έτσι κι αλλιώς· κοίτα τα όταν σταματήσεις.
