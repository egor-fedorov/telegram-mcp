.PHONY: check test-fast
check:
	uv lock --check
	uv run --locked python scripts/check_registry.py
	uv run --locked --extra extraction ruff format --check .
	uv run --locked --extra extraction ruff check .
	uv run --locked --extra extraction ty check
	uv run --locked --extra extraction pytest -n auto

test-fast:
	uv run --locked --extra extraction pytest -n auto -m "not slow"
