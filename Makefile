DB ?= connector
TEST_DB ?= connector_test
DEMO_TEST_DB ?= connector_demo_test
COMPOSE := docker compose
# Bypass the image entrypoint so `odoo db ...` subcommands get DB connection flags in the right position.
ODOO := $(COMPOSE) run --rm --no-deps --entrypoint sh odoo -c
DB_FLAGS := --db_host "$$HOST" --db_user "$$USER" --db_password "$$PASSWORD"

.PHONY: up down logs init demo test test-api lint reset shell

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

lint:
	uvx ruff check .
	uvx ruff format --check .
	scripts/check_clean.sh
	cd supplier_api && uv run mypy . && uv run pyright

reset:
	$(COMPOSE) down -v

shell:
	$(COMPOSE) run --rm --entrypoint sh odoo -c 'odoo shell -c /etc/odoo/odoo.conf $(DB_FLAGS) -d $(DB)'
