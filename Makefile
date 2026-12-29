PYTHON ?= python3.12
VENV := backend/.venv
BIN := $(abspath $(VENV)/bin)
COMPOSE := docker compose
# Each worker process loads its own copy of the embedding model (about 0.5 GB).
WORKER := $(BIN)/celery -A app.workers.celery_app worker --loglevel=INFO -Q celery,documents --concurrency 2

.PHONY: env install up down wait-db dev worker test test-backend test-frontend lint build migrate seed widget-demo eval-setup eval-retrieval eval-trial eval-questions eval-attacks eval-report loadtest

EVAL := cd backend && $(BIN)/python -m evaluation

env:
	$(PYTHON) scripts/bootstrap_env.py

install:
	$(PYTHON) -m venv $(VENV)
	$(BIN)/pip install --upgrade pip
	$(BIN)/pip install -e "./backend/[dev,embeddings]"
	cd frontend && npm ci
	cd frontend && npx playwright install chromium

up:
	$(COMPOSE) up -d db redis

down:
	$(COMPOSE) down

wait-db: up
	@echo "Waiting for Postgres and Redis..."
	@until $(COMPOSE) exec -T db pg_isready -h localhost >/dev/null 2>&1; do sleep 1; done
	@until $(COMPOSE) exec -T redis redis-cli ping >/dev/null 2>&1; do sleep 1; done

dev: wait-db migrate
	@trap 'kill 0' INT TERM; \
	(cd backend && $(BIN)/python -m app.server --reload --host 127.0.0.1 --port 8000) & \
	(cd backend && $(WORKER)) & \
	(cd frontend && npm run dev) & \
	wait

worker:
	cd backend && $(WORKER)

test: test-backend test-frontend

test-backend: wait-db
	cd backend && $(BIN)/pytest -q

test-frontend:
	cd frontend && npm run test:e2e

lint:
	cd backend && $(BIN)/ruff check . && $(BIN)/ruff format --check .
	cd frontend && npm run lint && npm run typecheck

build:
	cd frontend && npm run build

migrate: wait-db
	cd backend && $(BIN)/alembic upgrade head

seed: migrate
	cd backend && $(BIN)/python -m app.db.seed

# A stand-in store site on :8080 that embeds the chat widget. Needs `make dev` running.
# Open http://localhost:8080/?key=<widget key from Admin → Widget>
widget-demo:
	$(PYTHON) -m http.server 8080 --bind 127.0.0.1 --directory demo/widget

# Evaluation against the real LLM in .env, on a separate *_eval database. Runs resume:
# rerun the same target after a pause. Results: make eval-report -> docs/RESULTS.md
eval-setup: wait-db
	$(EVAL) setup

eval-retrieval: wait-db
	$(EVAL) retrieval

eval-trial: wait-db
	$(EVAL) questions --run trial --title "Trial (5 questions)" --ids en-04,hi-01,hg-12,en-14,hi-13

eval-questions: wait-db
	$(EVAL) questions --run full-headings --title "All questions, heading-aware chunks (production)"

eval-attacks: wait-db
	$(EVAL) attacks --run attacks --title "Attack tests with the reply check"

eval-report:
	$(EVAL) report

# 100 concurrent mock-LLM users on a separate *_load database. Writes docs/LOADTEST.md.
loadtest: wait-db
	cd backend && $(BIN)/python -m loadtest
