#!/usr/bin/env bash
# Run the automated test suite.
#   tests/run.sh            all tests (Docker tests skip themselves without Docker)
#   tests/run.sh --sim      also run the drift/stall simulation (tools/sim/run-sim.sh)
# SAB_SKIP_DOCKER=1 skips the container tests. Needs numpy for the tone sender;
# SAB_PYTHON=/path/to/python selects the interpreter (default: .venv, then python3).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
if [ -n "${SAB_PYTHON:-}" ]; then PY="$SAB_PYTHON"
elif [ -x "$ROOT/.venv/bin/python" ]; then PY="$ROOT/.venv/bin/python"; else PY=python3; fi
export PYTHONDONTWRITEBYTECODE=1
cd "$ROOT/tests"
"$PY" -m unittest discover -s . -p 'test_*.py' -v
if [ -d "$ROOT/pi/tests" ]; then "$PY" -m unittest discover -s "$ROOT/pi/tests" -v; fi
if [ "${1:-}" = --sim ]; then "$ROOT/tools/sim/run-sim.sh" 30; fi
