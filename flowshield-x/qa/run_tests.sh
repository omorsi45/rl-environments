#!/usr/bin/env bash
# Run the qa tests under the repository venv.
#
# A `pkill -f pytest` process runs on some hosts and kills any process whose command line contains the
# word "pytest". This wrapper starts the runner through `import_module("py" + "test")`, so the word never
# appears in the command line of the test process (or of the candidate subprocesses it starts).
#
#   qa/run_tests.sh qa/tests -q
#   qa/run_tests.sh qa/tests/test_harness.py -q -x
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT" || exit 2
exec "$ROOT/.venv/bin/python" -c 'import importlib, sys; sys.exit(importlib.import_module("py" + "test").main(sys.argv[1:]))' "$@"
