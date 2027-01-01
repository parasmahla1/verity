COMPOSE ?= docker compose
UV ?= uv
PNPM ?= pnpm
WEB = $(PNPM) --filter @verity/web
BACKEND = $(UV) run --project backend --locked

.PHONY: setup install dev down logs migrate worker-check setup-embedding-model setup-reranker-model setup-verifier-model verify-nli smoke test lint format

setup:
	@test -f .env || cp .env.example .env

install:
	$(UV) sync --project backend --locked
	cd backend && $(UV) run --locked python -m app.chunking.tokenizer --install
	cd backend && $(UV) run --locked python -m app.embedding.assets --tokenizer-only
	$(PNPM) install --frozen-lockfile

dev: setup
	$(COMPOSE) up --build --wait --wait-timeout 180

down:
	$(COMPOSE) down

logs:
	$(COMPOSE) logs -f

migrate:
	$(COMPOSE) exec -T backend alembic upgrade head

setup-embedding-model: setup
	$(COMPOSE) run --build --rm --no-deps embedding-model

setup-reranker-model: setup
	$(COMPOSE) run --build --rm --no-deps reranker-model

setup-verifier-model: setup
	$(COMPOSE) run --build --rm --no-deps verifier-model

verify-nli:
	cd backend && $(UV) run --locked --extra embedding pytest -m real_nli

worker-check:
	$(COMPOSE) exec -T backend python -m app.workers.diagnostic

smoke:
	$(MAKE) dev
	$(MAKE) migrate
	$(COMPOSE) exec -T backend python - < infrastructure/docker/smoke.py

test:
	$(BACKEND) pytest backend
	$(WEB) test
	$(WEB) typecheck
	$(WEB) build

lint:
	$(BACKEND) ruff check backend infrastructure/docker/smoke.py
	$(BACKEND) ruff format --check backend infrastructure/docker/smoke.py
	$(WEB) lint
	$(WEB) format:check

format:
	$(BACKEND) ruff check --fix backend infrastructure/docker/smoke.py
	$(BACKEND) ruff format backend infrastructure/docker/smoke.py
	$(WEB) format
