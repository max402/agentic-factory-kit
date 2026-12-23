#!/bin/sh
# Everything CI runs. CI calls this script, so a local run and a CI run cannot differ.
set -eu
cd "$(dirname "$0")/.."

uv sync --locked
uv run ruff format --check
uv run ruff check
uv run mypy
uv run pytest

# The built package, installed on its own, without the development tools.
out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
uv build --quiet --wheel --out-dir "$out"
uv run --isolated --no-project --with "$out"/*.whl afk --version
