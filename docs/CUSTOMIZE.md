# Αλλαγές και προσθήκες

Οδηγός για όποιον θέλει να αλλάξει το σύστημα: νέο PID, νέος κανόνας, νέα κάρτα, νέο κανάλι ειδοποιήσεων,
HTTPS, Grafana, συντήρηση της βάσης. Πώς δένουν τα κομμάτια μεταξύ τους εξηγείται στο
[ARCHITECTURE.md](ARCHITECTURE.md).

Ρυθμίσεις χωρίς κώδικα (θύρες, όνομα server, ntfy topic, Telegram, HTTPS, Grafana, Wi-Fi του Pi) αλλάζουν
στο `deploy.toml`: μετά `make init` και `make up` για τον server, `make card` για νέα κάρτα. Το
`make doctor` λέει αν το `deploy.toml` και το `server/.env` διαφέρουν.

Μετά από κάθε αλλαγή:
```
make test          # unit tests (sim, node, contract, server)
make e2e           # emulator → node → stack, με βλάβες και ειδοποιήσεις
make test-ui       # η εφαρμογή σε Chromium
make update        # στον server: νέα images, η βάση μένει ως έχει
make deploy-node HOST=mikethefreak-pi   # στο Pi, μέσω Tailscale SSH
```

## 1. Νέο PID (νέα μέτρηση από το αυτοκίνητο)

Παράδειγμα: θερμοκρασία καταλύτη ή πίεση καυσίμου. Πρώτα έλεγξε ότι η ECU του Corolla το υποστηρίζει: το
`mtf-node status` δείχνει τα υποστηριζόμενα PID (`supported=`, από τα bitmaps `0100/0120/0140`).

1. **Ορισμός:** `sim/elm327/protocol.py`, πίνακας `PIDS`. Γράψε αριθμό, όνομα πεδίου (`snake_case` με μονάδα,
   π.χ. `fuel_kpa`), πλήθος bytes, `decode`, `encode` (το χρησιμοποιεί ο emulator), εύρος τιμών.
2. **Πόσο συχνά:** βάλε τον αριθμό στο `SLOW_PIDS` του ίδιου αρχείου, ή στο `FAST_PIDS` αν αλλάζει γρήγορα
   (το K-line δίνει μόνο 3–5 απαντήσεις το δευτερόλεπτο). Από εκεί παίρνει τις προεπιλογές του το node
   (`[sampler] fast_pids/slow_pids` στο `node/mtf_node/config.py`). Ένα `config.toml` που ορίζει αυτά τα
   κλειδιά τα υπερισχύει· το `/etc/mtf-node/config.toml` που γράφει το firstboot δεν τα ορίζει. Το
   `node/mtf_elm/` είναι symlinks προς το `sim/elm327/`, άρα node και emulator μοιράζονται τον πίνακα.
   Στο Pi πάει με `make deploy-node` (αντιγράφει πραγματικά αρχεία).
3. **Συμβόλαιο:** πρόσθεσε το πεδίο στο `docs/contract/sample.schema.json` και στο `Sample` του
   `server/api/mtf_api/models.py`, με τα ίδια όρια. Το `server/tests/test_api.py`
   (`test_pydantic_models_match_contract`) ελέγχει ότι τα δύο συμφωνούν.
4. **Βάση:** νέο migration, π.χ. `server/db/migrations/100_fuel_kpa.sql` με μία γραμμή:
   `ALTER TABLE samples ADD COLUMN fuel_kpa real;`. Αν θέλεις τη μέτρηση και στο `samples_1m`, χρειάζεσαι δύο
   ακόμα αρχεία με τον επόμενο αριθμό, όπως το 003 (όνομα: τρία ψηφία, `_`, πεζά/ψηφία/`_`). Τα δικά σου
   migrations ξεκινούν από το 100: οι επόμενες εκδόσεις του έργου παίρνουν τους μικρούς αριθμούς και δεν συγκρούονται:
   - `101_samples_1m_fuel.sql` με κεφαλίδα `-- mtf: requires timescaledb` και `-- mtf: no-transaction`:
     `DROP MATERIALIZED VIEW samples_1m;`, ξανά το `CREATE MATERIALIZED VIEW` του 003 με τη νέα στήλη, και ξανά
     το `add_continuous_aggregate_policy`.
   - `101_samples_1m_fuel.plain.sql` με κεφαλίδα `-- mtf: requires !timescaledb`: `DROP VIEW samples_1m;` και
     ξανά το view του `003_samples_1m.plain.sql` με τη νέα στήλη.
5. **Emulator:** πρόσθεσε τον αριθμό στο `SUPPORTED_MODE01` του `sim/elm327/emulator.py` (αλλιώς απαντά
   `NO DATA` και δεν τον δηλώνει στο `0100`), και το πεδίο στο `snapshot()` του `sim/elm327/driving_model.py`,
   ώστε να έχουν τιμές τα tests.
6. **Εφαρμογή:** πρόσθεσε το πεδίο στο `Sample` του `server/web/src/lib/types.ts` και, αν θέλεις κάρτα,
   δες την ενότητα 3.

## 2. Κανόνες

### Αλλαγή ορίων
- **Από την εφαρμογή:** Ρυθμίσεις → Όρια ειδοποιήσεων (ψυκτικό, fuel trim, φόρτιση). Ο server ελέγχει κάθε
  τιμή και απαντά με μήνυμα αν είναι εκτός ορίων.
- **Όλες οι παράμετροι:** οι προεπιλογές είναι στο `server/worker/rules.default.yaml`. Για να αλλάξεις μία
  χωρίς να αγγίξεις το αρχείο, βάλε μόνο αυτή στον πίνακα `rules`:
  ```
  make psql
  INSERT INTO rules (key, params) VALUES ('warmup_time', '{"warn_factor": 1.3}')
    ON CONFLICT (key) DO UPDATE SET params = rules.params || EXCLUDED.params, updated_at = now();
  ```
  Ο worker το διαβάζει στον επόμενο κύκλο. Ισχύει για τις διαδρομές που αξιολογούνται από εκεί και πέρα.

### Νέος κανόνας
1. Παράμετροι στο `server/worker/rules.default.yaml`, κάτω από `rules:` με νέο κλειδί.
2. Συνάρτηση στο `server/worker/mtf_worker/rules.py`. Παίρνει τα δείγματα της διαδρομής (λίστα dict, παλιότερο
   πρώτο) και τις παραμέτρους, και επιστρέφει `Result(rule, status, value, detail)`. Όταν δεν υπάρχουν αρκετά
   δεδομένα, επιστρέφει `unknown`, όχι `ok`. Πρόσθεσέ τη στη λίστα της `evaluate()`.
3. Τίτλος ειδοποίησης στο `RULE_TITLES` του `server/worker/mtf_worker/notify.py`.
4. Όνομα και μονάδα για την εφαρμογή στο `RULES` του `server/web/src/lib/rules.ts`.
5. Tests στο `server/tests/test_rules.py`: τιμές στο όριο, και μια διαδρομή από το driving model με και χωρίς
   τη σχετική βλάβη (`sim/elm327/faults.py`).

Πώς δουλεύουν οι κανόνες:
- **Baseline:** οι 20 προηγούμενες κλειστές διαδρομές (στην αρχή όσες υπάρχουν). Οι κανόνες που συγκρίνουν
  με το ιστορικό (ζέσταμα, μέσο ρελαντί) χρειάζονται τουλάχιστον 3. Μέχρι τότε ισχύουν τα σταθερά όρια.
- **Υγεία:** η οθόνη δείχνει τις αξιολογήσεις της **τελευταίας αξιολογημένης** διαδρομής. Η τρέχουσα
  (ανοιχτή) διαδρομή αξιολογείται όταν κλείσει, δηλαδή 5′ μετά το τελευταίο δείγμα ή όταν ξεκινήσει νέα.
  Αν ένας κανόνας δεν είχε δεδομένα σε εκείνη τη διαδρομή (π.χ. σύντομη διαδρομή χωρίς ζέσταμα), δείχνει
  «Χωρίς αρκετά δεδομένα», ακόμα κι αν παλιότερη διαδρομή είχε αποτέλεσμα.
- **Ειδοποιήσεις:** μόνο όταν αλλάζει η κατάσταση ενός κανόνα, ανά κανάλι. Δεν επαναλαμβάνονται όσο η
  βλάβη μένει ίδια, και έρχεται μία όταν όλα επανέλθουν. Το `unknown` δεν αλλάζει την κατάσταση.

## 3. Νέα κάρτα στην οθόνη Live

Στο `server/web/src/routes/+page.svelte`, ο πίνακας `METRICS`:
```ts
{ key: 'fuel_kpa', label: 'Πίεση καυσίμου', unit: 'kPa', d: 0, level: (v) => (v < 250 ? 'warn' : 'ok') },
```
Το `level` είναι προαιρετικό: χρωματίζει την κάρτα και την προσθέτει στο banner με τις προειδοποιήσεις.
Η κάρτα παίρνει μόνη της και το μικρό γράφημα (sparkline). Για όρια στους δείκτες (στροφές, ταχύτητα),
δες τα `max` και `redFrom` στα `<Gauge>` του ίδιου αρχείου.

### Χρώμα της εφαρμογής
Ρυθμίσεις → **Εμφάνιση**: διαλέγεις χρώμα και αποθηκεύεται στον server (`/api/ui`, πίνακας `ui_settings`),
οπότε το κινητό και το laptop δείχνουν το ίδιο. Για ένα νέο χρώμα:
1. Πρόσθεσέ το στο `ACCENTS` του `server/web/src/lib/theme.ts` (id, ελληνικό όνομα, χρώμα). Το unit test
   ελέγχει ότι διαβάζεται (αντίθεση 4.5:1 με το φόντο και με το κείμενο των κουμπιών). Μην διαλέξεις πράσινο, κίτρινο ή κόκκινο,
   γιατί αυτά σημαίνουν OK / προειδοποίηση / κρίσιμο.
2. Το ίδιο id και χρώμα στο `ACCENTS` του `<script>` στο `server/web/src/app.html` (βάφει πριν φορτώσει η εφαρμογή).
3. Το id στο `ACCENT_IDS` του `server/api/mtf_api/ui.py` (ο server δέχεται μόνο αυτά).

Τα tests (`make test`) αποτυγχάνουν αν τα τρία σημεία διαφωνούν. Μετά `make update`.

## 4. Νέο κανάλι ειδοποιήσεων

Στο `server/worker/mtf_worker/notify.py`:
```python
class Pushover(Notifier):
    channel = "pushover"

    def __init__(self, token: str, user: str):
        self.token, self.user = token, user

    def send(self, m: Message) -> None:          # πέτα exception αν αποτύχει: θα ξαναδοκιμαστεί
        r = httpx.post("https://api.pushover.net/1/messages.json", timeout=TIMEOUT,
                       data={"token": self.token, "user": self.user, "title": m.title, "message": m.body})
        r.raise_for_status()
```
Ενεργοποίησέ το στη `configured()` όταν υπάρχουν οι μεταβλητές του. Πρόσθεσέ τις στο `environment` του
`worker` στο `server/compose.yaml` και στο `server/.env.example`. Κάθε κανάλι κρατάει δική του κατάσταση:
αν το ένα αποτύχει, ξαναδοκιμάζεται μόνο αυτό.

**Telegram:** υπάρχει έτοιμο. Φτιάξε bot με τον @BotFather, βρες το chat id σου και βάλε στο `deploy.toml`
`telegram_bot_token` και `telegram_chat_id` (ή στο `.env`: `TELEGRAM_BOT_TOKEN=…`, `TELEGRAM_CHAT_ID=…`), μετά `make init` και `make up`. Με κενές τιμές είναι κλειστό. Το bot
χρειάζεται internet, άρα ο server πρέπει να βγαίνει προς `api.telegram.org`. Το ntfy μένει μέσα στο tailnet.

<a id="https"></a>

## 5. HTTPS (προαιρετικό)

Στο απλό HTTP μέσα στο tailnet όλα δουλεύουν, γιατί το WireGuard ήδη κρυπτογραφεί. Αυτό που κερδίζεις με το
HTTPS είναι ο service worker: η εφαρμογή ανοίγει ακόμα και χωρίς σύνδεση, και ενημερώνεται μόνη της.

1. Στο `deploy.toml`: `https = true` και `make init` (ή στο `server/.env`: `MTF_HTTPS=1`). Αν θέλεις, βάλε και `https_host` (`MTF_HTTPS_HOST`) με το MagicDNS όνομα του
   server (π.χ. `server.tailnet-name.ts.net`). Αν το αφήσεις κενό, χρησιμοποιείται η IP του tailnet.
   Η θύρα είναι η `HTTPS_PORT` (8443).
2. `make up`. Ο Caddy φτιάχνει δική του αρχή πιστοποίησης (CA) στο `${DATA_DIR}/caddy`.
3. Στο ACL του Tailscale, στο grant του `autogroup:member`, πρόσθεσε `"tcp:8443"`.
4. `make https-ca`: γράφει το `server/mikethefreak-ca.crt`. Στείλ' το στο iPhone (AirDrop ή email) και
   εγκατέστησε το profile. Μετά: Ρυθμίσεις → Γενικά → Πληροφορίες → Ρυθμίσεις εμπιστοσύνης πιστοποιητικών
   → ενεργοποίησε την πλήρη εμπιστοσύνη για «Caddy Local Authority». Αυτό γίνεται μία φορά.
5. Άνοιξε `https://<MTF_HTTPS_HOST>:8443` στο Safari και πρόσθεσέ το ξανά στην οθόνη Αφετηρίας.

Το απλό `:8080` συνεχίζει να δουλεύει. Ο service worker δεν κρατάει ποτέ το `/api` στην cache: τα δεδομένα
είναι πάντα φρέσκα ή λείπουν.

Το πιστοποιητικό ισχύει **μόνο για το όνομα** του `MTF_HTTPS_HOST`. Αν βάλεις την IP, άνοιγε πάντα με την
IP· αν βάλεις το MagicDNS όνομα, πάντα με το όνομα. Με το άλλο, ο Safari δείχνει σφάλμα πιστοποιητικού.

Δεν χρησιμοποιούμε `tailscale cert` / Tailscale Serve (δημόσιο πιστοποιητικό Let's Encrypt): τα δημόσια
πιστοποιητικά γράφονται στα logs Certificate Transparency μαζί με τα ονόματα του μηχανήματος και του
tailnet.

## 6. Grafana (προαιρετικό)

1. Στο `deploy.toml`: `grafana = true` και `make init` (ή στο `server/.env`: `COMPOSE_PROFILES=grafana`), και `make up`.
2. Άνοιξε `http://<IP του server στο tailnet>:3000`. Χρήστης `admin`, κωδικός ο `GRAFANA_ADMIN_PASSWORD`
   του `.env`.
3. Το dashboard «mikethefreak's Corolla» είναι έτοιμο: στροφές/ταχύτητα, θερμοκρασίες, μπαταρία, trims,
   διαδρομές, ειδοποιήσεις. Στο UI είναι μόνο για ανάγνωση. Για αλλαγές, κάνε ένα αντίγραφο (Save as), ή
   άλλαξε το `server/grafana/provisioning/dashboards/json/overview.json`: το Grafana το ξαναδιαβάζει μόνο
   του μέσα σε ένα λεπτό. Η πηγή δεδομένων είναι η βάση του stack, και για γρήγορα γραφήματα υπάρχει το
   `samples_1m`.

## 7. Συντήρηση της βάσης

- **Backup / restore:** `make backup` (pg_dump στο `${DATA_DIR}/backups`, με παράδειγμα restic μέσα στο
  script) και `server/scripts/restore.sh <αρχείο>`.
- **Migration που απέτυχε στη μέση:** τα migrations με `-- mtf: no-transaction` (το `samples_1m`) μπορεί να
  αφήσουν μισό αντικείμενο. Σβήσ' το και ξεκίνα ξανά το api:
  `make psql` → `DROP MATERIALIZED VIEW IF EXISTS samples_1m CASCADE;`, μετά `make restart-app`.
- **Αναβάθμιση PostgreSQL σε νέα major έκδοση** (π.χ. 16 → 17): τα αρχεία της βάσης δεν είναι συμβατά,
  οπότε γίνεται με dump και restore.
  1. `make backup` και έλεγξε ότι το αρχείο στο `${DATA_DIR}/backups` δεν είναι άδειο.
  2. `make down`, μετά μετακίνησε (μην το σβήσεις) το `${DATA_DIR}/pgdata` σε `pgdata.pg16`.
  3. Άλλαξε το tag του image `db` στο `server/compose.yaml` στην **ίδια** έκδοση TimescaleDB για τη νέα
     PostgreSQL (π.χ. `2.32.3-pg16` → `2.32.3-pg17`). Το restore χρειάζεται την ίδια έκδοση της επέκτασης
     και στις δύο πλευρές. Μετά `make init` (ξαναφτιάχνει το `pgdata` με τον σωστό ιδιοκτήτη) και `make up`.
  4. `server/scripts/restore.sh <backup>`. Έλεγξε την εφαρμογή. Το `pgdata.pg16` σβήνεται όταν είσαι
     σίγουρος.
  5. Νεότερη TimescaleDB, αν τη θέλεις, μόνο μετά: νέο tag, `make up`, και
     `make psql` → `ALTER EXTENSION timescaledb UPDATE;`.
- **Χωρίς TimescaleDB:** τα migrations τρέχουν και σε σκέτη PostgreSQL. Δεν θα έχεις συμπίεση, και το
  `samples_1m` θα είναι απλό view (πιο αργό σε μεγάλες περιόδους).

## 8. Άλλος αντάπτορας ή άλλο όνομα Bluetooth

Στο `mikethefreak.toml` (bootfs) ή στο `/etc/mtf-node/config.toml`, στην ενότητα `[obd]`: `mac` (σταθερή
διεύθυνση, χωρίς αναζήτηση), `name_hints` (ονόματα που ψάχνει η αυτόματη σύζευξη) και `pin`. Για αντάπτορα
Wi-Fi ELM327: `mode = "tcp"`, `tcp_host`, `tcp_port`. Το `allow_clear_dtc` (σβήσιμο κωδικών, Mode 04)
μένει `false`: το σύστημα μόνο διαβάζει από το αυτοκίνητο.

## 9. ESP32 αντί για Raspberry Pi;

Γίνεται, αλλά δεν υποστηρίζεται:
- Μόνο το **κλασικό ESP32** έχει Bluetooth Classic (SPP). Τα S2, S3 και C3 δεν έχουν, άρα δεν μιλάνε με το
  iCar2. Για ELM327 υπάρχει η βιβλιοθήκη **ELMduino**.
- Το ESP32 **δεν μπαίνει στο tailnet**. Για να στέλνει, η θύρα ingest θα έπρεπε να ανοίξει έξω από το
  tailnet, και αυτό δεν το προτείνουμε.
- Θα έχανες επίσης το buffer που αντέχει κόψιμο ρεύματος, τον συγχρονισμό ρολογιού και την ενημέρωση
  μέσω `make deploy-node`.

Το Pi μένει η υποστηριζόμενη λύση. Ένα ESP32 θα έπρεπε να στέλνει το ίδιο JSON (`docs/contract/`) στο
`POST /ingest` με δικό του token (`server/scripts/create-device.sh`).
