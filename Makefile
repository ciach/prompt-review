.PHONY: check lint format test

check: lint test

lint:
	uv run --locked ruff check .
	uv run --locked black --check --workers 1 .

format:
	uv run --locked ruff check --fix .
	uv run --locked black --workers 1 .

test:
	uv run --locked python -m unittest discover -v
