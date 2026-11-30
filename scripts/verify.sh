#!/usr/bin/env bash
# Pingarchy checks: backend unit + e2e tests, byte-compile, ruff when available,
# Model.js tests, static QML/i18n/glyph checks, and the Omarchy manifest validator.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"

echo "==> unittest"
python3 -W error::ResourceWarning -m unittest discover -s tests

echo "==> py_compile"
mapfile -t files < <(find backend -name '*.py' -print | sort)
pycache="$(mktemp -d)"
trap 'rm -rf "$pycache"' EXIT
PYTHONPYCACHEPREFIX="$pycache" python3 -m py_compile "${files[@]}"
echo "compiled ${#files[@]} files"

echo "==> ruff"
if command -v ruff >/dev/null 2>&1; then
    ruff check backend tests
else
    echo "ruff not installed; skipping lint"
fi

echo "==> node (Model.js)"
node --test tests/test_model.mjs

echo "==> shell checks"
python3 -I tests/check_shell.py

echo "==> manifest"
python3 -I -c 'import json,sys; json.load(open("manifest.json")); json.load(open("i18n/en.json"))'
if command -v omarchy >/dev/null 2>&1; then
    omarchy plugin validate "$root"
    echo "omarchy plugin validate: ok"
else
    echo "omarchy not installed; skipping plugin validate"
fi

echo "verify: OK"
