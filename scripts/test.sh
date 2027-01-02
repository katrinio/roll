#!/usr/bin/env bash
# Runs the whole test suite: every test file in a process of its own, four at a time.
# Each process has its own temporary HOME, see tests/__init__.py. Fails if any file fails.
set -euo pipefail
cd "$(dirname "$0")/.."

# The output of a file is printed when it ends, so that files do not mix.
printf '%s\0' tests/test_*.py | xargs -0 -n 1 -P 4 bash -c '
  code=0
  output="$(python -m unittest "$1" 2>&1)" || code=$?
  printf "== %s\n%s\n" "$1" "$output"
  exit "$code"
' _
