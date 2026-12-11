# mikethefreak telemetry: one entry point for operations (A), tests (B), deliverables (C), process (D).
# Run `make help` for the list. Targets not built yet fail with a clear message naming their milestone.

SHELL := /bin/bash
.DEFAULT_GOAL := help

VERSION   := $(shell cat VERSION)
PY        ?= python3
HOST      ?=

# Compose invocation shared with server/scripts/lib.sh. Tests override these three.
export MTF_ENV_FILE      ?= $(CURDIR)/server/.env
export MTF_COMPOSE_FILES ?= compose.yaml
export MTF_PROJECT       ?=
export MTF_VERSION       ?= $(VERSION)
COMPOSE = bash -c '. server/scripts/lib.sh && compose "$$@"' compose

# A target that is not implemented yet: fail loudly, never pretend success.
define todo
	@echo "make $@: not implemented yet (milestone $(1))." >&2; exit 2
endef

.PHONY: help deps init up down update restart-app logs ps psql backup https-ca deploy-node card doctor \
        test e2e-node e2e e2e-outage e2e-clock e2e-server test-ui screenshots test-image \
        image dist lint

help:
	@echo "mikethefreak telemetry v$(VERSION)"
	@echo "Setup      : init up card BOOT=<bootfs> doctor [PI=<pi>]"
	@echo "Operations : down update restart-app logs ps psql backup https-ca deploy-node HOST=<pi>"
	@echo "Tests      : test e2e-node e2e e2e-outage e2e-clock e2e-server test-ui screenshots test-image"
	@echo "Deliverable: image dist"
	@echo "Process    : lint deps"

deps: ## install pinned Python dev/test dependencies
	$(PY) -m pip install --break-system-packages -q -r requirements-dev.txt

# ---------------------------------------------------------------- operations
init: ## prepare the host: TS_BIND_IP, server/.env (from deploy.toml if present) with secrets, data dir owners, docker drop-in
	server/scripts/init-host.sh $(ARGS)
card: ## new device token + the Pi's mikethefreak.toml from deploy.toml: make card BOOT=/media/$USER/bootfs (or OUT=file)
	@if [ -n "$(BOOT)" ]; then $(PY) scripts/deploy.py card --boot "$(BOOT)" $(ARGS); \
	elif [ -n "$(OUT)" ]; then $(PY) scripts/deploy.py card --out "$(OUT)" $(ARGS); \
	else echo "usage: make card BOOT=/media/\$$USER/bootfs   (or OUT=./mikethefreak.toml)" >&2; exit 2; fi
doctor: ## is everything healthy? server, ports, containers, Pi last seen, disk, backups (PI=<pi> also asks the Pi)
	@$(PY) scripts/doctor.py $(if $(PI),--pi "$(PI)")
up: ## build and start the stack, wait until healthy
	@test -f "$(MTF_ENV_FILE)" || { echo "no $(MTF_ENV_FILE): run make init first" >&2; exit 1; }
	$(COMPOSE) up -d --build --wait --wait-timeout 300
down:
	$(COMPOSE) down
update: ## pull new code (if tracking a remote), rebuild app images, restart only what changed
	@if [ -n "$$MTF_NO_PULL" ]; then echo "MTF_NO_PULL set: skipping git pull"; \
	elif git rev-parse --abbrev-ref '@{u}' >/dev/null 2>&1; then git pull --ff-only; \
	else echo "no upstream branch: skipping git pull"; fi
	$(COMPOSE) build api worker web
	$(COMPOSE) up -d --wait --wait-timeout 300
restart-app:
	$(COMPOSE) restart api worker web
logs:
	$(COMPOSE) logs -f --tail=200 $(S)
ps:
	$(COMPOSE) ps
psql:
	$(COMPOSE) exec db psql -U mtf -d mtf
backup:
	server/scripts/backup.sh
https-ca: ## optional HTTPS mode: copy Caddy's root CA to server/mikethefreak-ca.crt for the iPhone
	server/scripts/https-ca.sh
deploy-node: ## update the Pi over Tailscale SSH: make deploy-node HOST=mikethefreak-pi
	node/scripts/deploy-node.sh $(HOST)

# ---------------------------------------------------------------- tests
# S0 unit: every Python test tree that exists so far (contract, sim, server, node).
# node/ and server/ each have their own conftest.py helpers: one pytest process per tree
# listed explicitly (no wildcard): a missing tree must fail, not be skipped silently
UNIT_DIRS := tests/contract tests/dist tests/deploy sim node
test:
	$(PY) -m pytest -q $(UNIT_DIRS)
	$(PY) -m pytest -q server
e2e-node: ## S1: node ↔ ELM327 emulator (TCP, PTY, kill -9), real node process
	$(PY) -m pytest -q tests/e2e/test_node.py
e2e: ## S2: emulator → node → compose stack → DB = ground truth; faults → rules → exactly one ntfy per change
	$(PY) -m pytest -q tests/e2e/test_full.py tests/e2e/test_rules.py
e2e-outage: ## S3: uplink cut for MTF_OUTAGE_S (default 60 s): no loss, no duplicates
	$(PY) -m pytest -q tests/e2e/test_outage.py
e2e-clock: ## S4: unsynced wrong clock, then sync: rebased timestamps in the DB
	$(PY) -m pytest -q tests/e2e/test_clock.py
e2e-server: ## S5: real compose stack + fake node: persistence, update, exposure, port split; Grafana + HTTPS mode
	$(PY) -m pytest -q tests/e2e/test_server_config.py tests/e2e/test_server.py tests/e2e/test_server_optional.py
test-ui: ## S6: PWA type check + unit tests, then Playwright (Chromium) against the stack; screenshots → docs/screenshots
	cd server/web && npm ci --no-audit --no-fund && npm run check && npm run test:unit
	$(PY) -m playwright install chromium
	$(PY) -m pytest -q tests/e2e/test_ui.py
screenshots: ## S6 with MTF_SCREENSHOTS=update: refresh the committed docs/screenshots/*.png
	MTF_SCREENSHOTS=update $(PY) -m pytest -q tests/e2e/test_ui.py
test-image: ## S7: firstboot (fake boot partition, fake nmcli/tailscale), setup-pi in Bookworm, pi-gen stage
	$(PY) -m pytest -q tests/image

# ---------------------------------------------------------------- deliverables
image: ## dist/mikethefreak-pi-v$(VERSION).img.xz via pi-gen in Docker (or image.yml on GitHub)
	node/image/build.sh
dist: ## dist/: source zip (committed tree), RELEASE_NOTES.md, MANIFEST.txt (sha256); fails on secrets
	scripts/dist.sh

# ---------------------------------------------------------------- process
lint:
	@for f in docs/contract/*.json; do $(PY) -m json.tool $$f >/dev/null || exit 1; done
	@if $(PY) -m ruff --version >/dev/null 2>&1; then $(PY) -m ruff check .; else echo "ruff not installed: run make deps" >&2; exit 1; fi

