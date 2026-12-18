PYTHON ?= python3
VENV ?= .venv
PIP_PY ?= $(VENV)/bin/python

.PHONY: dev-setup mac-app deb test lint

dev-setup:
	$(PYTHON) -m venv $(VENV)
	$(PIP_PY) -m pip install --upgrade pip || uv pip install --python $(PIP_PY) -r requirements.txt
	@if [ -f requirements.txt ]; then uv pip install --python $(PIP_PY) -r requirements.txt 2>/dev/null || $(PIP_PY) -m pip install -r requirements.txt; fi
	$(PIP_PY) anpr.py --download-models --config config.yaml
	$(PIP_PY) anpr.py --self-test --config config.yaml

mac-app:
	$(PIP_PY) deploy/macos/build_mac_app.py --repo-root . --out-dir dist
	@echo "Built dist/ANPR.app — open with: open dist/ANPR.app"

deb:
	$(PIP_PY) deploy/deb/build_deb.py --repo-root . --out-dir dist --version 1.0.0 --arch amd64

test:
	$(PIP_PY) -m pytest -q

lint:
	$(PIP_PY) -m ruff check .
	$(PIP_PY) -m mypy anpr.py anpr_ctl.py anpr_core tests
