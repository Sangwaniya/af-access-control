ifeq ($(OS),Windows_NT)
	VENV_PYTHON := .venv/Scripts/python.exe
	PYTHON := $(if $(wildcard $(VENV_PYTHON)),$(VENV_PYTHON),python)
	NPM := npm.cmd
else
	VENV_PYTHON := .venv/bin/python
	PYTHON := $(if $(wildcard $(VENV_PYTHON)),$(VENV_PYTHON),python3)
	NPM := npm
endif

.PHONY: ui-install ui-typecheck ui-test ui-build lint typecheck secscan test test-fast verify infra-up infra-down

ui-install:
	"$(NPM)" --prefix apps/web_console install --no-audit --no-fund

ui-typecheck:
	"$(NPM)" --prefix apps/web_console run typecheck

ui-test:
	"$(NPM)" --prefix apps/web_console run test

ui-build:
	"$(NPM)" --prefix apps/web_console run build

lint:
	"$(PYTHON)" -m ruff check apps/core_server apps/edge_agent packages simulators tests
	"$(PYTHON)" -m ruff format --check apps/core_server apps/edge_agent packages simulators tests

typecheck:
	"$(PYTHON)" -m mypy apps/core_server apps/edge_agent packages simulators tests

secscan:
	"$(PYTHON)" -m bandit -r apps/core_server apps/edge_agent packages simulators -ll

test:
	"$(PYTHON)" -m pytest

test-fast:
	"$(PYTHON)" -m pytest --no-cov -q

verify: ui-typecheck ui-test ui-build lint typecheck secscan test

infra-up:
	docker compose -f infra/ubuntu_ml110/docker-compose.yml up -d

infra-down:
	docker compose -f infra/ubuntu_ml110/docker-compose.yml down
