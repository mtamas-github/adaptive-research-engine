.PHONY: install db-up db-init check test test-integration doctor
install:
	uv sync --locked
	docker compose version
db-up:
	docker compose up -d --wait
db-init:
	uv run research-engine db init
check:
	uv run ruff check src tests
	uv run ruff format --check src tests
	uv run mypy src
	uv run pytest
test:
	uv run pytest
test-integration:
	@: "$${ARE_TEST_DATABASE_URL:?Set ARE_TEST_DATABASE_URL to a migrated disposable PostgreSQL database}"
	uv run pytest -m integration
doctor:
	uv run research-engine doctor
