<p align="center">
  <img src="docs/assets/banner.svg" alt="mikethefreak's Corolla: τηλεμετρία OBD-II" width="100%">
</p>

<p align="center">
  <a href="https://github.com/YiannisRavasopoulos/Rolla/actions/workflows/ci.yml"><img src="https://github.com/YiannisRavasopoulos/Rolla/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/YiannisRavasopoulos/Rolla/releases/latest"><img src="https://img.shields.io/github/v/release/YiannisRavasopoulos/Rolla?color=b07cff&label=έκδοση" alt="Έκδοση"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-8b98a7" alt="MIT"></a>
  <img src="https://img.shields.io/badge/Raspberry%20Pi-4%20%7C%205-c51a4a?logo=raspberrypi&logoColor=white" alt="Raspberry Pi 4 | 5">
  <img src="https://img.shields.io/badge/μόνο-Tailscale-242424?logo=tailscale&logoColor=white" alt="μόνο Tailscale">
</p>

Τηλεμετρία OBD-II για το **Toyota Corolla 1.4 VVT-i (2000)** του mikethefreak.

Ένα Raspberry Pi στο αυτοκίνητο διαβάζει τον εγκέφαλο μέσω ενός Bluetooth αντάπτορα ELM327 (Vgate iCar2).
Κρατάει τα δεδομένα με ασφάλεια ακόμα κι αν κοπεί απότομα το ρεύμα, και τα στέλνει μέσω Tailscale σε έναν
server στο σπίτι. Εκεί αποθηκεύονται σε PostgreSQL/TimescaleDB, χωρίζονται σε διαδρομές και εμφανίζονται σε
μια εφαρμογή web (PWA) για το κινητό. Κάθε διαδρομή αξιολογείται με κανόνες (ψυκτικό, fuel trims, φόρτιση,
κωδικοί βλάβης κ.ά.) και, όταν κάτι αλλάξει, έρχεται ειδοποίηση στο κινητό.

Τίποτα δεν είναι εκτεθειμένο στο internet ή στο LAN: όλα περνάνε μόνο από το tailnet.

<p align="center">
  <img src="docs/screenshots/live.png" width="19%" alt="Live">
  <img src="docs/screenshots/trips.png" width="19%" alt="Διαδρομές">
  <img src="docs/screenshots/trip.png" width="19%" alt="Διαδρομή">
  <img src="docs/screenshots/health.png" width="19%" alt="Υγεία">
  <img src="docs/screenshots/settings.png" width="19%" alt="Ρυθμίσεις">
</p>
<p align="center"><sub>Live · Διαδρομές · Μία διαδρομή · Υγεία · Ρυθμίσεις</sub></p>

## Τι κάνει

- **Live:** στροφές και ταχύτητα σε δείκτες, θερμοκρασίες, τάση, φορτίο και fuel trims, με μικρά γραφήματα.
- **Διαδρομές:** χωρίζονται αυτόματα. Για καθεμία: απόσταση, διάρκεια, εκτιμώμενη κατανάλωση, γράφημα ταχύτητας/στροφών.
- **Υγεία:** 7 έλεγχοι ανά διαδρομή, που συγκρίνονται με το ιστορικό του ίδιου αυτοκινήτου, και ενεργοί κωδικοί βλάβης.
- **Σύστημα** (στην Υγεία, μόνο για ανάγνωση): server, Pi και πρόσφατα σφάλματα, με την εντολή που διορθώνει το καθένα στον server.
- **Ειδοποιήσεις** στο κινητό (ntfy, προαιρετικά Telegram), μόνο όταν αλλάζει κάτι.
- **Ρυθμίσεις:** όρια ειδοποιήσεων, γεμίσματα καυσίμου που βαθμονομούν την κατανάλωση, χρώμα εφαρμογής.
- **Αντέχει το αυτοκίνητο:** σύστημα μόνο για ανάγνωση στο Pi, buffer ασφαλές σε διακοπή ρεύματος, δουλεύει και χωρίς ρολόι ή δίκτυο.
- **Προαιρετικά:** Grafana, HTTPS μέσα στο tailnet.

## Πώς δένει

```mermaid
flowchart LR
  ecu["Corolla ECU<br/>K-line"] --- obd["ELM327<br/>Bluetooth"]
  obd -- RFCOMM --> pi["Raspberry Pi<br/>mtf-node + SQLite"]
  pi -- "Tailscale · :8081" --> web["Caddy"]
  subgraph server["Server στο σπίτι (docker compose)"]
    web --> api["api (FastAPI)"] --> db[("TimescaleDB")]
    worker["worker<br/>διαδρομές · κανόνες"] --> db
    worker --> ntfy["ntfy"]
  end
  phone["Κινητό (PWA)"] -- "Tailscale · :8080" --> web
  ntfy -. ειδοποιήσεις .-> phone
```

Περισσότερα στο [ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Από πού ξεκινάω

| Θέλω να… | Διάβασε |
|---|---|
| δω τι χρειάζεται να αγοράσω | [QUICKSTART: Τι χρειάζεσαι](docs/QUICKSTART.md#τι-χρειάζεσαι) |
| στήσω όλο το σύστημα γρήγορα | [docs/QUICKSTART.md](docs/QUICKSTART.md) |
| ετοιμάσω την κάρτα SD του Pi | [docs/INSTALL_PI.md](docs/INSTALL_PI.md) |
| τοποθετήσω το Pi στο αυτοκίνητο | [docs/INSTALL_CAR.md](docs/INSTALL_CAR.md) |
| λύσω ένα πρόβλημα | `make doctor`, μετά [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) |
| τρέξω τα τεστ / τους προσομοιωτές | [docs/TESTING.md](docs/TESTING.md) |
| καταλάβω πώς είναι φτιαγμένο | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) |
| το αλλάξω (νέο PID, κανόνας, κάρτα, χρώμα, HTTPS, Grafana) | [docs/CUSTOMIZE.md](docs/CUSTOMIZE.md) |
| δω γιατί έγιναν οι επιλογές | [docs/DECISIONS.md](docs/DECISIONS.md) |

Θέλεις να δεις την εφαρμογή πριν στήσεις οτιδήποτε; Μετά το `make up`, άνοιξε `http://<server>:8080/?demo=1`:
δουλεύει με δεδομένα από προσομοιωτή, χωρίς αυτοκίνητο.

## Δομή

```
node/     υπηρεσία στο Pi (Python, asyncio) + image (pi-gen)
server/   docker compose: db, api, worker, web (Caddy + PWA), ntfy, grafana
sim/      προσομοιωτές: ELM327 emulator, driving model, fake node (δεν πάνε στο Pi)
tests/    end-to-end σενάρια
docs/     οδηγοί, αρχιτεκτονική, συμβόλαιο δεδομένων (JSON Schema)
```

Όλες οι εντολές περνάνε από το `Makefile` (`make help`). Η έκδοση βρίσκεται μόνο στο αρχείο `VERSION`.
Οι αλλαγές ανά έκδοση είναι στο [CHANGELOG.md](CHANGELOG.md).

> ⚠️ Μη χρησιμοποιείς την εφαρμογή ενώ οδηγείς. Τα δεδομένα γράφονται έτσι κι αλλιώς· κοίτα τα όταν σταματήσεις.
>
> Δεν είναι διαγνωστικό εργαλείο συνεργείου: διαβάζει μόνο ό,τι δίνει η θύρα OBD και δεν γράφει τίποτα στο αυτοκίνητο.
> Η εγκατάσταση στο αυτοκίνητο (ρεύμα, ασφάλειες, στερέωση) γίνεται με δική σου ευθύνη· το λογισμικό δίνεται «ως έχει» ([MIT](LICENSE)).

## Άδεια

[MIT](LICENSE): άλλαξέ το, μοιράσου το, κάνε το δικό σου.
