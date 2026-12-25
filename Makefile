.DEFAULT_GOAL := help

UV ?= uv
PY := $(UV) run --no-sync python
CLI := $(UV) run --no-sync jobagent
JOBAGENT_HOME ?= $(HOME)/JobAgent

.PHONY: help setup sync doctor init lint format test check chrome backup ollama-env

help:
	@echo "Local Job Agent — Available Targets"
	@echo "  make setup        Create Python 3.12 venv and install core + dev deps"
	@echo "  make doctor       Verify Ollama, models, tools, perms, DB, and locks"
	@echo "  make init         Initialize \$$JOBAGENT_HOME (chmod 700) + blank master templates"
	@echo "  make lint         Run Ruff linter"
	@echo "  make format       Run Ruff formatter"
	@echo "  make test         Run offline pytest suite"
	@echo "  make check        Run lint + test"
	@echo "  make ollama-env   Apply 16 GB tuning env vars to GUI Ollama.app"
	@echo "  make chrome       Launch isolated Chrome CDP session (127.0.0.1:9222)"
	@echo "  make backup       Create encrypted AES-256 backup DMG of master/ + tracker.db"

setup:
	$(UV) sync --extra dev

sync:
	$(UV) sync --extra dev

doctor:
	JOBAGENT_HOME="$(JOBAGENT_HOME)" $(CLI) doctor

init:
	JOBAGENT_HOME="$(JOBAGENT_HOME)" $(CLI) init

lint:
	$(UV) run --no-sync ruff check src tests

format:
	$(UV) run --no-sync ruff format src tests

test:
	$(UV) run --no-sync pytest

check: lint test

ollama-env:
	./scripts/setup_ollama_env.sh

chrome:
	JOBAGENT_HOME="$(JOBAGENT_HOME)" ./scripts/launch_job_chrome.sh

backup:
	JOBAGENT_HOME="$(JOBAGENT_HOME)" ./scripts/backup_vault.sh
