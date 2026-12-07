DB ?= connector
TEST_DB ?= connector_test
DEMO_TEST_DB ?= connector_demo_test
COMPOSE := docker compose
# Bypass the image entrypoint so `odoo db ...` subcommands get DB connection flags in the right position.
ODOO := $(COMPOSE) run --rm --no-deps --entrypoint sh odoo -c
# `odoo i18n` reads the connection only from a config file.
WITH_DB_CONF := cp /etc/odoo/odoo.conf /tmp/odoo.conf && printf "db_host = $$HOST\ndb_user = $$USER\ndb_password = $$PASSWORD\n" >> /tmp/odoo.conf
DB_FLAGS := --db_host "$$HOST" --db_user "$$USER" --db_password "$$PASSWORD"
VIDEO := video/odoo-supplier-connector-demo.mp4
# Part of the video for the README GIF: the order is confirmed, the supplier answers 8 of 10, the buyer accepts.
GIF_START ?= 33
GIF_LENGTH ?= 27

.PHONY: up down logs init demo test test-api e2e lint pot screenshots video gif reset shell

up:
	$(COMPOSE) up -d --build --wait

down:
	$(COMPOSE) down

logs:
	$(COMPOSE) logs -f odoo supplier-api

# Recreates both databases, Odoo's and the supplier's.
init:
	$(COMPOSE) stop odoo supplier-api supplier-worker
	$(COMPOSE) up -d --wait db supplier-db
	$(COMPOSE) exec -T supplier-db dropdb -U supplier --if-exists --force supplier
	$(COMPOSE) exec -T supplier-db createdb -U supplier supplier
	$(ODOO) 'odoo db -c /etc/odoo/odoo.conf $(DB_FLAGS) init $(DB) --language en_US --force'
	$(ODOO) 'odoo -c /etc/odoo/odoo.conf $(DB_FLAGS) -d $(DB) -i supplier_connector_demo --stop-after-init'

demo: init up

test:
	$(COMPOSE) up -d --wait db
	$(ODOO) 'odoo db -c /etc/odoo/odoo.conf $(DB_FLAGS) init $(TEST_DB) --force'
	$(ODOO) 'odoo -c /etc/odoo/odoo.conf $(DB_FLAGS) -d $(TEST_DB) --db-filter=$(TEST_DB) -i supplier_connector --test-tags /supplier_connector --stop-after-init --log-level=test'
	$(ODOO) 'odoo db -c /etc/odoo/odoo.conf $(DB_FLAGS) init $(DEMO_TEST_DB) --force'
	$(ODOO) 'odoo -c /etc/odoo/odoo.conf $(DB_FLAGS) -d $(DEMO_TEST_DB) --db-filter=$(DEMO_TEST_DB) -i supplier_connector_demo --test-tags /supplier_connector_demo --stop-after-init --log-level=test'

test-api:
	$(COMPOSE) up -d --wait supplier-db
	cd supplier_api && uv run pytest

# Both systems in their own containers, volumes and ports, next to a running demo. Removed afterwards.
e2e: export ODOO_PORT := 8075
e2e: export SUPPLIER_API_PORT := 8076
e2e: export SUPPLIER_DB_PORT := 5475
e2e: export CONFIRM_AFTER_SECONDS := 1
e2e: export SHIP_AFTER_SECONDS := 2
e2e: export E2E_COMPOSE := docker compose -p supplier-connector-e2e -f docker-compose.yml -f docker-compose.e2e.yml
e2e:
	@trap '$$E2E_COMPOSE down -v' EXIT; \
	$(MAKE) init up COMPOSE="$$E2E_COMPOSE" && \
	uv run --no-project --python 3.12 --with pytest --with httpx --env-file .env pytest tests/e2e -v || \
	{ $$E2E_COMPOSE logs --tail 60 odoo supplier-api supplier-worker lossy-proxy; exit 1; }

lint:
	uvx ruff check .
	uvx ruff format --check .
	scripts/check_clean.sh
	cd supplier_api && uv run mypy . && uv run pyright

# Regenerates i18n/supplier_connector.pot from the test database: run `make test` first.
pot:
	$(ODOO) '$(WITH_DB_CONF) && odoo i18n export -c /tmp/odoo.conf -d $(TEST_DB) supplier_connector'

# Both place orders: run each on a fresh demo (`make demo`).
screenshots:
	uv run --no-project video/screenshots.py

# Shipping is sped up, so that the video has no long wait.
video:
	SHIP_AFTER_SECONDS=14 $(COMPOSE) up -d --wait supplier-worker
	uv run --no-project video/record_demo.py

gif:
	ffmpeg -y -loglevel error -ss $(GIF_START) -t $(GIF_LENGTH) -i $(VIDEO) \
		-vf "fps=12,scale=960:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=128[p];[b][p]paletteuse=dither=bayer:bayer_scale=5" \
		docs/images/demo.gif

reset:
	$(COMPOSE) down -v

shell:
	$(COMPOSE) run --rm --entrypoint sh odoo -c 'odoo shell -c /etc/odoo/odoo.conf $(DB_FLAGS) -d $(DB)'
