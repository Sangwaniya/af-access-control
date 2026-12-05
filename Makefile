ifeq ($(OS),Windows_NT)
	PYTHON := $(if $(wildcard .venv/Scripts/python.exe),.venv\Scripts\python.exe,python)
else
	PYTHON := $(if $(wildcard .venv/bin/python),.venv/bin/python,python3)
endif

.PHONY: lint typecheck secscan test verify infra-up infra-down

lint:
	$(PYTHON) -m ruff check apps packages simulators tests
	$(PYTHON) -m ruff format --check apps packages simulators tests

typecheck:
	$(PYTHON) -m mypy apps packages simulators tests

secscan:
	$(PYTHON) -m bandit -r apps packages simulators -ll

test:
	$(PYTHON) -m pytest

verify: lint typecheck secscan test

infra-up:
	docker compose -f infra/ubuntu_ml110/docker-compose.yml up -d

infra-down:
	docker compose -f infra/ubuntu_ml110/docker-compose.yml down
