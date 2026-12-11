# mikethefreak telemetry

Τηλεμετρία OBD-II για το **Toyota Corolla 1.4 VVT-i (2000)** του mikethefreak.

Ένα Raspberry Pi στο αυτοκίνητο διαβάζει τον εγκέφαλο μέσω ενός Bluetooth αντάπτορα ELM327 (Vgate iCar2),
κρατάει τα δεδομένα με ασφάλεια σε περίπτωση που κοπεί το ρεύμα και τα στέλνει μέσω Tailscale σε έναν
server στο σπίτι. Εκεί αποθηκεύονται σε PostgreSQL/TimescaleDB, χωρίζονται σε διαδρομές και εμφανίζονται σε μια εφαρμογή web (PWA) για το κινητό. Κάθε διαδρομή αξιολογείται με
κανόνες (ψυκτικό, fuel trims, φόρτιση, κωδικοί βλάβης κ.ά.) και, όταν κάτι αλλάξει, έρχεται ειδοποίηση στο κινητό.

Τίποτα δεν είναι εκτεθειμένο στο internet ή στο LAN: όλα περνάνε μόνο από το tailnet.

## Από πού ξεκινάω

| Θέλω να… | Διάβασε |
|---|---|
| στήσω όλο το σύστημα γρήγορα | [docs/QUICKSTART.md](docs/QUICKSTART.md) |
| ετοιμάσω την κάρτα SD του Pi | [docs/INSTALL_PI.md](docs/INSTALL_PI.md) |
| τοποθετήσω το Pi στο αυτοκίνητο | [docs/INSTALL_CAR.md](docs/INSTALL_CAR.md) |
| τρέξω τα τεστ / τους προσομοιωτές | [docs/TESTING.md](docs/TESTING.md) |
| καταλάβω πώς είναι φτιαγμένο | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) |
| το αλλάξω (νέο PID, κανόνας, κάρτα, HTTPS, Grafana) | [docs/CUSTOMIZE.md](docs/CUSTOMIZE.md) |
| δω γιατί έγιναν οι επιλογές | [docs/DECISIONS.md](docs/DECISIONS.md) |

## Εικόνες

<img src="docs/screenshots/live.png" width="240" alt="Live"> <img src="docs/screenshots/trips.png" width="240" alt="Διαδρομές"> <img src="docs/screenshots/trip.png" width="240" alt="Διαδρομή">

## Δομή

```
node/     υπηρεσία στο Pi (Python, asyncio) + image (pi-gen)
server/   docker compose: db, api, worker, web (Caddy + PWA), ntfy, grafana
sim/      προσομοιωτές: ELM327 emulator, driving model, fake node (δεν πάνε στο Pi)
tests/    end-to-end σενάρια
docs/     οδηγοί, αρχιτεκτονική, συμβόλαιο δεδομένων (JSON Schema)
```

Όλες οι εντολές περνάνε από το `Makefile` (`make help`). Η έκδοση βρίσκεται μόνο στο αρχείο `VERSION`.
