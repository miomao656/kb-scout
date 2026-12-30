.PHONY: install test lint cov serve build clean

install:            ## install the CLI for the current user
	./install.sh

test:               ## run the suite
	uv run --extra dev python -m pytest

lint:               ## ruff
	uv run --extra dev python -m ruff check src tests

cov:                ## suite + coverage gate
	uv run --extra dev python -m pytest --cov=kb_scout --cov-branch --cov-report=term-missing --cov-fail-under=100

serve:              ## serve this checkout on :8117
	uv run kb-scout serve

build:              ## wheel + sdist into dist/
	uv build

clean:
	rm -rf dist build .pytest_cache .coverage
