.PHONY: env-check bootstrap test-spec test-python test build

# Later tasks add targets here.

test-spec:
	. scripts/env.sh && cd specification && lake build --wfail SpecTests

env-check:
	sh scripts/check_env.sh

bootstrap:
	sh scripts/bootstrap.sh

test-python:
	. scripts/env.sh && python -m pytest tests -q

test: test-spec test-python

# Usage: make build SOL=<solution dir>
build:
	@test -n "$(SOL)" || { echo "usage: make build SOL=<solution dir>" >&2; exit 2; }
	sh scripts/build_solution.sh "$(SOL)"
