.PHONY: install db-up db-init test-db check test test-unit test-integration doctor \
	frontend-install frontend-build frontend-check frontend-types dashboard dashboard-dev worker

# Disposable test database in the same container. Never the production `research` DB.
# A database is accepted only if its name ends in _test, the URL names exactly it, and
# it carries TEST_DB_MARKER, which this target sets only on databases it creates itself.
TEST_DB ?= research_test
TEST_DB_MARKER := are:disposable-test-database
TEST_DATABASE_URL ?= postgresql+asyncpg://research:research@127.0.0.1:55432/$(TEST_DB)
PSQL := docker compose exec -T postgres psql -U research -X

install:
	uv sync --locked
	docker compose version
db-up:
	docker compose up -d --wait
db-init:
	uv run research-engine db init
# Create (if missing) and migrate the disposable test database. Idempotent.
test-db:
	@case "$(TEST_DB)" in *_test) ;; *) echo "TEST_DB must end in _test: $(TEST_DB)"; exit 1;; esac
	@case "$(TEST_DATABASE_URL)" in */$(TEST_DB)) ;; *) echo "TEST_DATABASE_URL must name $(TEST_DB)"; exit 1;; esac
	@if ! $(PSQL) -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname='$(TEST_DB)'" | grep -q 1; then \
		$(PSQL) -d postgres -qc 'CREATE DATABASE "$(TEST_DB)"' && \
		$(PSQL) -d postgres -qc "COMMENT ON DATABASE \"$(TEST_DB)\" IS '$(TEST_DB_MARKER)'"; \
	fi
	@marker=$$($(PSQL) -d postgres -tAc "SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname='$(TEST_DB)'"); \
	test "$$marker" = "$(TEST_DB_MARKER)" || { echo "$(TEST_DB) exists but is not marked disposable; refusing"; exit 1; }
	$(PSQL) -d $(TEST_DB) -qc \
		"CREATE SCHEMA IF NOT EXISTS research;"
	ARE_DATABASE_URL='$(TEST_DATABASE_URL)' uv run research-engine db init
# Full verification, including PostgreSQL-backed tests. Run `make test-db` once first.
check:
	uv run ruff check src tests
	uv run ruff format --check src tests
	uv run mypy src
	ARE_TEST_DATABASE_URL='$(TEST_DATABASE_URL)' uv run pytest
test:
	ARE_TEST_DATABASE_URL='$(TEST_DATABASE_URL)' uv run pytest
# Without a database: about half the suite is skipped.
test-unit:
	uv run pytest
test-integration:
	ARE_TEST_DATABASE_URL='$(TEST_DATABASE_URL)' uv run pytest -m integration
doctor:
	uv run research-engine doctor

# Research management dashboard. `dashboard` serves the API and the built frontend on
# 127.0.0.1:8000; `dashboard-dev` runs the Vite dev server (proxying /api) on :5173.
# The worker executes queued dashboard jobs, one at a time.
frontend-install:
	cd frontend && npm ci
frontend-build:
	cd frontend && npm run build
frontend-check:
	cd frontend && npm run typecheck && npm test
# Regenerate the TypeScript API types from a running API (API_URL, default :8000).
frontend-types:
	cd frontend && npm run gen:api
dashboard:
	uv run research-engine serve
dashboard-dev:
	cd frontend && npm run dev
worker:
	uv run research-engine worker run
