# Εγκατάσταση του Raspberry Pi

Το Pi δουλεύει μόνο του: παίρνει ρεύμα όταν γυρίζει το κλειδί, συνδέεται στον αντάπτορα OBD με Bluetooth,
γράφει τα δεδομένα στην κάρτα και τα στέλνει στον server όταν βρει Wi-Fi (σπίτι ή hotspot κινητού).

## 1. Τι χρειάζεσαι

- Raspberry Pi 5 (ή 4) με θήκη με ψύξη (ανεμιστηράκι ή ψήκτρα: το καλοκαίρι το αυτοκίνητο ζεσταίνεται πολύ).
- Κάρτα microSD 16 GB ή μεγαλύτερη, καλής ποιότητας (A1/A2).
- Προαιρετικά: ρολόι πραγματικού χρόνου DS3231 (δες §6).

## 2. Γράψιμο της κάρτας

1. Κατέβασε από το GitHub release το `mikethefreak-pi-v<έκδοση>.img.xz` και το `.sha256`.
   Έλεγχος (προαιρετικός): `sha256sum -c mikethefreak-pi-v<έκδοση>.img.xz.sha256`.
2. Raspberry Pi Imager → *Choose OS* → *Use custom* → το αρχείο `.img.xz` → η κάρτα → *Next*.
3. Στην ερώτηση «Would you like to apply OS customisation settings?» απάντησε **No**.
   Οι ρυθμίσεις του Imager δεν χρησιμοποιούνται· όλα γίνονται από το `mikethefreak.toml`.

## 3. Το αρχείο `mikethefreak.toml`

Βγάλε και ξαναβάλε την κάρτα στον υπολογιστή. Εμφανίζεται ο δίσκος `bootfs`. Άνοιξε το `mikethefreak.toml`
με έναν απλό επεξεργαστή κειμένου (όχι Word):

| Πεδίο | Τι βάζεις |
|---|---|
| `hostname` | όνομα στο tailnet, π.χ. `mikethefreak-pi` |
| `timezone` | `Europe/Athens` |
| `[[wifi]]` | ένα μπλοκ για κάθε δίκτυο: `ssid`, `psk` (κωδικός, 8–63 χαρακτήρες, ή `""` για ανοιχτό δίκτυο), `priority` (μεγαλύτερο = προτιμάται) |
| `[tailscale] authkey` | το κλειδί `tskey-auth-…` (pre-approved, όχι reusable, tag `tag:car`) |
| `[server] host` | το όνομα του server στο tailnet (MagicDNS), π.χ. `mike-server` |
| `[server] token` | το token από το `server/scripts/create-device.sh` |
| `[obd] name_hints`, `pin` | αφήσε τα όπως είναι για το Vgate iCar2 (PIN `1234`) |
| `[obd] mode` | αφήσε το σχόλιο· `"synthetic"` μόνο για δοκιμή στο γραφείο (δες TESTING, H1) |
| `[ssh] authorized_key` | προαιρετικό: δημόσιο κλειδί SSH, αν θέλεις και κανονικό SSH εκτός από Tailscale SSH |

Αποθήκευσε, κάνε ασφαλή αφαίρεση και βάλε την κάρτα στο Pi.

## 4. Η πρώτη εκκίνηση

Με την πρώτη εκκίνηση το Pi:
1. φτιάχνει το διαμέρισμα δεδομένων (`/data`) στον υπόλοιπο χώρο της κάρτας·
2. ρυθμίζει τα Wi-Fi και συνδέεται στο Tailscale με το authkey·
3. γράφει τις ρυθμίσεις του `mtf-node`·
4. αντικαθιστά τα μυστικά (κωδικούς Wi-Fi, authkey, token) στο `mikethefreak.toml` με `"applied"`·
5. κάνει το σύστημα **μόνο για ανάγνωση** και επανεκκινεί (μία φορά, ή δύο αν άλλαξε hostname/ζώνη ώρας).

Αυτό παίρνει 1–3 λεπτά. Το αρχείο καταγραφής είναι στο `bootfs`: **`mikethefreak-firstboot.log`**
(χωρίς μυστικά). Αν κάτι απέτυχε, γράφει ποιο βήμα και γιατί· τα μυστικά δεν σβήνονται μέχρι να
πετύχουν, οπότε αρκεί να διορθώσεις το toml και να ξαναβάλεις την κάρτα.

> Σε αργό hotspot το πρώτο `tailscale up` μπορεί να αργήσει και να αποτύχει μία φορά. Είναι φυσιολογικό:
> το κλειδί κρατιέται και η επόμενη εκκίνηση το ξαναδοκιμάζει.

## 5. Αλλαγές αργότερα

- **Νέο Wi-Fi ή νέος κωδικός:** βάλε την κάρτα στον υπολογιστή, πρόσθεσε ή άλλαξε ένα `[[wifi]]` στο
  `mikethefreak.toml` (τα υπόλοιπα `"applied"` μένουν ως έχουν), ξαναβάλε την κάρτα. Εφαρμόζεται στην εκκίνηση.
- **Νέο token:** στον server `server/scripts/rotate-token.sh mikethefreak-pi`, και το νέο token στο `[server] token`.
- **Σύστημα μόνο για ανάγνωση:** το root είναι προστατευμένο ώστε το κόψιμο ρεύματος να μη χαλάει την κάρτα·
  τα δεδομένα, το Tailscale και τα Wi-Fi ζουν στο `/data`, που μένει κανονικός δίσκος. Για συντήρηση:
  `sudo mtf-maint rw --reboot` (εγγράψιμο μετά την επανεκκίνηση), και μετά `sudo mtf-maint ro --reboot`.
  Το `make deploy-node HOST=mikethefreak-pi` (νέα έκδοση κώδικα από τον server) το κάνει μόνο του.
- **Νέο image:** για μεγάλες αναβαθμίσεις γράφεις ξανά την κάρτα (§2–3). Τα δεδομένα που δεν έχουν
  ανέβει ακόμα χάνονται, οπότε άφησε πρώτα το Pi να συγχρονίσει (`mtf-node status`: `Buffer : 0 rows waiting`).

## 6. Ρολόι DS3231 (προαιρετικό)

Χωρίς ρολόι, το Pi δεν ξέρει την ώρα μέχρι να βρει δίκτυο. Τα δείγματα κρατιούνται κανονικά και
διορθώνονται αυτόματα όταν συγχρονιστεί το ρολόι, οπότε **δεν είναι απαραίτητο**. Αν θέλεις σωστή ώρα από
την πρώτη στιγμή:
1. Σύνδεσε το DS3231 στα pins 1 (3.3V), 3 (SDA), 5 (SCL), 9 (GND).
2. Βάλε το Pi σε συντήρηση (`sudo mtf-maint rw --reboot`) και στο `/boot/firmware/config.txt`, στο μπλοκ
   `# mikethefreak`, βγάλε το `#` από τις γραμμές `dtparam=i2c_arm=on` και `dtoverlay=i2c-rtc,ds3231`.
3. `sudo mtf-maint ro --reboot`. Έλεγχος: `sudo hwclock -r` δείχνει την ώρα.

## 7. Έλεγχος

```sh
tailscale ssh mtf@mikethefreak-pi mtf-node status
```
Παράδειγμα σωστής εξόδου στο [TESTING.md](TESTING.md#h1-το-pi-στο-γραφείο-χωρίς-αυτοκίνητο). Για προβλήματα δες το [TROUBLESHOOTING](TROUBLESHOOTING.md), και:
`journalctl -u mtf-node -e`, `journalctl -u mtf-firstboot`, και `mtf-node status --json`.
